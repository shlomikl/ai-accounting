"""Diagnostics: container status, version matrix, log collection & ZIP bundle."""
import importlib.metadata
import io
import json
import os
import platform
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import httpx

from . import db, security, settings_store, storage
from .config import cfg
from .models import AuditLog, Document, IntegrationRun

PROXY_URL = os.environ.get("DOCKER_PROXY_URL", "http://docker-socket-proxy:2375")
HOST_INFO_PATH = Path("/app/data/host_info.json")
BACKUPS_DIR = Path("/app/backups")


def _strip_docker_frames(raw: bytes) -> str:
    """Strip Docker multiplexed 8-byte stream framing if present, returning UTF-8 text."""
    out = []
    i = 0
    n = len(raw)
    # Detect standard 8-byte multiplexed header: stream_type in (1,2), bytes 1..3 == 0
    if n >= 8 and raw[0] in (1, 2) and raw[1:4] == b"\x00\x00\x00":
        while i + 8 <= n:
            stype = raw[i]
            if stype not in (0, 1, 2) or raw[i + 1:i + 4] != b"\x00\x00\x00":
                out.append(raw[i:].decode("utf-8", errors="replace"))
                break
            size = int.from_bytes(raw[i + 4:i + 8], "big")
            i += 8
            out.append(raw[i:i + size].decode("utf-8", errors="replace"))
            i += size
        return "".join(out)
    return raw.decode("utf-8", errors="replace")


def _proxy_get(path: str, timeout: float = 15.0):
    with httpx.Client(base_url=PROXY_URL, timeout=timeout) as c:
        r = c.get(path)
        r.raise_for_status()
        return r


def list_containers() -> list[dict]:
    try:
        items = _proxy_get("/containers/json?all=1").json()
    except Exception as e:  # noqa
        return [{"name": "docker-socket-proxy", "state": "error", "status": str(e)}]

    out = []
    for c in items:
        names = [n.lstrip("/") for n in c.get("Names") or []]
        name = names[0] if names else c.get("Id", "")[:12]
        # Keep only our stack containers
        labels = c.get("Labels") or {}
        proj = labels.get("com.docker.compose.project", "")
        if proj and proj != "ai-accounting":
            continue
        state = c.get("State", "")
        status = c.get("Status", "")
        health = "healthy" if "(healthy)" in status else ("unhealthy" if "(unhealthy)" in status else state)
        out.append({
            "id": c.get("Id", "")[:12],
            "name": name,
            "service": labels.get("com.docker.compose.service", name),
            "image": c.get("Image", ""),
            "state": state,
            "status": status,
            "health": health,
        })
    return sorted(out, key=lambda x: x["name"])


def get_ollama_info() -> dict:
    o = cfg()["ollama"]
    info = {"url": o["url"], "version": None, "models": [], "running_models": [], "error": None}
    try:
        with httpx.Client(verify="/certs/ca.crt", timeout=8.0) as c:
            rv = c.get(f"{o['url']}/api/version")
            if rv.status_code == 200:
                info["version"] = rv.json().get("version")
            rt = c.get(f"{o['url']}/api/tags")
            if rt.status_code == 200:
                info["models"] = [
                    {"name": m.get("name"), "size_gb": round((m.get("size") or 0) / (1024**3), 2)}
                    for m in (rt.json().get("models") or [])
                ]
            rp = c.get(f"{o['url']}/api/ps")
            if rp.status_code == 200:
                for m in (rp.json().get("models") or []):
                    sz = m.get("size") or 0
                    vram = m.get("size_vram") or 0
                    gpu_pct = round((vram / sz) * 100) if sz > 0 else 0
                    info["running_models"].append({
                        "name": m.get("name"),
                        "size_gb": round(sz / (1024**3), 2),
                        "vram_gb": round(vram / (1024**3), 2),
                        "gpu_pct": gpu_pct,
                        "context_length": m.get("context_length"),
                    })
    except Exception as e:  # noqa
        info["error"] = str(e)
    return info


def get_versions(containers: list[dict]) -> dict:
    host_info = {}
    if HOST_INFO_PATH.exists():
        try:
            host_info = json.loads(HOST_INFO_PATH.read_text(encoding="utf-8-sig"))
        except Exception:  # noqa
            host_info = {}

    docker_ver = {}
    try:
        docker_ver = _proxy_get("/version").json()
    except Exception as e:  # noqa
        docker_ver = {"error": str(e)}

    pg_ver = None
    try:
        pg_ver = db.pg_version()
    except Exception as e:  # noqa
        pg_ver = f"error: {e}"

    n8n_ver = None
    for c in containers:
        if c.get("service") == "n8n" or c.get("name") == "n8n-demo":
            try:
                insp = _proxy_get(f"/containers/{c['id']}/json").json()
                envs = (insp.get("Config") or {}).get("Env") or []
                for e in envs:
                    if e.startswith("N8N_VERSION="):
                        n8n_ver = e.split("=", 1)[1]
                if not n8n_ver:
                    n8n_ver = (insp.get("Config") or {}).get("Labels", {}).get("org.opencontainers.image.version") or c.get("image")
            except Exception:  # noqa
                n8n_ver = c.get("image")

    pkgs = sorted(
        f"{d.metadata['Name']}=={d.version}"
        for d in importlib.metadata.distributions()
        if d.metadata.get("Name")
    )

    try:
        stor_stats = storage.get_storage_stats()
    except Exception as e:  # noqa
        stor_stats = {"error": str(e)}

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "host": host_info,
        "docker": {
            "version": docker_ver.get("Version"),
            "api_version": docker_ver.get("ApiVersion"),
            "os": docker_ver.get("Os"),
            "arch": docker_ver.get("Arch"),
        },
        "postgres_version": pg_ver,
        "n8n_version": n8n_ver,
        "ollama": get_ollama_info(),
        "storage": stor_stats,
        "accounting_api": {
            "python_version": platform.python_version(),
            "platform": platform.platform(),
            "packages": pkgs,
        },
        "containers": containers,
    }


