#!/usr/bin/env python3
"""
Antigravity & AI Accounting Demo — Complete Laptop Migration Tool (Export / Verify / Import).

Pure Python 3 standard-library CLI to package and restore:
  1. Antigravity global config, MCP registry, plugins, rules/skills, and WAL-safe SQLite chat
     histories + brain artifacts (~/.gemini/config + ~/.gemini/antigravity).
  2. Project workspace (C:\\git\\ai-accounting), including .env, TLS PKI certs, n8n workflows,
     processed invoice archive, sample files, and PostgreSQL 19 verified custom dumps.
  3. Optional Ollama model volume archive (ai-accounting_ollama_data) for offline transfer.
"""
from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
import json
import os
import posixpath
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import urllib.parse
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath


SCHEMA_VERSION = 1

DEFAULT_ANTIGRAVITY_EXCLUDE_DIRS = {
    "bin",
    "builtin",
    "cache",
    "crashes",
    "daemon",
    "lib",
    "presence",
}
DEFAULT_ANTIGRAVITY_EXCLUDE_FILES = {
    "installation_id",
    "antigravity_state.pbtxt",
}
PROJECT_EXCLUDE_DIRS = {
    "__pycache__",
    ".venv",
    "migration_exports",
    "backups",
}
PROJECT_REWRITE_SCRIPTS = (
    "start_demo.ps1",
    "reset_demo.ps1",
    posixpath.join("scripts", "backup_db.ps1"),
    posixpath.join("scripts", "restore_db.ps1"),
    posixpath.join("scripts", "collect_host_info.ps1"),
)
OLLAMA_VOLUME_NAME = "ai-accounting_ollama_data"


def _now_tag() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _write_sha256_sidecar(target: Path) -> Path:
    digest = _sha256_file(target)
    sidecar = Path(str(target) + ".sha256")
    sidecar.write_text(f"{digest}  {target.name}\n", encoding="utf-8")
    return sidecar


def _verify_sha256_sidecar(target: Path) -> tuple[bool, str]:
    sidecar = Path(str(target) + ".sha256")
    if not sidecar.exists():
        return False, "sidecar_missing"
    first_token = sidecar.read_text(encoding="utf-8").strip().split()[0].lower()
    actual = _sha256_file(target).lower()
    if first_token != actual:
        raise ValueError(f"SHA-256 mismatch for {target.name}: expected {first_token}, got {actual}")
    return True, actual


def _path_to_vscode_file_uri(path_str: str) -> str:
    p = Path(path_str).resolve() if Path(path_str).is_absolute() else Path(path_str)
    raw = str(p).replace("\\", "/").rstrip("/")
    m = re.match(r"^([A-Za-z]):/(.*)$", raw)
    if m:
        drive, rest = m.group(1).lower(), m.group(2)
        quoted_rest = urllib.parse.quote(rest, safe="/")
        return f"file:///{drive}%3A/{quoted_rest}" if quoted_rest else f"file:///{drive}%3A"
    return "file://" + urllib.parse.quote(raw, safe="/:")


def _run_cmd(cmd: list[str], cwd: Path | None = None, check: bool = True, capture: bool = False):
    return subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        check=check,
        text=True,
        capture_output=capture,
    )


def _docker_ready() -> bool:
    try:
        res = subprocess.run(["docker", "info"], capture_output=True, text=True, timeout=10)
        return res.returncode == 0
    except Exception:
        return False


def _container_running(name: str) -> bool:
    try:
        res = subprocess.run(
            ["docker", "inspect", "-f", "{{.State.Running}}", name],
            capture_output=True,
            text=True,
            timeout=10,
        )
        return res.returncode == 0 and res.stdout.strip().lower() == "true"
    except Exception:
        return False


def _compose_files(project_dir: Path, gpu: bool = False) -> list[str]:
    files = ["-f", str(project_dir / "docker-compose.yml")]
    gpu_yml = project_dir / "docker-compose.gpu.yml"
    if gpu and gpu_yml.exists():
        files.extend(["-f", str(gpu_yml)])
    return files


def _backup_sqlite_clean(src_db: Path, dst_db: Path) -> None:
    """Create a standalone, WAL-checkpointed copy of a SQLite database safely."""
    dst_db.parent.mkdir(parents=True, exist_ok=True)
    if dst_db.exists():
        dst_db.unlink()
    try:
        uri = src_db.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=15.0)) as src_conn:
            with closing(sqlite3.connect(str(dst_db))) as dst_conn:
                src_conn.backup(dst_conn)
        return
    except sqlite3.Error:
        # Fallback: copy .db + -wal + -shm to a scratch folder and checkpoint there
        with tempfile.TemporaryDirectory(prefix="agy_sql_", ignore_cleanup_errors=True) as tmp:
            tmp_dir = Path(tmp)
            staged = tmp_dir / src_db.name
            shutil.copy2(src_db, staged)
            for suffix in ("-wal", "-shm"):
                side = Path(str(src_db) + suffix)
                if side.exists():
                    shutil.copy2(side, Path(str(staged) + suffix))
            with closing(sqlite3.connect(str(staged), timeout=15.0)) as s_conn:
                s_conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
                with closing(sqlite3.connect(str(dst_db))) as d_conn:
                    s_conn.backup(d_conn)


