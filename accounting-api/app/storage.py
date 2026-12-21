"""Pluggable document archive storage (Local / S3), integrity checks & retention policy."""
import copy
import hashlib
import hmac
import logging
import mimetypes
import os
import shutil
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, urlparse

import httpx

from . import db, filing, settings_store
from .models import Document

log = logging.getLogger("accounting.storage")

PROTECTED_STATUSES = ("approved", "exported", "ready", "needs_review")
IGNORED_FILES = {"desktop.ini", "thumbs.db", ".ds_store"}


def storage_cfg(patch: dict | None = None) -> dict:
    """Return live storage settings merged with optional unsaved patch (preserving *** secret)."""
    base = copy.deepcopy(settings_store.get_settings().get("storage") or {})
    if not isinstance(patch, dict):
        return base
    cleaned = copy.deepcopy(patch)
    if cleaned.get("s3_secret_access_key") == "***":
        cleaned["s3_secret_access_key"] = base.get("s3_secret_access_key", "")
    cleaned.pop("has_s3_secret_access_key", None)
    return settings_store.deep_merge(base, cleaned)


def is_s3_uri(stored_path: str | None) -> bool:
    return str(stored_path or "").startswith("s3://")


def _parse_s3_uri(uri: str) -> tuple[str, str]:
    rest = str(uri or "")[5:]
    parts = rest.split("/", 1)
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise ValueError(f"כתובת S3 לא תקינה: {uri}")
    return parts[0], parts[1]


def _safe_chmod(path: Path, mode: int):
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def make_writable(path: Path):
    if path.exists():
        _safe_chmod(path, 0o644)


def lock_readonly(path: Path):
    if path.exists():
        _safe_chmod(path, 0o444)


def _media_type(name: str) -> str:
    ext = Path(name).suffix.lower()
    if ext == ".pdf":
        return "application/pdf"
    guess, _ = mimetypes.guess_type(name)
    return guess or "application/octet-stream"


