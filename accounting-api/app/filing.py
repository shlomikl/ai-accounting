"""File naming and filing into client / month / status folders."""
import hashlib
import os
import re
import shutil
from pathlib import Path

INPUT_ROOT = Path("/files/input")
PROCESSED_ROOT = Path("/files/processed")
UNASSIGNED = "ללא_לקוח"
AUTO_FOLDERS = {"זיהוי_אוטומטי", "__auto__", UNASSIGNED}

STATUS_FOLDER = {
    "ready": "pending", "needs_review": "pending", "approved": "approved",
    "exported": "approved", "rejected": "rejected",
}


def file_hash(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def client_from_path(path: Path) -> str:
    try:
        rel = path.relative_to(INPUT_ROOT)
    except ValueError:
        return UNASSIGNED
    if len(rel.parts) > 1:
        folder = rel.parts[0]
        return UNASSIGNED if folder in AUTO_FOLDERS else folder
    return UNASSIGNED


def safe(s: str, maxlen=40) -> str:
    s = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", str(s or "")).strip()
    s = re.sub(r"\s+", "-", s)
    return s[:maxlen] or "לא-ידוע"


def normalized_name(fields: dict, ext: str) -> str:
    date = fields.get("invoice_date") or "0000-00-00"
    vendor = safe(fields.get("vendor_name") or "ספק-לא-ידוע")
    total = fields.get("total")
    amount = f"{total:.2f}".rstrip("0").rstrip(".") + "ILS" if isinstance(total, (int, float)) else "סכום-לא-ידוע"
    return f"{date}_{vendor}_{amount}{ext.lower()}"


def unique_path(p: Path) -> Path:
    if not p.exists():
        return p
    i = 2
    while True:
        cand = p.with_name(f"{p.stem}_{i}{p.suffix}")
        if not cand.exists():
            return cand
        i += 1


def target_dir(client: str, fields: dict, status: str) -> Path:
    month = (fields.get("invoice_date") or "")[:7] or "ללא-תאריך"
    return PROCESSED_ROOT / safe(client, 60) / month / STATUS_FOLDER.get(status, "pending")


def move(src: Path, dst_dir: Path, name: str) -> Path:
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst = unique_path(dst_dir / name)
    try:
        os.chmod(src, 0o644)
    except OSError:
        pass
    shutil.move(str(src), str(dst))
    return dst


def file_document(doc: dict, status: str) -> str | None:
    """Move the document file to the folder matching its status. Returns new path."""
    cur = Path(doc["stored_path"] or doc["original_path"] or "")
    if not cur.exists():
        return doc.get("stored_path")
    fields = doc.get("fields") or {}
    dst_dir = target_dir(doc["client"], fields, status)
    name = normalized_name(fields, cur.suffix or ".pdf")
    if cur.parent == dst_dir and cur.name.startswith(Path(name).stem):
        return str(cur)
    return str(move(cur, dst_dir, name))


def file_failed(doc: dict) -> str | None:
    cur = Path(doc["stored_path"] or doc["original_path"] or "")
    if not cur.exists():
        return doc.get("stored_path")
    return str(move(cur, PROCESSED_ROOT / "_failed", f"{doc['id']}_{cur.name}"))


def cleanup_empty_auto_dirs() -> int:
    """Remove empty auto-detection subfolders inside INPUT_ROOT without touching client folders."""
    removed = 0
    if not INPUT_ROOT.exists():
        return 0
    for name in AUTO_FOLDERS:
        p = INPUT_ROOT / name
        if p.is_dir():
            try:
                if not any(p.iterdir()):
                    p.rmdir()
                    removed += 1
            except OSError:
                pass
    return removed


def wipe_processed():
    if PROCESSED_ROOT.exists():
        for root_dir, _dirs, files in os.walk(PROCESSED_ROOT):
            for fn in files:
                try:
                    os.chmod(Path(root_dir) / fn, 0o644)
                except OSError:
                    pass
        for p in PROCESSED_ROOT.iterdir():
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
            else:
                p.unlink(missing_ok=True)