def _check_sqlite_integrity(db_path: Path) -> None:
    with closing(sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)) as conn:
        row = conn.execute("PRAGMA integrity_check;").fetchone()
        if not row or str(row[0]).lower() != "ok":
            raise RuntimeError(f"SQLite integrity check failed for {db_path.name}: {row}")


def _find_latest_dumps(backups_dir: Path) -> dict[str, Path]:
    out: dict[str, Path] = {}
    if not backups_dir.exists():
        return out
    for prefix, pattern in (
        ("accounting", "accounting_*.dump"),
        ("n8n", "n8n_*.dump"),
        ("archive", "archive_*.tar.gz"),
    ):
        matches = sorted(backups_dir.glob(pattern), key=lambda p: p.stat().st_mtime, reverse=True)
        if matches:
            out[prefix] = matches[0]
    return out


def _read_pbtxt_title(pbtxt_path: Path) -> str:
    if not pbtxt_path.exists():
        return ""
    raw = pbtxt_path.read_text(encoding="utf-8", errors="replace")
    m = re.search(r'title\s*:\s*"((?:\\.|[^"\\])*)"', raw)
    return m.group(1) if m else ""


def _build_handoff_markdown(
    gemini_dir: Path,
    project_dir: Path,
    conversation_ids: list[str],
    db_dumps: dict[str, str],
) -> str:
    lines = [
        "# Antigravity & AI Accounting Demo — Migration Context Snapshot",
        "",
        f"- **Exported At (UTC):** {datetime.now(timezone.utc).isoformat(timespec='seconds')}",
        f"- **Source Host:** `{socket.gethostname()}`",
        f"- **Source Project Path:** `{project_dir}`",
        f"- **Source Gemini Home:** `{gemini_dir}`",
        "",
        "## Bundled Database Dumps",
    ]
    if db_dumps:
        for k, v in db_dumps.items():
            lines.append(f"- `{k}`: `{v}`")
    else:
        lines.append("- _(none — exported in conversations-only mode or backups missing)_")

    lines.extend(["", "## Registered Projects (`~/.gemini/config/projects/`)"])
    proj_dir = gemini_dir / "config" / "projects"
    if proj_dir.exists():
        for jf in sorted(proj_dir.glob("*.json")):
            try:
                data = json.loads(jf.read_text(encoding="utf-8"))
                lines.append(f"- **{data.get('name', jf.stem)}** (`{jf.name}`) -> `{json.dumps(data.get('projectResources', {}), ensure_ascii=False)}`")
            except Exception:
                lines.append(f"- `{jf.name}`")

    lines.extend(["", "## MCP Servers (`~/.gemini/config/mcp_config.json`)"])
    mcp_file = gemini_dir / "config" / "mcp_config.json"
    if mcp_file.exists():
        try:
            mcp = json.loads(mcp_file.read_text(encoding="utf-8")).get("mcpServers", {})
            for srv, cfg in mcp.items():
                lines.append(f"- `{srv}`: `{cfg.get('command', '')}` {' '.join(cfg.get('args', []))}")
        except Exception:
            lines.append("- _(unreadable mcp_config.json)_")

    lines.extend(["", "## Exported Conversations"])
    ann_dir = gemini_dir / "antigravity" / "annotations"
    for cid in conversation_ids:
        title = _read_pbtxt_title(ann_dir / f"{cid}.pbtxt") or "(untitled / subagent)"
        lines.append(f"- `{cid}` — {title}")

    lines.append("")
    return "\n".join(lines)


def _add_tree_to_zip(
    zf: zipfile.ZipFile,
    root: Path,
    arc_prefix: str,
    exclude_dirs: set[str] | None = None,
    exclude_files: set[str] | None = None,
    skip_suffixes: tuple[str, ...] = (),
) -> int:
    count = 0
    if not root.exists():
        return 0
    ex_dirs = {d.lower() for d in (exclude_dirs or set())}
    ex_files = {f.lower() for f in (exclude_files or set())}
    for cur_dir, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d.lower() not in ex_dirs)
        cur_path = Path(cur_dir)
        rel_dir = cur_path.relative_to(root)
        for fname in sorted(files):
            low = fname.lower()
            if low in ex_files or any(low.endswith(sfx) for sfx in skip_suffixes):
                continue
            full_path = cur_path / fname
            arc = PurePosixPath(arc_prefix) / PurePosixPath(rel_dir.as_posix()) / fname
            zf.write(full_path, arcname=str(arc))
            count += 1
    return count