# ------------------------------------------------------------------ Pure-Python AWS SigV4 S3 Client
def _sign_v4(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _sigv4_key(secret: str, date_stamp: str, region: str, service: str = "s3") -> bytes:
    k_date = _sign_v4(("AWS4" + secret).encode("utf-8"), date_stamp)
    k_region = hmac.new(k_date, region.encode("utf-8"), hashlib.sha256).digest()
    k_service = hmac.new(k_region, service.encode("utf-8"), hashlib.sha256).digest()
    return hmac.new(k_service, b"aws4_request", hashlib.sha256).digest()


def _s3_url_and_host(cfg_s: dict, bucket: str, key: str = "") -> tuple[str, str, str]:
    endpoint = (cfg_s.get("s3_endpoint_url") or "").strip().rstrip("/")
    region = (cfg_s.get("s3_region") or "eu-west-1").strip() or "eu-west-1"
    if not endpoint:
        endpoint = f"https://s3.{region}.amazonaws.com"
    parsed = urlparse(endpoint)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("כתובת S3 Endpoint אינה תקינה")

    base_path = parsed.path.rstrip("/")
    clean_key = key.lstrip("/")
    if bool(cfg_s.get("s3_path_style", True)):
        raw_path = f"{base_path}/{bucket}" + (f"/{clean_key}" if clean_key else "")
        netloc = parsed.netloc
    else:
        raw_path = f"{base_path}/{clean_key}" if clean_key else (base_path or "/")
        netloc = f"{bucket}.{parsed.netloc}"

    canonical_uri = quote(raw_path or "/", safe="/~-._")
    full_url = f"{parsed.scheme}://{netloc}{canonical_uri}"
    return full_url, netloc, canonical_uri


def _s3_request(
    cfg_s: dict,
    method: str,
    bucket: str,
    key: str = "",
    data: bytes = b"",
    extra_headers: dict[str, str] | None = None,
    timeout: float = 30.0,
) -> httpx.Response:
    access_key = (cfg_s.get("s3_access_key_id") or "").strip()
    secret_key = (cfg_s.get("s3_secret_access_key") or "").strip()
    region = (cfg_s.get("s3_region") or "eu-west-1").strip() or "eu-west-1"
    if not (bucket and access_key and secret_key):
        raise ValueError("יש להשלים Bucket, Access Key ו-Secret Key עבור אחסון S3")

    url, host, canonical_uri = _s3_url_and_host(cfg_s, bucket, key)
    now = datetime.now(timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")
    payload_hash = hashlib.sha256(data).hexdigest()

    sign_headers: dict[str, str] = {
        "host": host,
        "x-amz-content-sha256": payload_hash,
        "x-amz-date": amz_date,
    }
    req_headers: dict[str, str] = {
        "x-amz-content-sha256": payload_hash,
        "x-amz-date": amz_date,
    }
    for k, v in (extra_headers or {}).items():
        lk = k.lower().strip()
        sv = str(v).strip()
        req_headers[k] = sv
        if lk.startswith("x-amz-") or lk == "content-type":
            sign_headers[lk] = sv

    sorted_keys = sorted(sign_headers.keys())
    canonical_headers = "".join(f"{k}:{sign_headers[k]}\n" for k in sorted_keys)
    signed_headers = ";".join(sorted_keys)
    canonical_request = "\n".join([
        method.upper(),
        canonical_uri,
        "",
        canonical_headers,
        signed_headers,
        payload_hash,
    ])
    scope = f"{date_stamp}/{region}/s3/aws4_request"
    string_to_sign = "\n".join([
        "AWS4-HMAC-SHA256",
        amz_date,
        scope,
        hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
    ])
    signing_key = _sigv4_key(secret_key, date_stamp, region)
    signature = hmac.new(signing_key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    req_headers["Authorization"] = (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )

    with httpx.Client(timeout=timeout) as client:
        return client.request(method.upper(), url, content=data if method.upper() == "PUT" else None, headers=req_headers)


def s3_put_object(cfg_s: dict, key: str, data: bytes, content_type: str, metadata: dict[str, str] | None = None) -> str:
    bucket = (cfg_s.get("s3_bucket") or "").strip()
    headers = {"Content-Type": content_type}
    for k, v in (metadata or {}).items():
        clean_k = "".join(ch for ch in k.lower() if ch.isalnum() or ch in "-_")
        if clean_k:
            headers[f"x-amz-meta-{clean_k}"] = str(v)
    r = _s3_request(cfg_s, "PUT", bucket, key, data=data, extra_headers=headers, timeout=45.0)
    r.raise_for_status()
    return f"s3://{bucket}/{key.lstrip('/')}"


def s3_get_object(cfg_s: dict, uri: str) -> tuple[bytes, str]:
    bucket, key = _parse_s3_uri(uri)
    r = _s3_request(cfg_s, "GET", bucket, key, timeout=30.0)
    if r.status_code == 404:
        raise FileNotFoundError(f"הקובץ לא נמצא ב-S3: {uri}")
    r.raise_for_status()
    ctype = r.headers.get("content-type") or _media_type(key)
    return r.content, ctype


def s3_head_object(cfg_s: dict, uri: str) -> dict | None:
    bucket, key = _parse_s3_uri(uri)
    r = _s3_request(cfg_s, "HEAD", bucket, key, timeout=15.0)
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return dict(r.headers)


def s3_delete_object(cfg_s: dict, uri: str) -> bool:
    bucket, key = _parse_s3_uri(uri)
    r = _s3_request(cfg_s, "DELETE", bucket, key, timeout=20.0)
    if r.status_code in (200, 204, 404):
        return r.status_code in (200, 204)
    r.raise_for_status()
    return True


# ------------------------------------------------------------------ Archive Lifecycle
def archive_document(doc: dict, status: str) -> str | None:
    """Persist processed document to configured archive backend (Local or S3)."""
    cfg_s = storage_cfg()
    cur_path = doc.get("stored_path") or doc.get("original_path") or ""

    if bool(cfg_s.get("cleanup_empty_inbox_dirs", True)):
        filing.cleanup_empty_auto_dirs()

    if is_s3_uri(cur_path):
        # Keep existing immutable S3 object key stable once uploaded
        return cur_path

    local_p = Path(cur_path) if cur_path else None
    if cfg_s.get("backend") == "s3":
        if not local_p or not local_p.exists():
            return doc.get("stored_path")
        fields = doc.get("fields") or {}
        month = (fields.get("invoice_date") or "")[:7] or "ללא-תאריך"
        st_folder = filing.STATUS_FOLDER.get(status, "pending")
        prefix = (cfg_s.get("s3_prefix") or "invoices").strip("/")
        norm = filing.normalized_name(fields, local_p.suffix or ".pdf")
        hash_prefix = (doc.get("file_hash") or "nohash")[:12]
        client_seg = filing.safe(doc.get("client") or filing.UNASSIGNED, 60)
        key = "/".join(seg for seg in (prefix, client_seg, month, st_folder, f"{hash_prefix}_{norm}") if seg)
        data = local_p.read_bytes()
        s3_uri = s3_put_object(
            cfg_s,
            key,
            data,
            _media_type(norm),
            metadata={
                "doc-id": str(doc.get("id") or ""),
                "sha256": str(doc.get("file_hash") or ""),
                "status": status,
            },
        )
        make_writable(local_p)
        local_p.unlink(missing_ok=True)
        return s3_uri

    # Local filesystem backend
    if local_p and local_p.exists():
        make_writable(local_p)
    new_path = filing.file_document(doc, status)
    if new_path and status in ("approved", "exported") and bool(cfg_s.get("immutable_approved", True)):
        lock_readonly(Path(new_path))
    return new_path


def read_document_bytes(stored_path: str) -> tuple[bytes | None, Path | None, str]:
    """Return (bytes, None, media_type) for S3 or (None, local_Path, media_type) for local files."""
    if not stored_path:
        raise FileNotFoundError("לא קיים נתיב קובץ שמור")
    if is_s3_uri(stored_path):
        data, ctype = s3_get_object(storage_cfg(), stored_path)
        return data, None, ctype
    p = Path(stored_path)
    if not p.exists():
        raise FileNotFoundError(f"הקובץ לא נמצא: {stored_path}")
    return None, p, _media_type(p.name)


# ------------------------------------------------------------------ Health, Stats & Integrity Verification
def test_storage(patch: dict | None = None) -> dict:
    cfg_s = storage_cfg(patch)
    backend = (cfg_s.get("backend") or "local").lower()
    if backend == "s3":
        bucket = (cfg_s.get("s3_bucket") or "").strip()
        r = _s3_request(cfg_s, "HEAD", bucket, timeout=12.0)
        if r.status_code not in (200, 204):
            r.raise_for_status()
        return {
            "ok": True,
            "backend": "s3",
            "bucket": bucket,
            "message": f"חיבור S3 / MinIO תקין ({bucket})",
        }

    filing.INPUT_ROOT.mkdir(parents=True, exist_ok=True)
    filing.PROCESSED_ROOT.mkdir(parents=True, exist_ok=True)
    probe = filing.PROCESSED_ROOT / ".storage_probe.tmp"
    probe.write_text("ok", encoding="utf-8")
    probe.unlink(missing_ok=True)
    usage = shutil.disk_usage(filing.PROCESSED_ROOT)
    free_gb = round(usage.free / (1024**3), 2)
    return {
        "ok": True,
        "backend": "local",
        "free_gb": free_gb,
        "message": f"אחסון מקומי תקין ונגיש לכתיבה ({free_gb} GB פנויים בדיסק)",
    }


def _scan_dir(root: Path) -> tuple[int, int, dict[str, int]]:
    count = 0
    total_bytes = 0
    by_bucket: dict[str, int] = {}
    if not root.exists():
        return 0, 0, {}
    for p in root.rglob("*"):
        if not p.is_file():
            continue
        if p.name.lower() in IGNORED_FILES or p.name.startswith(("~$", ".")):
            continue
        try:
            st = p.stat()
        except OSError:
            continue
        count += 1
        total_bytes += st.st_size
        try:
            rel = p.relative_to(root)
            parts = rel.parts
            if parts and parts[0].startswith("_"):
                bname = parts[0]
            elif len(parts) >= 3 and parts[2] in ("approved", "pending", "rejected"):
                bname = parts[2]
            else:
                bname = "other"
            by_bucket[bname] = by_bucket.get(bname, 0) + 1
        except ValueError:
            pass
    return count, total_bytes, by_bucket


def get_storage_stats() -> dict:
    cfg_s = storage_cfg()
    now_ts = time.time()
    inbox_files = 0
    inbox_stuck_files = 0
    if filing.INPUT_ROOT.exists():
        for p in filing.INPUT_ROOT.rglob("*"):
            if not p.is_file():
                continue
            if p.name.lower() in IGNORED_FILES or p.name.startswith(("~$", ".")):
                continue
            inbox_files += 1
            try:
                if now_ts - p.stat().st_mtime > 600:
                    inbox_stuck_files += 1
            except OSError:
                pass

    proc_count, proc_bytes, by_folder = _scan_dir(filing.PROCESSED_ROOT)
    filing.PROCESSED_ROOT.mkdir(parents=True, exist_ok=True)
    disk = shutil.disk_usage(filing.PROCESSED_ROOT)

    by_status: dict[str, int] = {}
    s3_docs = 0
    local_docs = 0
    with db.session_scope() as s:
        for d in s.query(Document.status, Document.stored_path).all():
            by_status[d.status] = by_status.get(d.status, 0) + 1
            if d.stored_path:
                if is_s3_uri(d.stored_path):
                    s3_docs += 1
                else:
                    local_docs += 1

    return {
        "backend": (cfg_s.get("backend") or "local").lower(),
        "immutable_approved": bool(cfg_s.get("immutable_approved", True)),
        "retention_approved_years": int(cfg_s.get("retention_approved_years", 7)),
        "retention_rejected_days": int(cfg_s.get("retention_rejected_days", 90)),
        "retention_failed_days": int(cfg_s.get("retention_failed_days", 30)),
        "inbox_files": inbox_files,
        "inbox_stuck_files": inbox_stuck_files,
        "archive_files": proc_count,
        "archive_mb": round(proc_bytes / (1024**2), 2),
        "archive_by_folder": by_folder,
        "db_docs_by_status": by_status,
        "db_local_refs": local_docs,
        "db_s3_refs": s3_docs,
        "disk": {
            "total_gb": round(disk.total / (1024**3), 1),
            "used_gb": round(disk.used / (1024**3), 1),
            "free_gb": round(disk.free / (1024**3), 1),
            "used_pct": round((disk.used / disk.total) * 100, 1) if disk.total else 0.0,
        },
    }


def verify_archive_integrity(actor: str = "admin") -> dict:
    """Verify every archived Document exists on disk / S3 and matches its SHA-256 hash."""
    cfg_s = storage_cfg()
    checked = 0
    ok_count = 0
    missing: list[dict] = []
    corrupted: list[dict] = []
    errors: list[str] = []

    with db.session_scope() as s:
        rows = (
            s.query(Document)
            .filter(Document.stored_path.isnot(None), Document.status != "processing")
            .order_by(Document.id)
            .all()
        )
        snapshot = [
            {
                "id": d.id,
                "client": d.client,
                "filename": d.original_filename,
                "status": d.status,
                "stored_path": d.stored_path,
                "file_hash": d.file_hash,
            }
            for d in rows
        ]

    for d in snapshot:
        sp = d["stored_path"]
        checked += 1
        entry = {
            "id": d["id"],
            "client": d["client"],
            "filename": d["filename"],
            "status": d["status"],
            "stored_path": sp,
        }
        if is_s3_uri(sp):
            try:
                head = s3_head_object(cfg_s, sp)
                if head is None:
                    missing.append(entry)
                else:
                    ok_count += 1
            except Exception as exc:  # noqa
                errors.append(f"doc #{d['id']}: {exc}")
            continue

        p = Path(sp)
        if not p.exists():
            missing.append(entry)
            continue
        if d["file_hash"]:
            actual = filing.file_hash(p)
            if actual != d["file_hash"]:
                corrupted.append({**entry, "expected_hash": d["file_hash"], "actual_hash": actual})
                continue
        ok_count += 1

    db.audit(
        None,
        actor,
        "storage_integrity_checked",
        {"checked": checked, "ok": ok_count, "missing": len(missing), "corrupted": len(corrupted)},
    )
    return {
        "ok": len(missing) == 0 and len(corrupted) == 0 and len(errors) == 0,
        "checked": checked,
        "verified_ok": ok_count,
        "missing": missing[:50],
        "corrupted": corrupted[:50],
        "missing_count": len(missing),
        "corrupted_count": len(corrupted),
        "errors": errors[:20],
    }


# ------------------------------------------------------------------ Retention Policy Enforcement
def _parse_dt(val: str | None) -> datetime | None:
    s = str(val or "").strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
        return dt
    except ValueError:
        try:
            return datetime.strptime(s[:10], "%Y-%m-%d")
        except ValueError:
            return None


def _delete_archived(cfg_s: dict, stored_path: str, dry_run: bool) -> int:
    """Delete local or S3 archived object, returning bytes freed."""
    if is_s3_uri(stored_path):
        head = s3_head_object(cfg_s, stored_path)
        size = int((head or {}).get("content-length") or 0)
        if not dry_run:
            s3_delete_object(cfg_s, stored_path)
        return size
    p = Path(stored_path)
    if not p.exists():
        return 0
    size = p.stat().st_size
    if not dry_run:
        make_writable(p)
        p.unlink(missing_ok=True)
    return size


def run_retention_cleanup(actor: str = "system", dry_run: bool = False) -> dict:
    """Enforce retention rules safely: NEVER delete approved, exported, ready, or needs_review docs."""
    cfg_s = storage_cfg()
    now_local = datetime.now()
    rej_days = int(cfg_s.get("retention_rejected_days") or 0)
    fail_days = int(cfg_s.get("retention_failed_days") or 0)
    proc_hours = int(cfg_s.get("retention_processing_hours") or 0)
    appr_years = int(cfg_s.get("retention_approved_years") or 7)
    clean_inbox_dirs = bool(cfg_s.get("cleanup_empty_inbox_dirs", True))

    purged_rejected = 0
    purged_failed = 0
    cleaned_orphans = 0
    cleaned_empty_dirs = 0
    bytes_freed = 0
    eligible_cold = 0
    errors: list[str] = []

    rej_cutoff = now_local - timedelta(days=rej_days) if rej_days > 0 else None
    fail_cutoff = now_local - timedelta(days=fail_days) if fail_days > 0 else None
    cold_cutoff = now_local - timedelta(days=365 * appr_years)

    with db.session_scope() as s:
        docs = s.query(Document).all()
        active_proc_paths = {
            str(d.stored_path) for d in docs if d.status == "processing" and d.stored_path
        }
        for d in docs:
            if d.status in ("approved", "exported"):
                dt_inv = _parse_dt((d.fields or {}).get("invoice_date")) or _parse_dt(d.created_at)
                if dt_inv and dt_inv < cold_cutoff:
                    eligible_cold += 1
                continue
            if not d.stored_path:
                continue

            ref_dt = _parse_dt(d.processed_at) or _parse_dt(d.created_at)
            if d.status == "rejected" and rej_cutoff and ref_dt and ref_dt < rej_cutoff:
                try:
                    freed = _delete_archived(cfg_s, d.stored_path, dry_run)
                    bytes_freed += freed
                    purged_rejected += 1
                    if not dry_run:
                        d.stored_path = None
                        db.audit(d.id, actor, "retention_purged", {"status": "rejected", "bytes": freed})
                except Exception as exc:  # noqa
                    errors.append(f"rejected #{d.id}: {exc}")
            elif d.status == "failed" and fail_cutoff and ref_dt and ref_dt < fail_cutoff:
                try:
                    freed = _delete_archived(cfg_s, d.stored_path, dry_run)
                    bytes_freed += freed
                    purged_failed += 1
                    if not dry_run:
                        d.stored_path = None
                        db.audit(d.id, actor, "retention_purged", {"status": "failed", "bytes": freed})
                except Exception as exc:  # noqa
                    errors.append(f"failed #{d.id}: {exc}")

    # Clean orphaned temporary files inside _processing/ older than retention_processing_hours
    proc_dir = filing.PROCESSED_ROOT / "_processing"
    if proc_hours > 0 and proc_dir.exists():
        cutoff_epoch = time.time() - proc_hours * 3600
        for p in proc_dir.iterdir():
            if not p.is_file() or str(p) in active_proc_paths:
                continue
            try:
                st = p.stat()
                if st.st_mtime < cutoff_epoch:
                    bytes_freed += st.st_size
                    cleaned_orphans += 1
                    if not dry_run:
                        make_writable(p)
                        p.unlink(missing_ok=True)
            except OSError as exc:
                errors.append(f"orphan {p.name}: {exc}")

    # Prune empty processed month/status dirs (never touch _processing or active dirs)
    if not dry_run and filing.PROCESSED_ROOT.exists():
        for root_dir, dirs, files in os.walk(filing.PROCESSED_ROOT, topdown=False):
            rp = Path(root_dir)
            if rp == filing.PROCESSED_ROOT or rp.name == "_processing":
                continue
            if not dirs and not files:
                try:
                    rp.rmdir()
                    cleaned_empty_dirs += 1
                except OSError:
                    pass

    if clean_inbox_dirs and not dry_run:
        cleaned_empty_dirs += filing.cleanup_empty_auto_dirs()

    if not dry_run:
        db.audit(
            None,
            actor,
            "retention_cleanup_run",
            {
                "purged_rejected": purged_rejected,
                "purged_failed": purged_failed,
                "cleaned_orphans": cleaned_orphans,
                "cleaned_empty_dirs": cleaned_empty_dirs,
                "bytes_freed": bytes_freed,
                "eligible_for_cold_archive": eligible_cold,
            },
        )

    return {
        "ok": len(errors) == 0,
        "dry_run": dry_run,
        "purged_rejected": purged_rejected,
        "purged_failed": purged_failed,
        "cleaned_orphans": cleaned_orphans,
        "cleaned_empty_dirs": cleaned_empty_dirs,
        "bytes_freed": bytes_freed,
        "mb_freed": round(bytes_freed / (1024**2), 2),
        "eligible_for_cold_archive": eligible_cold,
        "errors": errors,
    }
