"""Shared document ingestion, Ollama request building, and extraction finalization pipeline."""
import logging
import time
from pathlib import Path

from . import customer_matcher, db, emailer, extraction, filing, rules, storage, vendors
from .config import cfg
from .models import Document

log = logging.getLogger("accounting.pipeline")

IGNORED_NAMES = {"desktop.ini", "thumbs.db", ".ds_store"}
IGNORED_SUFFIX = {".tmp", ".crdownload", ".part", ".partial"}


def apply_status(doc: dict, fields: dict, extra_auto=None, edited=None, extra_issues=None) -> dict:
    issues = rules.validate(fields, doc["id"], doc.get("file_hash"))
    if extra_issues:
        existing_codes = {i["code"] for i in issues}
        for ei in extra_issues:
            if ei["code"] not in existing_codes:
                issues.append(ei)
    status = rules.status_for(issues)
    doc_copy = {**doc, "fields": fields}
    new_path = storage.archive_document(doc_copy, status)
    cols = dict(fields=fields, issues=issues, status=status, stored_path=new_path)
    if edited is not None:
        cols["edited_fields"] = edited
    if extra_auto is not None:
        cols["auto_fields"] = extra_auto
    db.update_doc(doc["id"], **cols)
    return db.get_doc(doc["id"])


def send_alert_email(doc_id: int) -> dict:
    doc = db.get_doc(doc_id)
    if not doc or not cfg()["email"].get("instant_alerts"):
        return {"sent": False}
    subject, html = emailer.alert_email(doc)
    try:
        emailer.send(subject, html)
    except Exception as e:  # noqa
        return {"sent": False, "error": str(e)}
    db.audit(doc_id, "מערכת", "alert_sent", {"subject": subject})
    return {"sent": True, "subject": subject}


def enqueue_file(path: Path, initial_status: str = "queued") -> dict:
    """Atomically claim a file from /files/input into _processing and insert a queued Document."""
    p = Path(path)
    if p.name.lower() in IGNORED_NAMES or p.suffix.lower() in IGNORED_SUFFIX or p.name.startswith(("~$", ".")):
        return {"status": "skipped", "reason": "temp/system file"}
    if not p.exists():
        return {"status": "skipped", "reason": "file not found"}

    client = filing.client_from_path(p)
    # Wait briefly for file copy completion before moving across bind mounts
    time.sleep(0.15)
    if not p.exists():
        return {"status": "skipped", "reason": "already picked up"}

    with db.session_scope() as s:
        doc = Document(
            client=client,
            original_filename=p.name,
            original_path=str(p),
            status="enqueuing",
            created_at=db.now(),
        )
        s.add(doc)
        s.flush()
        doc_id = doc.id

    try:
        stored = filing.move(p, filing.PROCESSED_ROOT / "_processing", f"{doc_id}_{p.name}")
    except FileNotFoundError:
        with db.session_scope() as s:
            d = s.get(Document, doc_id)
            if d:
                s.delete(d)
        return {"status": "skipped", "reason": "already picked up"}

    db.update_doc(
        doc_id,
        stored_path=str(stored),
        file_hash=filing.file_hash(stored),
        status=initial_status,
    )
    db.audit(doc_id, "מערכת", "received", {"file": p.name, "client": client, "status": initial_status})
    return {
        "status": initial_status,
        "doc_id": doc_id,
        "client": client,
        "file": p.name,
        "stored_path": str(stored),
    }


def build_ollama_request(
    mode: str,
    text: str,
    images: list[str],
    force_cpu: bool = False,
) -> tuple[str, str, str, dict]:
    """Return (model, system_prompt, user_prompt, ollama_chat_payload)."""
    o = cfg()["ollama"]
    is_vision = mode == "vision"
    model = (o.get("vision_model") or "").strip() if is_vision else ""
    if not model:
        model = o["model"]
    sys_p = extraction.system_prompt(mode)
    usr_p = extraction.VISION_USER_PROMPT if is_vision else extraction.user_prompt(text)
    user_msg: dict = {"role": "user", "content": usr_p}
    if is_vision:
        user_msg["images"] = images
    options: dict = {
        "temperature": float(o.get("temperature", 0.1)),
        "repeat_penalty": 1.15,
        "num_predict": 280,
        "num_ctx": int(o.get("num_ctx", 2048)),
    }
    if force_cpu:
        options["num_gpu"] = 0
    payload = {
        "model": model,
        "stream": False,
        "format": extraction.extraction_json_schema(),
        "keep_alive": o.get("keep_alive", "30m"),
        "options": options,
        "messages": [{"role": "system", "content": sys_p}, user_msg],
    }
    return model, sys_p, usr_p, payload


def mark_failed(doc_id: int, error: str, send_alert: bool = False) -> dict:
    doc = db.get_doc(doc_id)
    new_path = filing.file_failed(doc)
    db.update_doc(
        doc_id,
        status="failed",
        error=error,
        stored_path=new_path,
        processed_at=db.now(),
        issues=[rules.issue("unreadable", None, error)],
    )
    db.audit(doc_id, "מערכת", "failed", {"error": error})
    if send_alert:
        send_alert_email(doc_id)
    return {"status": "failed", "doc_id": doc_id, "error": error, "needs_alert": True}


def finalize_extraction(
    doc_id: int,
    raw_response: str,
    elapsed_seconds: float | None = None,
    model_used: str | None = None,
    send_alert: bool = False,
) -> dict:
    doc = db.get_doc(doc_id)
    if not doc:
        raise ValueError(f"Document {doc_id} not found")

    raw_obj = extraction.parse_ai_json(raw_response)
    fields, auto = extraction.normalize(raw_obj, doc.get("raw_text") or "")
    auto += vendors.apply_learning(fields)
    auto += rules.complete_amounts(fields)

    resolved_client, match_info, extra_issues = customer_matcher.apply_customer_match(doc["client"], fields)
    if resolved_client != doc["client"]:
        db.update_doc(doc_id, client=resolved_client)
        doc["client"] = resolved_client
        auto.append("client")
    if match_info:
        db.update_doc(
            doc_id,
            customer_id=match_info["customer_id"],
            customer_match_confidence=match_info["confidence"],
            customer_match_method=match_info["method"],
        )

    if elapsed_seconds is not None:
        secs = round(float(elapsed_seconds), 1)
    else:
        from datetime import datetime
        started = datetime.fromisoformat(doc["created_at"])
        secs = round((datetime.now() - started).total_seconds(), 1)

    db.update_doc(doc_id, ai_fields=fields, processed_at=db.now(), processing_seconds=secs)
    doc = apply_status(doc, dict(fields), extra_auto=auto, edited=[], extra_issues=extra_issues)
    vendors.ensure(fields)
    used_model = model_used or cfg()["ollama"]["model"]
    db.audit(doc_id, f"AI ({used_model})", "extracted", {
        "fields": fields, "auto": auto, "status": doc["status"], "seconds": secs,
        "customer_match": match_info,
        "raw": raw_obj if raw_obj else str(raw_response)[:500],
    })
    if send_alert and doc["status"] == "needs_review":
        send_alert_email(doc_id)
    return {
        "status": doc["status"],
        "doc_id": doc_id,
        "issues": doc["issues"],
        "needs_alert": doc["status"] == "needs_review",
        "seconds": secs,
    }