def export_bundle(args: argparse.Namespace) -> int:
    project_dir = Path(args.project_dir).resolve()
    gemini_dir = Path(args.gemini_dir).resolve()
    output_dir = Path(args.output_dir).resolve() if args.output_dir else (project_dir / "migration_exports")
    output_dir.mkdir(parents=True, exist_ok=True)

    tag = _now_tag()
    bundle_zip = output_dir / f"ai-accounting-migration_{tag}.zip"
    ollama_archive: Path | None = None

    print(f"[export] Project dir : {project_dir}")
    print(f"[export] Gemini dir  : {gemini_dir}")
    print(f"[export] Output zip  : {bundle_zip}")

    db_dumps_bundled: dict[str, str] = {}
    if not args.conversations_only:
        if not project_dir.exists():
            raise FileNotFoundError(f"Project directory not found: {project_dir}")
        if not args.skip_db_backup and _docker_ready() and _container_running("postgres-db") and _container_running("pg-backup"):
            print("[export] Running live pg-backup snapshot of PostgreSQL 19 (accounting + n8n)...")
            _run_cmd(["docker", "compose", "exec", "-T", "pg-backup", "/bin/sh", "/usr/local/bin/backup.sh"], cwd=project_dir)
        else:
            print("[export] Skipping live pg-backup run; using newest verified dumps in backups/.")

    with tempfile.TemporaryDirectory(prefix="agy_export_") as stage_tmp:
        stage_root = Path(stage_tmp)
        sql_stage = stage_root / "sqlite"
        sql_stage.mkdir(parents=True, exist_ok=True)

        # 1) WAL-safe SQLite backups for Antigravity
        conv_ids: list[str] = []
        agy_home = gemini_dir / "antigravity"
        summaries_db = agy_home / "conversation_summaries.db"
        if summaries_db.exists():
            dst_sum = sql_stage / "conversation_summaries.db"
            print("[export] Backing up conversation_summaries.db (WAL-safe sqlite3.backup)...")
            _backup_sqlite_clean(summaries_db, dst_sum)
            _check_sqlite_integrity(dst_sum)

        convs_dir = agy_home / "conversations"
        if convs_dir.exists():
            (sql_stage / "conversations").mkdir(parents=True, exist_ok=True)
            for db_file in sorted(convs_dir.glob("*.db")):
                conv_ids.append(db_file.stem)
                dst_conv = sql_stage / "conversations" / db_file.name
                _backup_sqlite_clean(db_file, dst_conv)
                _check_sqlite_integrity(dst_conv)
            print(f"[export] Backed up {len(conv_ids)} conversation SQLite DB(s) with integrity OK.")

        # 2) Optional Ollama volume tarball (separate sibling .tar.gz for size/speed)
        if args.include_ollama_models and not args.conversations_only:
            if _docker_ready():
                ollama_archive = output_dir / f"ai-accounting-migration_{tag}.ollama.tar.gz"
                print(f"[export] Exporting Docker volume '{OLLAMA_VOLUME_NAME}' -> {ollama_archive.name} ...")
                _run_cmd([
                    "docker", "run", "--rm",
                    "-v", f"{OLLAMA_VOLUME_NAME}:/src:ro",
                    "-v", f"{output_dir}:/out",
                    "alpine:3.20",
                    "tar", "-czf", f"/out/{ollama_archive.name}", "-C", "/src", ".",
                ])
                _write_sha256_sidecar(ollama_archive)
            else:
                print("[export] WARNING: Docker is not running; --include-ollama-models skipped.")

        # 3) Write ZIP archive
        stats = {"antigravity_config": 0, "antigravity_data": 0, "project": 0, "db_dumps": 0}
        with zipfile.ZipFile(bundle_zip, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
            # Antigravity global config (~/.gemini/config)
            cfg_dir = gemini_dir / "config"
            if cfg_dir.exists():
                stats["antigravity_config"] = _add_tree_to_zip(zf, cfg_dir, "antigravity/config")

            # Antigravity SQLite DBs (from clean staged backup)
            for f in sorted(sql_stage.rglob("*.db")):
                rel = f.relative_to(sql_stage).as_posix()
                zf.write(f, arcname=f"antigravity/data/{rel}")
                stats["antigravity_data"] += 1

            # Antigravity artifacts & state metadata (excluding sqlite WAL/SHM & runtime caches)
            if agy_home.exists():
                for subdir in ("brain", "annotations", "chapter_titles", "plugin_data", "sidecar_data"):
                    stats["antigravity_data"] += _add_tree_to_zip(
                        zf,
                        agy_home / subdir,
                        f"antigravity/data/{subdir}",
                        exclude_dirs={"__pycache__"},
                        skip_suffixes=(".lock",),
                    )
                for extra_file in ("agyhub_summaries_proto.pb",):
                    ef = agy_home / extra_file
                    if ef.exists():
                        zf.write(ef, arcname=f"antigravity/data/{extra_file}")
                        stats["antigravity_data"] += 1

            # Project tree & verified DB dumps
            if not args.conversations_only:
                stats["project"] = _add_tree_to_zip(
                    zf,
                    project_dir,
                    "project",
                    exclude_dirs=PROJECT_EXCLUDE_DIRS,
                    skip_suffixes=(".pyc", ".pyo"),
                )
                backups_dir = project_dir / "backups"
                if args.include_all_backups and backups_dir.exists():
                    stats["db_dumps"] = _add_tree_to_zip(zf, backups_dir, "db_dumps")
                    for p in _find_latest_dumps(backups_dir).values():
                        db_dumps_bundled[p.name] = p.name
                else:
                    latest = _find_latest_dumps(backups_dir)
                    for key, dump_path in latest.items():
                        sha = Path(str(dump_path) + ".sha256")
                        if sha.exists():
                            _verify_sha256_sidecar(dump_path)
                            zf.write(sha, arcname=f"db_dumps/{sha.name}")
                            stats["db_dumps"] += 1
                        zf.write(dump_path, arcname=f"db_dumps/{dump_path.name}")
                        stats["db_dumps"] += 1
                        db_dumps_bundled[key] = dump_path.name

            # Human-readable context snapshot + manifest
            handoff_md = _build_handoff_markdown(gemini_dir, project_dir, conv_ids, db_dumps_bundled)
            zf.writestr("antigravity/HANDOFF_CONTEXT.md", handoff_md.encode("utf-8"))

            manifest = {
                "schema_version": SCHEMA_VERSION,
                "created_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "source_hostname": socket.gethostname(),
                "source_username": os.environ.get("USERNAME") or os.environ.get("USER") or "",
                "source_project_dir": str(project_dir),
                "source_gemini_dir": str(gemini_dir),
                "conversations_only": bool(args.conversations_only),
                "conversation_ids": conv_ids,
                "db_dumps": db_dumps_bundled,
                "ollama_archive": ollama_archive.name if ollama_archive else None,
                "file_counts": stats,
            }
            zf.writestr("manifest.json", json.dumps(manifest, indent=2, ensure_ascii=False).encode("utf-8"))

    sha_path = _write_sha256_sidecar(bundle_zip)
    size_mb = bundle_zip.stat().st_size / (1024 * 1024)
    digest = sha_path.read_text(encoding="utf-8").split()[0]

    print("\n=== EXPORT COMPLETE ===")
    print(f"Bundle ZIP   : {bundle_zip} ({size_mb:.2f} MB)")
    print(f"SHA-256 File : {sha_path} ({digest[:16]}...)")
    if ollama_archive:
        print(f"Ollama Models: {ollama_archive}")
    print(f"Conversations: {len(conv_ids)} | Config files: {stats['antigravity_config']} | Data files: {stats['antigravity_data']} | Project files: {stats['project']} | Dump files: {stats['db_dumps']}")
    print("\nSECURITY NOTICE: This bundle contains .env secrets, TLS private keys, database dumps, and chat history.")
    print("Transfer it over an encrypted channel/private drive and delete copies from removable media after migration.")
    print("\nOn the NEW laptop (with Antigravity closed), run:")
    print(f'  powershell -ExecutionPolicy Bypass -File scripts\\import_migration.ps1 -BundleZip "{bundle_zip.name}"')
    return 0


def _safe_extract_prefix(zf: zipfile.ZipFile, prefix: str, target_root: Path) -> int:
    target_res = target_root.resolve()
    target_res.mkdir(parents=True, exist_ok=True)
    extracted = 0
    for info in zf.infolist():
        if info.is_dir():
            continue
        norm = info.filename.replace("\\", "/")
        if not norm.startswith(prefix):
            continue
        rel = norm[len(prefix):].lstrip("/")
        if not rel:
            continue
        parts = PurePosixPath(rel).parts
        if any(part in ("..", "") or ":" in part for part in parts):
            raise RuntimeError(f"Unsafe path in archive rejected: {info.filename}")
        dest = (target_res / Path(*parts)).resolve()
        if target_res not in dest.parents and dest != target_res:
            raise RuntimeError(f"Zip-Slip path rejected: {info.filename}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(info, "r") as src, dest.open("wb") as out:
            shutil.copyfileobj(src, out, length=1024 * 1024)
        extracted += 1
    return extracted


def _antigravity_processes_running() -> list[str]:
    if os.name != "nt":
        return []
    try:
        res = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, timeout=10)
        hits = []
        for line in res.stdout.splitlines():
            low = line.lower()
            if "antigravity" in low or "language_server" in low:
                hits.append(line.split(",")[0].strip('"'))
        return sorted(set(hits))
    except Exception:
        return []


def _replace_path_variants(text: str, old_dir: str, new_dir: str) -> str:
    old_bs = old_dir.replace("/", "\\").rstrip("\\")
    new_bs = new_dir.replace("/", "\\").rstrip("\\")
    old_fs = old_bs.replace("\\", "/")
    new_fs = new_bs.replace("\\", "/")
    old_json = old_bs.replace("\\", "\\\\")
    new_json = new_bs.replace("\\", "\\\\")
    old_uri = _path_to_vscode_file_uri(old_bs)
    new_uri = _path_to_vscode_file_uri(new_bs)

    out = text
    for a, b in (
        (old_uri, new_uri),
        (old_uri.replace("%3A", "%3a"), new_uri),
        (old_uri.upper(), new_uri),
        (old_json, new_json),
        (old_bs, new_bs),
        (old_fs, new_fs),
    ):
        if a and a != b:
            out = out.replace(a, b)
    return out


def _rewrite_migrated_paths(target_gemini_dir: Path, target_project_dir: Path, src_project_dir: str, rewrite_project: bool, rewrite_gemini: bool) -> None:
    new_proj = str(target_project_dir.resolve())
    if Path(src_project_dir).as_posix().rstrip("/").lower() == target_project_dir.resolve().as_posix().rstrip("/").lower():
        return

    if rewrite_gemini:
        cfg_root = target_gemini_dir / "config"
        candidates: list[Path] = []
        mcp_json = cfg_root / "mcp_config.json"
        if mcp_json.exists():
            candidates.append(mcp_json)
        projects_dir = cfg_root / "projects"
        if projects_dir.exists():
            candidates.extend(sorted(projects_dir.glob("*.json")))
        for f in candidates:
            orig = f.read_text(encoding="utf-8")
            updated = _replace_path_variants(orig, src_project_dir, new_proj)
            if updated != orig:
                f.write_text(updated, encoding="utf-8")
                print(f"[import] Remapped paths in {f}")

    if rewrite_project:
        for rel in PROJECT_REWRITE_SCRIPTS:
            p = target_project_dir / rel
            if not p.exists():
                continue
            orig = p.read_text(encoding="utf-8")
            updated = _replace_path_variants(orig, src_project_dir, new_proj)
            if updated != orig:
                p.write_text(updated, encoding="utf-8")
                print(f"[import] Remapped project root in {p}")


def _cleanup_sqlite_wal_remnants(antigravity_data_dir: Path) -> None:
    for ext in ("*.db-wal", "*.db-shm"):
        for f in antigravity_data_dir.rglob(ext):
            try:
                f.unlink()
            except OSError:
                pass


def _backup_existing_gemini(target_gemini_dir: Path) -> Path | None:
    cfg = target_gemini_dir / "config"
    agy = target_gemini_dir / "antigravity"
    if not cfg.exists() and not (agy / "conversations").exists():
        return None
    bdir = target_gemini_dir / f"_pre_import_backup_{_now_tag()}"
    bdir.mkdir(parents=True, exist_ok=True)
    if cfg.exists():
        shutil.copytree(cfg, bdir / "config", dirs_exist_ok=True)
    for sub in ("conversations", "brain", "annotations", "chapter_titles"):
        sp = agy / sub
        if sp.exists():
            shutil.copytree(sp, bdir / "antigravity" / sub, dirs_exist_ok=True)
    sdb = agy / "conversation_summaries.db"
    if sdb.exists():
        (bdir / "antigravity").mkdir(parents=True, exist_ok=True)
        shutil.copy2(sdb, bdir / "antigravity" / "conversation_summaries.db")
    print(f"[import] Safety backup of prior Gemini files saved to: {bdir}")
    return bdir


def _setup_mcp_venv(project_dir: Path) -> None:
    mcp_dir = project_dir / "mcp-postgres-ro"
    req = mcp_dir / "requirements.txt"
    if not req.exists():
        return
    venv_dir = mcp_dir / ".venv"
    py_exe = venv_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    print(f"[import] Creating MCP Python virtualenv at {venv_dir} ...")
    _run_cmd([sys.executable, "-m", "venv", str(venv_dir)])
    _run_cmd([str(py_exe), "-m", "pip", "install", "--upgrade", "pip"])
    _run_cmd([str(py_exe), "-m", "pip", "install", "-r", str(req)])


def _restore_ollama_models(bundle_zip: Path, ollama_archive_name: str | None) -> None:
    res = subprocess.run(["docker", "volume", "inspect", OLLAMA_VOLUME_NAME], capture_output=True, text=True)
    if res.returncode != 0:
        _run_cmd(["docker", "volume", "create", OLLAMA_VOLUME_NAME])

    archive_path = (bundle_zip.parent / ollama_archive_name) if ollama_archive_name else None
    if archive_path and archive_path.exists():
        _verify_sha256_sidecar(archive_path)
        print(f"[import] Restoring Ollama models into '{OLLAMA_VOLUME_NAME}' from {archive_path.name} ...")
        _run_cmd([
            "docker", "run", "--rm",
            "-v", f"{OLLAMA_VOLUME_NAME}:/dst",
            "-v", f"{archive_path.parent}:/src:ro",
            "alpine:3.20",
            "tar", "-xzf", f"/src/{archive_path.name}", "-C", "/dst",
        ])
        return

    print(f"[import] Ensuring qwen2.5:3b & gemma3:4b models exist in '{OLLAMA_VOLUME_NAME}'...")
    _run_cmd([
        "docker", "run", "--rm", "--entrypoint", "sh",
        "-v", f"{OLLAMA_VOLUME_NAME}:/root/.ollama",
        "ollama/ollama:latest",
        "-ec",
        "ollama serve >/tmp/ollama.log 2>&1 & pid=$!; "
        "for i in $(seq 1 30); do ollama list >/dev/null 2>&1 && break; sleep 1; done; "
        "ollama pull qwen2.5:3b; ollama pull gemma3:4b; kill $pid || true",
    ])


def _detect_gpu_available() -> bool:
    if shutil.which("nvidia-smi") is None:
        return False
    res = subprocess.run(
        ["docker", "run", "--rm", "--gpus", "all", "--entrypoint", "nvidia-smi", "ollama/ollama:latest"],
        capture_output=True,
        text=True,
    )
    return res.returncode == 0


def _restore_docker_and_dbs(project_dir: Path, bundle_zip: Path, manifest: dict) -> None:
    if not _docker_ready():
        print("\n[import] WARNING: Docker Desktop is not running yet.")
        print("Start Docker Desktop, then finish container + PostgreSQL restore by running:")
        print(f'  powershell -ExecutionPolicy Bypass -File scripts\\import_migration.ps1 -BundleZip "{bundle_zip}" -TargetProjectDir "{project_dir}" -SkipAntigravity -SkipProject -SkipCaInstall -SkipMcpVenv')
        return

    _restore_ollama_models(bundle_zip, manifest.get("ollama_archive"))

    use_gpu = _detect_gpu_available()
    comp_args = ["docker", "compose", *_compose_files(project_dir, gpu=use_gpu)]

    print("[import] Starting PostgreSQL 19 & pg-backup...")
    _run_cmd([*comp_args, "up", "-d", "postgres", "pg-backup"], cwd=project_dir)
    for _ in range(45):
        chk = subprocess.run(["docker", "inspect", "-f", "{{.State.Health.Status}}", "postgres-db"], capture_output=True, text=True)
        if chk.returncode == 0 and chk.stdout.strip() == "healthy":
            break
        import time
        time.sleep(2)
    else:
        raise RuntimeError("postgres-db did not become healthy in time")

    dumps = manifest.get("db_dumps") or {}
    acct_dump = dumps.get("accounting")
    n8n_dump = dumps.get("n8n")

    if acct_dump or n8n_dump:
        _run_cmd([*comp_args, "stop", "accounting-api", "invoice-worker", "n8n"], cwd=project_dir)
        restore_cmds = ["set -eu", 'export PGHOST="${POSTGRES_HOST:-postgres}" PGPORT="${POSTGRES_PORT:-5432}" PGUSER="${POSTGRES_BACKUP_USER:-postgres}" PGPASSWORD="${POSTGRES_SUPER_PASSWORD}" PGSSLMODE="${POSTGRES_SSLMODE:-verify-full}" PGSSLROOTCERT="${POSTGRES_SSLROOTCERT:-/certs/ca.crt}"']
        for db_name, dump_name, owner in (
            ("accounting", acct_dump, "accounting_app"),
            ("n8n", n8n_dump, "n8n_app"),
        ):
            if not dump_name:
                continue
            restore_cmds.extend([
                f'echo "[import] Restoring {db_name} from /backups/{dump_name}..."',
                f'psql -v ON_ERROR_STOP=1 -d {db_name} -c "DROP SCHEMA IF EXISTS public CASCADE; CREATE SCHEMA public AUTHORIZATION {owner}; GRANT ALL ON SCHEMA public TO {owner};"',
                f'pg_restore --no-owner --no-privileges --exit-on-error -d {db_name} "/backups/{dump_name}"',
                f"psql -v ON_ERROR_STOP=1 -d {db_name} <<'EOSQL'",
                "DO $$",
                "DECLARE r RECORD;",
                "BEGIN",
                "  FOR r IN SELECT tablename FROM pg_tables WHERE schemaname='public' LOOP",
                f"    EXECUTE format('ALTER TABLE public.%I OWNER TO {owner}', r.tablename);",
                "  END LOOP;",
                "  FOR r IN SELECT sequence_name FROM information_schema.sequences WHERE sequence_schema='public' LOOP",
                f"    EXECUTE format('ALTER SEQUENCE public.%I OWNER TO {owner}', r.sequence_name);",
                "  END LOOP;",
                "  FOR r IN SELECT table_name FROM information_schema.views WHERE table_schema='public' LOOP",
                f"    EXECUTE format('ALTER VIEW public.%I OWNER TO {owner}', r.table_name);",
                "  END LOOP;",
                "END $$;",
                "EOSQL",
            ])
        subprocess.run(
            [*comp_args, "exec", "-T", "pg-backup", "/bin/sh", "-e"],
            input=("\n".join(restore_cmds) + "\n").encode("utf-8"),
            cwd=str(project_dir),
            check=True,
        )
        _run_cmd(["docker", "exec", "postgres-db", "/bin/sh", "/docker-entrypoint-initdb.d/03-init-readonly-role.sh"])

    print(f"[import] Building & starting full stack ({'GPU' if use_gpu else 'CPU'} mode)...")
    _run_cmd([*comp_args, "up", "-d", "--build"], cwd=project_dir)


def import_bundle(args: argparse.Namespace) -> int:
    bundle_zip = Path(args.bundle).resolve()
    if not bundle_zip.exists():
        raise FileNotFoundError(f"Migration bundle not found: {bundle_zip}")

    ok, info = _verify_sha256_sidecar(bundle_zip)
    print(f"[import] Bundle SHA-256 {'verified' if ok else 'unverified (no sidecar)'}: {info}")

    with zipfile.ZipFile(bundle_zip, "r") as zf:
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        src_proj = manifest["source_project_dir"]
        if args.target_project_dir:
            target_project_dir = Path(args.target_project_dir).resolve()
        else:
            cand = Path(src_proj)
            if os.name == "nt" and cand.drive and not Path(cand.drive + "\\").exists():
                cand = Path("C:\\" + cand.name)
            target_project_dir = cand.resolve()

        target_gemini_dir = Path(args.target_gemini_dir or (Path.home() / ".gemini")).resolve()

        if not args.skip_antigravity and not args.force:
            running = _antigravity_processes_running()
            if running:
                raise RuntimeError(
                    f"Antigravity appears to be running ({', '.join(running)}). "
                    "Close Antigravity completely before importing chat context, or pass --force."
                )

        if not args.skip_project and not manifest.get("conversations_only"):
            if target_project_dir.exists() and any(target_project_dir.iterdir()) and not args.force:
                raise RuntimeError(
                    f"Target project directory is non-empty: {target_project_dir}. Pass --force to overwrite."
                )
            p_cnt = _safe_extract_prefix(zf, "project/", target_project_dir)
            d_cnt = _safe_extract_prefix(zf, "db_dumps/", target_project_dir / "backups")
            print(f"[import] Extracted {p_cnt} project files & {d_cnt} DB dump files -> {target_project_dir}")

        if not args.skip_antigravity:
            _backup_existing_gemini(target_gemini_dir)
            c_cnt = _safe_extract_prefix(zf, "antigravity/config/", target_gemini_dir / "config")
            _cleanup_sqlite_wal_remnants(target_gemini_dir / "antigravity")
            d2_cnt = _safe_extract_prefix(zf, "antigravity/data/", target_gemini_dir / "antigravity")
            _cleanup_sqlite_wal_remnants(target_gemini_dir / "antigravity")
            handoff_bytes = zf.read("antigravity/HANDOFF_CONTEXT.md") if "antigravity/HANDOFF_CONTEXT.md" in zf.namelist() else b""
            if handoff_bytes:
                (target_gemini_dir / "antigravity" / "HANDOFF_CONTEXT.md").write_bytes(handoff_bytes)
            print(f"[import] Restored Antigravity config ({c_cnt} files) & data ({d2_cnt} files) -> {target_gemini_dir}")

        _rewrite_migrated_paths(
            target_gemini_dir=target_gemini_dir,
            target_project_dir=target_project_dir,
            src_project_dir=src_proj,
            rewrite_project=(not args.skip_project and not manifest.get("conversations_only")),
            rewrite_gemini=(not args.skip_antigravity),
        )

    if not manifest.get("conversations_only"):
        if not args.skip_project and not args.skip_mcp_venv:
            _setup_mcp_venv(target_project_dir)
        if not args.skip_ca_install and os.name == "nt":
            ca = target_project_dir / "certs" / "ca.crt"
            if ca.exists():
                print(f"[import] Installing local CA certificate into Windows Trusted Root store: {ca}")
                res = subprocess.run(["certutil", "-user", "-addstore", "Root", str(ca)], capture_output=True, text=True)
                if res.returncode != 0:
                    print(f"[import] WARNING: certutil returned {res.returncode}: {res.stdout.strip()} {res.stderr.strip()}")
        if not args.skip_docker_restore:
            _restore_docker_and_dbs(target_project_dir, bundle_zip, manifest)

    print("\n=== IMPORT COMPLETE ===")
    print(f"Project Root : {target_project_dir}")
    print(f"Gemini Home  : {target_gemini_dir}")
    print("Next: open Antigravity and open folder:", target_project_dir)
    return 0


def verify_bundle(args: argparse.Namespace) -> int:
    bundle_zip = Path(args.bundle).resolve()
    if not bundle_zip.exists():
        raise FileNotFoundError(f"Bundle not found: {bundle_zip}")
    ok, digest = _verify_sha256_sidecar(bundle_zip)
    print(f"[verify] ZIP SHA-256 ({'verified' if ok else 'computed'}): {digest}")

    with tempfile.TemporaryDirectory(prefix="agy_verify_") as tmp:
        tmp_root = Path(tmp)
        with zipfile.ZipFile(bundle_zip, "r") as zf:
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
            print(f"[verify] Created UTC   : {manifest.get('created_at_utc')}")
            print(f"[verify] Source Proj   : {manifest.get('source_project_dir')}")
            print(f"[verify] Conversations : {len(manifest.get('conversation_ids', []))}")
            print(f"[verify] DB Dumps      : {manifest.get('db_dumps')}")
            db_count = 0
            for info in zf.infolist():
                if info.filename.startswith("antigravity/data/") and info.filename.endswith(".db"):
                    dest = tmp_root / Path(info.filename).name
                    with zf.open(info) as s, dest.open("wb") as d:
                        shutil.copyfileobj(s, d)
                    _check_sqlite_integrity(dest)
                    dest.unlink(missing_ok=True)
                    db_count += 1
            print(f"[verify] SQLite integrity_check OK across {db_count} DB(s).")
    return 0


def main() -> int:
    default_proj = Path(__file__).resolve().parent.parent
    default_gemini = Path.home() / ".gemini"

    p = argparse.ArgumentParser(description="Export, verify, or import Antigravity & AI Accounting Demo migration bundles.")
    sub = p.add_subparsers(dest="command", required=True)

    pe = sub.add_parser("export", help="Create a complete migration ZIP bundle")
    pe.add_argument("--project-dir", default=str(default_proj))
    pe.add_argument("--gemini-dir", default=str(default_gemini))
    pe.add_argument("--output-dir", default="")
    pe.add_argument("--include-ollama-models", action="store_true")
    pe.add_argument("--skip-db-backup", action="store_true")
    pe.add_argument("--include-all-backups", action="store_true")
    pe.add_argument("--conversations-only", action="store_true")

    pi = sub.add_parser("import", help="Restore a migration ZIP bundle onto a new machine")
    pi.add_argument("--bundle", required=True)
    pi.add_argument("--target-project-dir", default="")
    pi.add_argument("--target-gemini-dir", default="")
    pi.add_argument("--skip-antigravity", action="store_true")
    pi.add_argument("--skip-project", action="store_true")
    pi.add_argument("--skip-docker-restore", action="store_true")
    pi.add_argument("--skip-ca-install", action="store_true")
    pi.add_argument("--skip-mcp-venv", action="store_true")
    pi.add_argument("--force", action="store_true")

    pv = sub.add_parser("verify", help="Verify bundle SHA-256 and SQLite database integrity")
    pv.add_argument("--bundle", required=True)

    args = p.parse_args()
    if args.command == "export":
        return export_bundle(args)
    if args.command == "import":
        return import_bundle(args)
    if args.command == "verify":
        return verify_bundle(args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