def list_backups() -> list[dict]:
    """List verified pg_dump and processed_invoices archive files sorted newest first."""
    if not BACKUPS_DIR.exists():
        return []
    candidates = list(BACKUPS_DIR.glob("*.dump")) + list(BACKUPS_DIR.glob("archive_*.tar.gz"))
    files = sorted(candidates, key=lambda p: p.stat().st_mtime, reverse=True)
    out = []
    for p in files[:30]:
        st = p.stat()
        is_archive = p.name.endswith(".tar.gz")
        out.append({
            "filename": p.name,
            "type": "archive" if is_archive else "database",
            "database": "processed_invoices" if is_archive else p.name.split("_", 1)[0],
            "size_bytes": st.st_size,
            "size_kb": round(st.st_size / 1024, 1),
            "created_at": datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat(timespec="seconds"),
            "has_checksum": Path(str(p) + ".sha256").exists(),
        })
    return out


def get_system_status() -> dict:
    containers = list_containers()
    versions = get_versions(containers)
    api_replicas = sum(
        1 for c in containers
        if c.get("service") == "accounting-api" and c.get("state") == "running"
    )
    worker_replicas = sum(
        1 for c in containers
        if c.get("service") == "invoice-worker" and c.get("state") == "running"
    )
    stor = versions["storage"] or {}
    db_st = stor.get("db_docs_by_status") or {}
    return {
        "containers": containers,
        "host": versions["host"],
        "postgres_version": versions["postgres_version"],
        "n8n_version": versions["n8n_version"],
        "ollama": versions["ollama"],
        "storage": stor,
        "python_version": versions["accounting_api"]["python_version"],
        "docker_version": versions["docker"].get("version"),
        "api_replicas": api_replicas,
        "worker_replicas": worker_replicas,
        "queue_depth": {"queued": int(db_st.get("queued", 0)), "processing": int(db_st.get("processing", 0))},
        "backups": list_backups(),
    }


def build_diagnostics_zip(hours: int = 24) -> bytes:
    hours = max(1, min(int(hours), 168))
    since_ts = int(time.time()) - hours * 3600
    containers = list_containers()
    versions = get_versions(containers)
    redacted_cfg = settings_store.redact_settings(settings_store.get_settings())

    with db.session_scope() as s:
        failed_docs = [
            db.doc_to_dict(d)
            for d in s.query(Document).filter(Document.status.in_(("failed", "needs_review"))).order_by(Document.id.desc()).limit(50).all()
        ]
        for d in failed_docs:
            d.pop("raw_text", None)
        recent_runs = [
            {"id": r.id, "provider": r.provider, "action": r.action, "actor": r.actor,
             "status": r.status, "count": r.count, "details": r.details, "created_at": r.created_at}
            for r in s.query(IntegrationRun).order_by(IntegrationRun.id.desc()).limit(30).all()
        ]
        recent_audit = [
            {"id": a.id, "document_id": a.document_id, "ts": a.ts, "actor": a.actor,
             "action": a.action, "details": a.details}
            for a in s.query(AuditLog).order_by(AuditLog.id.desc()).limit(100).all()
        ]

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("versions.json", json.dumps(versions, ensure_ascii=False, indent=2))
        zf.writestr("config_redacted.json", json.dumps(redacted_cfg, ensure_ascii=False, indent=2))
        zf.writestr("containers.json", json.dumps(containers, ensure_ascii=False, indent=2))
        zf.writestr(
            "recent_errors.json",
            security.redact_text(json.dumps({
                "failed_or_review_docs": failed_docs,
                "integration_runs": recent_runs,
                "recent_audit_log": recent_audit,
            }, ensure_ascii=False, indent=2)),
        )
        for c in containers:
            if not c.get("id"):
                continue
            try:
                r = _proxy_get(
                    f"/containers/{c['id']}/logs?stdout=1&stderr=1&timestamps=1&since={since_ts}",
                    timeout=20.0,
                )
                txt = security.redact_text(_strip_docker_frames(r.content))
            except Exception as e:  # noqa
                txt = f"Failed to fetch logs for {c['name']}: {e}\n"
            zf.writestr(f"logs/{c['name']}.log", txt)

    return buf.getvalue()
