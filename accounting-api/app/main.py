"""AI Accounting Demo v2 - Secure PostgreSQL FastAPI backend."""
import base64
import binascii
import hmac
import json
import logging
import os
import re
import socket
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Literal
from urllib.parse import parse_qs

import httpx
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import text

from . import (
    channels, customer_matcher, db, diagnostics, emailer, exporter, extraction, filing,
    llm_rules_store, pipeline, rules, security, settings_store, storage, vendors,
)
from .config import cfg, export_profiles
from .connectors import get_connector
from .models import AuditLog, Batch, Customer, Document, IntegrationRun, User

STATIC = Path(__file__).parent.parent / "static"
IGNORED_NAMES = {"desktop.ini", "thumbs.db", ".ds_store"}
IGNORED_SUFFIX = {".tmp", ".crdownload", ".part", ".partial"}
MAX_UPLOAD_BYTES = 15 * 1024 * 1024
ALLOWED_UPLOAD_EXT = {".pdf", ".jpg", ".jpeg", ".png", ".webp"}
INSTANCE_ID = socket.gethostname()


class JsonFormatter(logging.Formatter):
    def format(self, record):
        payload = {
            "ts": datetime.utcnow().isoformat(timespec="seconds") + "Z",
            "level": record.levelname,
            "logger": record.name,
            "msg": security.redact_text(record.getMessage()),
        }
        if hasattr(record, "req_id"):
            payload["req_id"] = record.req_id
        return json.dumps(payload, ensure_ascii=False)


def _configure_logging():
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    h = logging.StreamHandler()
    h.setFormatter(JsonFormatter())
    root.handlers = [h]


_configure_logging()
app_log = logging.getLogger("accounting.app")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    with db.advisory_lock(8421002):
        security.ensure_default_admin()
        settings_store.get_settings()
        llm_rules_store.ensure_default_rules()
    app_log.info(f"Accounting API v2 started on replica {INSTANCE_ID} (PostgreSQL + TLS)")
    yield


app = FastAPI(title="AI Accounting Demo v2", lifespan=lifespan)


@app.middleware("http")
async def security_and_logging_middleware(request: Request, call_next):
    req_id = uuid.uuid4().hex[:12]
    start = time.time()
    response = await call_next(request)
    ms = round((time.time() - start) * 1000, 1)
    response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data: blob:; style-src 'self'; "
        "script-src 'self'; frame-src 'self'; frame-ancestors 'self'"
    )
    response.headers["X-Request-ID"] = req_id
    response.headers["X-Instance-Id"] = INSTANCE_ID
    if request.url.path.startswith("/static/") or request.url.path == "/":
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
    if not request.url.path.startswith("/static/"):
        app_log.info(f"{request.method} {request.url.path} -> {response.status_code} ({ms}ms)", extra={"req_id": req_id})
    return response


# ====================================================================== schemas
class LoginReq(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class ChangePasswordReq(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


class CreateUserReq(BaseModel):
    username: str = Field(min_length=2, max_length=64, pattern=r"^[a-zA-Z0-9_.\-]+$")
    display_name: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=8, max_length=128)
    role: str = Field(default="bookkeeper", pattern=r"^(admin|bookkeeper)$")
    must_change_password: bool = True


class UpdateUserReq(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=120)
    role: str | None = Field(default=None, pattern=r"^(admin|bookkeeper)$")
    is_active: bool | None = None
    reset_password: str | None = Field(default=None, min_length=8, max_length=128)


class IngestReq(BaseModel):
    path: str


class ChannelIngestReq(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    content_base64: str = Field(min_length=1)
    source: Literal["email", "whatsapp", "api"] = "api"
    sender: str | None = Field(default=None, max_length=255)
    subject: str | None = Field(default=None, max_length=255)
    client: str | None = Field(default=None, max_length=120)


class ExtractionReq(BaseModel):
    raw: object = None


class FailReq(BaseModel):
    error: str = "שגיאה בעיבוד"


class FieldsReq(BaseModel):
    fields: dict = {}
    client: str | None = None


class ApproveReq(BaseModel):
    fields: dict | None = None
    client: str | None = None
    force: bool = False


class RejectReq(BaseModel):
    reason: str = ""


class ValidateReq(BaseModel):
    fields: dict
    doc_id: int | None = None


class BatchReq(BaseModel):
    formats: list[str] = ["hashavshevet"]
    client: str | None = None


class ClientReq(BaseModel):
    client: str | None = None


class IntegrationImportReq(BaseModel):
    doc_ids: list[int] | None = None
    client: str | None = None


class OllamaTestReq(BaseModel):
    model: str = Field(min_length=1, max_length=128)


RuleCategory = Literal["doc_type", "vendor", "customer", "amounts", "dates", "general"]
RuleScope = Literal["both", "text", "vision"]


class LlmRuleCreateReq(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    category: RuleCategory = "general"
    applies_to: RuleScope = "both"
    instruction: str = Field(min_length=1, max_length=2000)
    priority: int = Field(default=100, ge=0, le=9999)
    enabled: bool = True


class LlmRuleUpdateReq(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    category: RuleCategory | None = None
    applies_to: RuleScope | None = None
    instruction: str | None = Field(default=None, min_length=1, max_length=2000)
    priority: int | None = Field(default=None, ge=0, le=9999)
    enabled: bool | None = None


class LlmRuleRestoreReq(BaseModel):
    replace: bool = False


class LlmRuleImportItem(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    category: RuleCategory = "general"
    applies_to: RuleScope = "both"
    instruction: str = Field(min_length=1, max_length=2000)
    priority: int = Field(default=100, ge=0, le=9999)
    enabled: bool = True


class LlmRuleImportReq(BaseModel):
    mode: Literal["merge", "replace"] = "merge"
    rules: list[LlmRuleImportItem] = Field(min_length=1, max_length=200)


# ====================================================================== helpers
def _set_session_cookie(response: Response, raw_token: str):
    response.set_cookie(
        key=security.COOKIE_NAME,
        value=raw_token,
        httponly=True,
        secure=True,
        samesite="strict",
        max_age=security.ABSOLUTE_HOURS * 3600,
        path="/",
    )


def public(doc: dict | None, full=False):
    if doc is None:
        return None
    d = dict(doc)
    if not full:
        d.pop("raw_text", None)
    d["stored_filename"] = Path(d.get("stored_path") or "").name
    return d


def must_doc(doc_id: int) -> dict:
    doc = db.get_doc(doc_id)
    if not doc:
        raise HTTPException(404, "המסמך לא נמצא")
    return doc


apply_status = pipeline.apply_status


def diff_fields(old: dict, new: dict):
    return {k: {"from": old.get(k), "to": new.get(k)} for k in new if old.get(k) != new.get(k)}


def clean_user_fields(fields: dict):
    out = {}
    for k, v in fields.items():
        if k not in extraction.FIELD_KEYS:
            continue
        if v == "":
            v = None
        if k in extraction.NUM_FIELDS:
            v = extraction.to_number(v)
        elif k == "invoice_date":
            v = extraction.to_date(v) if v else None
        elif k in ("vendor_tax_id", "customer_tax_id", "allocation_number"):
            v = extraction.digits(v)
        out[k] = v
    return out


# ====================================================================== auth & users
@app.post("/api/auth/login")
def login(req: LoginReq, request: Request, response: Response):
    user, raw_token, sess = security.authenticate_user(req.username, req.password, request)
    _set_session_cookie(response, raw_token)
    return {
        "user": {
            "id": user.id,
            "username": user.username,
            "display_name": user.display_name,
            "role": user.role,
            "must_change_password": user.must_change_password,
        },
        "csrf_token": sess.csrf_token,
    }


@app.post("/api/auth/logout")
def logout(request: Request, response: Response, auth=Depends(security.verify_csrf)):
    user, _sess = auth
    security.delete_session(request)
    response.delete_cookie(security.COOKIE_NAME, path="/")
    db.audit(None, user.username, "logout", None)
    return {"ok": True}


@app.get("/api/auth/me")
def me(auth=Depends(security.require_user_allow_pwchange)):
    user, sess = auth
    return {
        "user": {
            "id": user.id,
            "username": user.username,
            "display_name": user.display_name,
            "role": user.role,
            "must_change_password": user.must_change_password,
        },
        "csrf_token": sess.csrf_token,
    }


@app.post("/api/auth/change-password")
def change_password(req: ChangePasswordReq, request: Request, response: Response,
                    auth=Depends(security.verify_csrf)):
    user, sess = auth
    if req.new_password.strip().lower() == "admin" or req.new_password == user.username:
        raise HTTPException(400, "יש לבחור סיסמה חזקה יותר השונה משם המשתמש ומ-'admin'")
    with db.session_scope() as s:
        u = s.get(User, user.id)
        if not security.verify_password(u.password_hash, req.current_password):
            raise HTTPException(400, "הסיסמה הנוכחית שגויה")
        u.password_hash = security.hash_password(req.new_password)
        u.must_change_password = False
        new_raw, new_sess = security.rotate_session(sess.id, u, request)
    _set_session_cookie(response, new_raw)
    db.audit(None, user.username, "password_changed", None)
    return {"ok": True, "csrf_token": new_sess.csrf_token}


@app.get("/api/users")
def list_users(_auth=Depends(security.require_admin)):
    with db.session_scope() as s:
        rows = s.query(User).order_by(User.id).all()
        return [{
            "id": u.id, "username": u.username, "display_name": u.display_name,
            "role": u.role, "is_active": u.is_active, "must_change_password": u.must_change_password,
            "last_login_at": u.last_login_at.isoformat() if u.last_login_at else None,
        } for u in rows]


@app.post("/api/users")
def create_user(req: CreateUserReq, auth=Depends(security.require_admin), _csrf=Depends(security.verify_csrf)):
    actor, _ = auth
    uname = req.username.strip().lower()
    with db.session_scope() as s:
        if s.query(User).filter(User.username == uname).first():
            raise HTTPException(409, "שם משתמש זה כבר קיים במערכת")
        u = User(
            username=uname,
            display_name=req.display_name.strip(),
            password_hash=security.hash_password(req.password),
            role=req.role,
            is_active=True,
            must_change_password=req.must_change_password,
        )
        s.add(u)
        s.flush()
        uid = u.id
    db.audit(None, actor.username, "user_created", {"username": uname, "role": req.role})
    return {"id": uid, "username": uname}


@app.patch("/api/users/{uid}")
def update_user(uid: int, req: UpdateUserReq, auth=Depends(security.require_admin), _csrf=Depends(security.verify_csrf)):
    actor, _ = auth
    with db.session_scope() as s:
        u = s.get(User, uid)
        if not u:
            raise HTTPException(404, "המשתמש לא נמצא")
        if u.id == actor.id and req.is_active is False:
            raise HTTPException(400, "לא ניתן להשבית את המשתמש המחובר כעת")
        if req.display_name is not None:
            u.display_name = req.display_name.strip()
        if req.role is not None:
            u.role = req.role
        if req.is_active is not None:
            u.is_active = req.is_active
        if req.reset_password is not None:
            u.password_hash = security.hash_password(req.reset_password)
            u.must_change_password = True
            u.failed_attempts = 0
            u.locked_until = None
    db.audit(None, actor.username, "user_updated", {"target_user_id": uid})
    return {"ok": True}


# ====================================================================== service pipeline (n8n + bearer token)
def _save_channel_file(
    filename: str,
    data: bytes,
    source: str,
    sender: str = "",
    subject: str = "",
    client: str | None = None,
    actor: str | None = None,
) -> dict:
    clean_name = _sanitize_upload_name(filename)
    ext = Path(clean_name).suffix.lower()
    if ext not in ALLOWED_UPLOAD_EXT:
        raise HTTPException(400, f"סוג קובץ לא מורשה: {clean_name} (מותר PDF/JPG/PNG/WEBP)")
    if len(data) == 0:
        raise HTTPException(400, f"הקובץ {clean_name} ריק")
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(400, f"הקובץ {clean_name} גדול מדי (מקסימום 15MB)")
    if not _check_magic(ext, data[:16]):
        raise HTTPException(400, f"תוכן הקובץ {clean_name} אינו תואם לסיומת {ext}")

    matched_by = None
    if client and client.strip() not in ("", "__auto__", filing.UNASSIGNED):
        folder = filing.safe(client.strip(), 60)
    else:
        matched = customer_matcher.match_customer_by_sender(sender)
        if matched:
            folder = filing.safe(matched["name"], 60)
            matched_by = matched["method"]
        else:
            folder = "זיהוי_אוטומטי"

    target_dir = (filing.INPUT_ROOT / folder).resolve()
    input_root_res = filing.INPUT_ROOT.resolve()
    if input_root_res not in target_dir.parents and target_dir != input_root_res:
        raise HTTPException(400, "תיקיית לקוח לא חוקית")
    target_dir.mkdir(parents=True, exist_ok=True)

    dst = filing.unique_path(target_dir / clean_name)
    tmp = dst.with_suffix(dst.suffix + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(dst)

    db.audit(
        None,
        actor or f"n8n:{source}",
        f"ingested_{source}",
        {
            "file": dst.name,
            "client": folder,
            "bytes": len(data),
            "sender": sender,
            "subject": subject,
            "matched_by": matched_by,
        },
    )
    return {
        "ok": True,
        "filename": dst.name,
        "client": folder,
        "path": str(dst),
        "bytes": len(data),
        "source": source,
        "sender": sender,
        "matched_by": matched_by,
        "instance": INSTANCE_ID,
    }


@app.post("/api/ingest/upload", dependencies=[Depends(security.require_service_token)])
def ingest_upload(req: ChannelIngestReq):
    """Receive base64 invoice attachments from Email (IMAP/Graph), WhatsApp, or API channels."""
    raw_b64 = (req.content_base64 or "").strip()
    if "," in raw_b64 and raw_b64.lower().startswith("data:"):
        raw_b64 = raw_b64.split(",", 1)[1]
    try:
        data = base64.b64decode(raw_b64, validate=False)
    except (ValueError, binascii.Error) as exc:
        raise HTTPException(400, f"תוכן Base64 לא תקין: {exc}") from exc

    return _save_channel_file(
        filename=req.filename,
        data=data,
        source=req.source,
        sender=req.sender or "",
        subject=req.subject or "",
        client=req.client,
        actor=f"n8n:{req.source}",
    )


@app.post("/api/ingest/enqueue", dependencies=[Depends(security.require_service_token)])
def ingest_enqueue(req: IngestReq):
    """Fast non-blocking enqueue for the parallel invoice-worker pool (~20ms)."""
    return pipeline.enqueue_file(Path(req.path), initial_status="queued")


@app.post("/api/ingest", dependencies=[Depends(security.require_service_token)])
def ingest(req: IngestReq):
    enq = pipeline.enqueue_file(Path(req.path), initial_status="processing")
    if enq.get("status") == "skipped":
        return enq
    doc_id = enq["doc_id"]
    stored = Path(enq["stored_path"])
    try:
        mode, text, images = extraction.read_document(stored)
    except extraction.UnreadableDocument as e:
        return pipeline.mark_failed(doc_id, str(e))
    db.update_doc(doc_id, mode=mode, raw_text=text)
    model, sys_p, usr_p, ollama_payload = pipeline.build_ollama_request(mode, text, images)
    return {
        "status": "processing",
        "doc_id": doc_id,
        "client": enq["client"],
        "mode": mode,
        "file": enq["file"],
        "system_prompt": sys_p,
        "user_prompt": usr_p,
        "ollama_request": ollama_payload,
    }


def _fail(doc_id: int, error: str):
    return pipeline.mark_failed(doc_id, error)


@app.post("/api/documents/{doc_id}/extraction", dependencies=[Depends(security.require_service_token)])
def save_extraction(doc_id: int, req: ExtractionReq):
    must_doc(doc_id)
    return pipeline.finalize_extraction(doc_id, req.raw)


@app.post("/api/documents/{doc_id}/fail", dependencies=[Depends(security.require_service_token)])
def fail(doc_id: int, req: FailReq):
    must_doc(doc_id)
    return _fail(doc_id, req.error)


@app.post("/api/documents/{doc_id}/alert", dependencies=[Depends(security.require_service_token)])
def alert(doc_id: int):
    must_doc(doc_id)
    return pipeline.send_alert_email(doc_id)


@app.post("/api/service/summary/send", dependencies=[Depends(security.require_service_token)])
def service_summary_send():
    return _send_summary_impl()


@app.post("/api/service/warmup", dependencies=[Depends(security.require_service_token)])
def service_warmup():
    return _warmup_impl()


# ====================================================================== dashboard API (authenticated)
@app.get("/api/documents")
def list_docs(status: str | None = None, client: str | None = None, _auth=Depends(security.require_user)):
    with db.session_scope() as s:
        q = s.query(Document)
        if status:
            q = q.filter(Document.status.in_(status.split(",")))
        if client:
            q = q.filter(Document.client == client)
        rows = q.order_by(Document.id.desc()).all()
        custs = {c.id: c.name for c in s.query(Customer).all()}
        out = []
        for r in rows:
            d = public(db.doc_to_dict(r))
            d["matched_customer_name"] = custs.get(r.customer_id) if r.customer_id else None
            out.append(d)
        return out


@app.get("/api/documents/{doc_id}")
def get_doc(doc_id: int, _auth=Depends(security.require_user)):
    d = public(must_doc(doc_id), full=True)
    if d.get("customer_id"):
        with db.session_scope() as s:
            c = s.get(Customer, d["customer_id"])
            d["matched_customer_name"] = c.name if c else None
    return d


@app.get("/api/documents/{doc_id}/file")
def get_file(doc_id: int, request: Request, _auth=Depends(security.require_user)):
    doc = must_doc(doc_id)
    fhash = doc.get("file_hash") or ""
    etag = f'"{fhash}"' if fhash else None
    if etag and request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag, "Cache-Control": "private, max-age=300"})

    sp = doc.get("stored_path") or ""
    try:
        raw_bytes, local_path, media = storage.read_document_bytes(sp)
    except FileNotFoundError:
        raise HTTPException(404, "הקובץ לא נמצא") from None
    except Exception as exc:  # noqa
        raise HTTPException(502, f"שגיאה בקריאת הקובץ מהארכיון: {exc}") from exc

    hdrs = {"Content-Disposition": "inline", "Cache-Control": "private, max-age=300"}
    if etag:
        hdrs["ETag"] = etag
    if raw_bytes is not None:
        return Response(content=raw_bytes, media_type=media, headers=hdrs)
    return FileResponse(local_path, media_type=media, headers=hdrs)


@app.get("/api/documents/{doc_id}/audit")
def get_audit(doc_id: int, _auth=Depends(security.require_user)):
    with db.session_scope() as s:
        rows = s.query(AuditLog).filter(AuditLog.document_id == doc_id).order_by(AuditLog.id).all()
        return [{
            "id": r.id, "document_id": r.document_id, "ts": r.ts,
            "actor": r.actor, "action": r.action, "details": r.details,
        } for r in rows]


@app.post("/api/validate")
def validate_preview(req: ValidateReq, _auth=Depends(security.require_user), _csrf=Depends(security.verify_csrf)):
    fields = clean_user_fields(req.fields)
    doc = db.get_doc(req.doc_id) if req.doc_id else None
    issues = rules.validate(fields, req.doc_id, doc.get("file_hash") if doc else None)
    return {"issues": issues, "status": rules.status_for(issues), "fields": fields}


EDITABLE = ("ready", "needs_review")


def _save_fields(doc: dict, new_fields: dict, actor: str, new_client: str | None = None):
    if doc["status"] not in EDITABLE:
        raise HTTPException(409, "לא ניתן לערוך מסמך בסטטוס זה (יש לפתוח מחדש)")
    fields = {**(doc["fields"] or {}), **clean_user_fields(new_fields)}
    changes = diff_fields(doc["fields"] or {}, fields)
    if new_client is not None:
        new_client = new_client.strip()
        if new_client and new_client != doc["client"]:
            changes["client"] = {"from": doc["client"], "to": new_client}
            db.update_doc(doc["id"], client=new_client)
            doc = {**doc, "client": new_client}
    ai = doc.get("ai_fields") or {}
    edited = sorted({k for k in fields if fields.get(k) != ai.get(k)})
    doc = apply_status(doc, fields, edited=edited)
    if changes:
        db.audit(doc["id"], actor, "edited", changes)
    return doc


@app.patch("/api/documents/{doc_id}")
def edit_doc(doc_id: int, req: FieldsReq, auth=Depends(security.require_user), _csrf=Depends(security.verify_csrf)):
    user, _ = auth
    return public(_save_fields(must_doc(doc_id), req.fields, user.display_name, req.client))


@app.post("/api/documents/{doc_id}/approve")
def approve(doc_id: int, req: ApproveReq, auth=Depends(security.require_user), _csrf=Depends(security.verify_csrf)):
    user, _ = auth
    doc = must_doc(doc_id)
    if req.fields is not None or req.client is not None:
        doc = _save_fields(doc, req.fields or {}, user.display_name, req.client)
    if doc["status"] not in EDITABLE:
        raise HTTPException(409, "המסמך אינו ממתין לאישור")
    errors = [i for i in doc["issues"] if i["severity"] == "error"]
    if errors and not req.force:
        return JSONResponse({"detail": "יש חריגים פתוחים", "issues": errors}, status_code=409)
    return public(_approve(doc, user.display_name, forced=bool(errors)))


def _approve(doc: dict, actor: str, forced=False):
    learned = vendors.learn(doc["fields"], actor)
    new_path = storage.archive_document(doc, "approved")
    db.update_doc(doc["id"], status="approved", approved_at=db.now(), approved_by=actor, stored_path=new_path)
    db.audit(doc["id"], actor, "approved", {"forced_with_issues": forced} if forced else None)
    if learned:
        db.audit(doc["id"], "מערכת", "learned", {
            "vendor": doc["fields"].get("vendor_name"),
            "category": doc["fields"].get("expense_category"),
        })
    return db.get_doc(doc["id"])


@app.post("/api/documents/{doc_id}/reject")
def reject(doc_id: int, req: RejectReq, auth=Depends(security.require_user), _csrf=Depends(security.verify_csrf)):
    user, _ = auth
    doc = must_doc(doc_id)
    if doc["status"] in ("exported", "processing"):
        raise HTTPException(409, "לא ניתן לדחות מסמך בסטטוס זה")
    new_path = storage.archive_document(doc, "rejected") if doc["status"] != "failed" else doc["stored_path"]
    db.update_doc(doc_id, status="rejected", reject_reason=req.reason, stored_path=new_path)
    db.audit(doc_id, user.display_name, "rejected", {"reason": req.reason})
    return public(db.get_doc(doc_id))


@app.post("/api/documents/{doc_id}/revert")
def revert(doc_id: int, auth=Depends(security.require_user), _csrf=Depends(security.verify_csrf)):
    user, _ = auth
    doc = must_doc(doc_id)
    if doc["status"] not in EDITABLE:
        raise HTTPException(409, "לא ניתן לבטל שינויים בסטטוס זה")
    doc = apply_status(doc, dict(doc["ai_fields"] or {}), edited=[])
    db.audit(doc_id, user.display_name, "reverted", None)
    return public(doc)


@app.post("/api/documents/{doc_id}/reopen")
def reopen(doc_id: int, auth=Depends(security.require_user), _csrf=Depends(security.verify_csrf)):
    user, _ = auth
    doc = must_doc(doc_id)
    if doc["status"] not in ("approved", "rejected"):
        raise HTTPException(409, "ניתן לפתוח מחדש רק מסמך מאושר (שטרם יוצא) או נדחה")
    db.update_doc(doc_id, approved_at=None, approved_by=None, reject_reason=None)
    doc = apply_status(db.get_doc(doc_id), doc["fields"])
    db.audit(doc_id, user.display_name, "reopened", None)
    return public(doc)


@app.post("/api/approve-all-valid")
def approve_all(req: ClientReq, auth=Depends(security.require_user), _csrf=Depends(security.verify_csrf)):
    user, _ = auth
    with db.session_scope() as s:
        q = s.query(Document).filter(Document.status == "ready")
        if req.client:
            q = q.filter(Document.client == req.client)
        docs = [db.doc_to_dict(d) for d in q.all()]
    for d in docs:
        _approve(d, user.display_name)
    with db.session_scope() as s:
        q2 = s.query(Document).filter(Document.status == "needs_review")
        if req.client:
            q2 = q2.filter(Document.client == req.client)
        rem = q2.count()
    return {"approved": len(docs), "remaining_review": rem}


# ------------------------------------------------------------------ Upload (Item 10)
def _check_magic(ext: str, head: bytes) -> bool:
    if ext == ".pdf":
        return head.startswith(b"%PDF-")
    if ext in (".jpg", ".jpeg"):
        return head.startswith(b"\xff\xd8\xff")
    if ext == ".png":
        return head.startswith(b"\x89PNG\r\n\x1a\n")
    if ext == ".webp":
        return len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP"
    return False


def _sanitize_upload_name(name: str) -> str:
    base = Path(name or "invoice.pdf").name
    base = re.sub(r'[\\/:*?"<>|\r\n\t\x00]+', "_", base).strip(" .")
    return base[:140] or "invoice.pdf"


@app.post("/api/upload")
async def upload_invoices(
    client: str = Form(default="__auto__"),
    files: list[UploadFile] = File(...),
    auth=Depends(security.require_user),
    _csrf=Depends(security.verify_csrf),
):
    user, _ = auth
    if not files:
        raise HTTPException(400, "לא נבחרו קבצים להעלאה")

    folder = "זיהוי_אוטומטי" if (not client or client in ("__auto__", filing.UNASSIGNED)) else filing.safe(client, 60)
    target_dir = (filing.INPUT_ROOT / folder).resolve()
    input_root_res = filing.INPUT_ROOT.resolve()
    if input_root_res not in target_dir.parents and target_dir != input_root_res:
        raise HTTPException(400, "תיקיית לקוח לא חוקית")
    target_dir.mkdir(parents=True, exist_ok=True)

    uploaded = []
    for f in files:
        clean_name = _sanitize_upload_name(f.filename)
        ext = Path(clean_name).suffix.lower()
        if ext not in ALLOWED_UPLOAD_EXT:
            raise HTTPException(400, f"סוג קובץ לא מורשה: {clean_name} (מותר PDF/JPG/PNG/WEBP)")
        data = await f.read()
        if len(data) == 0:
            raise HTTPException(400, f"הקובץ {clean_name} ריק")
        if len(data) > MAX_UPLOAD_BYTES:
            raise HTTPException(400, f"הקובץ {clean_name} גדול מדי (מקסימום 15MB)")
        if not _check_magic(ext, data[:16]):
            raise HTTPException(400, f"תוכן הקובץ {clean_name} אינו תואם לסיומת {ext}")

        dst = filing.unique_path(target_dir / clean_name)
        tmp = dst.with_suffix(dst.suffix + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(dst)
        uploaded.append({"filename": dst.name, "client": folder, "bytes": len(data)})
        db.audit(None, user.display_name, "uploaded", {"file": dst.name, "client": folder})

    return {"uploaded": uploaded, "count": len(uploaded)}


# ------------------------------------------------------------------ Stats & Meta
def _compute_stats(client: str | None = None) -> dict:
    with db.session_scope() as s:
        q = s.query(Document)
        if client:
            q = q.filter(Document.client == client)
        docs = [db.doc_to_dict(d) for d in q.all()]
    c = cfg()
    by_status = {st: 0 for st in ("queued", "processing", "ready", "needs_review", "failed", "approved", "rejected", "exported")}
    total = vat = 0.0
    by_cat, by_client, secs = {}, {}, []
    at_risk = 0.0
    for d in docs:
        by_status[d["status"]] = by_status.get(d["status"], 0) + 1
        f = d["fields"] or {}
        if d["status"] in ("ready", "needs_review", "approved", "exported"):
            t = f.get("total") or 0
            total += t
            if f.get("doc_type") in c["vat_deductible_types"]:
                vat += f.get("vat_amount") or 0
            cat = c["categories"].get(f.get("expense_category") or "other", c["categories"]["other"])["name"]
            by_cat[cat] = round(by_cat.get(cat, 0) + t, 2)
            by_client[d["client"]] = round(by_client.get(d["client"], 0) + t, 2)
        if d["status"] == "needs_review":
            for i in d["issues"]:
                if i["code"] in ("missing_allocation", "not_tax_invoice", "vat_mismatch", "invalid_tax_id", "duplicate",
                                 "duplicate_file"):
                    at_risk += (f.get("vat_amount") or 0) if i["code"] not in ("duplicate", "duplicate_file") else (f.get("total") or 0)
                    break
        if d.get("processing_seconds"):
            secs.append(d["processing_seconds"])
    processed = len([d for d in docs if d["status"] not in ("queued", "processing")])
    return {
        "total_docs": len(docs), **by_status, "total_amount": round(total, 2), "input_vat": round(vat, 2),
        "hours_saved": round(processed * c["roi"]["minutes_saved_per_invoice"] / 60, 2),
        "minutes_per_invoice": c["roi"]["minutes_saved_per_invoice"],
        "avg_seconds": round(sum(secs) / len(secs), 1) if secs else None,
        "money_at_risk": round(at_risk, 2), "by_category": by_cat, "by_client": by_client,
    }


@app.get("/api/stats")
def stats(client: str | None = None, _auth=Depends(security.require_user)):
    return _compute_stats(client)


@app.get("/api/meta")
def meta(_auth=Depends(security.require_user)):
    c = cfg()
    with db.session_scope() as s:
        doc_clients = {r[0] for r in s.query(Document.client).distinct().all() if r[0]}
        cust_rows = s.query(Customer).order_by(Customer.name).all()
        custs = [customer_matcher.customer_to_dict(cu) for cu in cust_rows]
    folder_clients = set()
    if filing.INPUT_ROOT.exists():
        folder_clients = {p.name for p in filing.INPUT_ROOT.iterdir()
                          if p.is_dir() and p.name not in filing.AUTO_FOLDERS}
    all_clients = sorted(doc_clients | folder_clients | {cu["name"] for cu in custs})
    integ = c.get("integration") or {}
    provider = integ.get("provider", "file")
    conn_name = ""
    if provider != "file":
        try:
            conn_name = get_connector(integ).display_name
        except Exception:  # noqa
            conn_name = provider
    return {
        "office_name": c["office_name"],
        "categories": {k: {**v} for k, v in c["categories"].items()},
        "document_types": c["document_types"],
        "vat_deductible_types": c["vat_deductible_types"],
        "clients": all_clients,
        "customers": custs,
        "vendors": [{"name": v["name"], "tax_id": v["tax_id"], "category": v["category"]} for v in vendors.all_vendors()],
        "export_formats": {k: v["display_name"] for k, v in export_profiles().items()},
        "default_export_format": c.get("default_export_format", "hashavshevet"),
        "vat_rates": c["vat"]["rates"],
        "model": c["ollama"]["model"],
        "integration": {
            "provider": provider,
            "display_name": conn_name,
            "auto_sync_customers": integ.get("auto_sync_customers", True),
        },
    }


# ---------------------------------------------------------------- batches & integration import
@app.post("/api/batches")
def create_batch(req: BatchReq, auth=Depends(security.require_user), _csrf=Depends(security.verify_csrf)):
    user, _ = auth
    profiles = export_profiles()
    formats = [f for f in req.formats if f in profiles]
    if not formats:
        raise HTTPException(400, "לא נבחר פורמט ייצוא")
    with db.session_scope() as s:
        q = s.query(Document).filter(Document.status == "approved", Document.batch_id.is_(None))
        if req.client:
            q = q.filter(Document.client == req.client)
        docs = [db.doc_to_dict(d) for d in q.order_by(Document.id).all()]
    if not docs:
        raise HTTPException(400, "אין מסמכים מאושרים שטרם יוצאו")
    docs.sort(key=lambda d: ((d.get("fields") or {}).get("invoice_date") or "", d["id"]))

    month = datetime.now().strftime("%Y-%m")
    with db.session_scope() as s:
        n = s.query(Batch).filter(Batch.id.like(f"BATCH-{month}-%")).count() + 1
    batch_id = f"BATCH-{month}-{n:03d}"
    out = exporter.EXPORT_ROOT / batch_id
    out.mkdir(parents=True, exist_ok=True)
    files = []
    for fmt in formats:
        files += exporter.write_profile(fmt, docs, out, batch_id)
    report = exporter.write_report(docs, out / f"{batch_id}_report.xlsx")
    files.append(report.name)
    total = round(sum((d["fields"].get("total") or 0) for d in docs), 2)

    with db.session_scope() as s:
        s.add(Batch(
            id=batch_id, created_at=db.now(), created_by=user.display_name,
            formats=",".join(formats), client=req.client, doc_count=len(docs),
            total=total, status="exported", files=files,
        ))
        for d in docs:
            row = s.get(Document, d["id"])
            row.status = "exported"
            row.batch_id = batch_id
    for d in docs:
        db.audit(d["id"], user.display_name, "exported", {"batch": batch_id})
    return {"batch_id": batch_id, "doc_count": len(docs), "total": total, "files": files}


@app.get("/api/batches")
def list_batches(_auth=Depends(security.require_user)):
    with db.session_scope() as s:
        rows = s.query(Batch).order_by(Batch.created_at.desc()).all()
        return [{
            "id": r.id, "created_at": r.created_at, "created_by": r.created_by,
            "formats": r.formats, "client": r.client, "doc_count": r.doc_count,
            "total": r.total, "status": r.status, "files": r.files or [],
        } for r in rows]


@app.get("/api/batches/{batch_id}/files/{name}")
def batch_file(batch_id: str, name: str, _auth=Depends(security.require_user)):
    if not re.match(r"^[A-Za-z0-9._\-]+$", batch_id) or not re.match(r"^[A-Za-z0-9._\-]+$", name):
        raise HTTPException(400, "שם קובץ לא תקין")
    p = (exporter.EXPORT_ROOT / batch_id / name).resolve()
    if exporter.EXPORT_ROOT.resolve() not in p.parents or not p.exists():
        raise HTTPException(404)
    return FileResponse(p, filename=name)


@app.post("/api/batches/{batch_id}/reverse")
def reverse_batch(batch_id: str, auth=Depends(security.require_user), _csrf=Depends(security.verify_csrf)):
    user, _ = auth
    with db.session_scope() as s:
        b = s.get(Batch, batch_id)
        if not b or b.status != "exported":
            raise HTTPException(409, "האצווה לא נמצאה או שכבר בוטלה")
        docs = s.query(Document).filter(Document.batch_id == batch_id).all()
        doc_ids = [d.id for d in docs]
        for d in docs:
            d.status = "approved"
            d.batch_id = None
        b.status = "reversed"
    for did in doc_ids:
        db.audit(did, user.display_name, "batch_reversed", {"batch": batch_id})
    return {"reversed": len(doc_ids)}


@app.get("/api/customers")
def list_customers(_auth=Depends(security.require_user)):
    with db.session_scope() as s:
        return [customer_matcher.customer_to_dict(c) for c in s.query(Customer).order_by(Customer.name).all()]


@app.post("/api/integrations/import")
def integration_import(req: IntegrationImportReq, auth=Depends(security.require_user), _csrf=Depends(security.verify_csrf)):
    user, _ = auth
    integ = cfg().get("integration") or {}
    try:
        conn = get_connector(integ)
    except ValueError as e:
        raise HTTPException(400, str(e))

    with db.session_scope() as s:
        q = s.query(Document).filter(Document.status == "approved", Document.external_doc_id.is_(None))
        if req.doc_ids:
            q = q.filter(Document.id.in_(req.doc_ids))
        elif req.client:
            q = q.filter(Document.client == req.client)
        docs = [db.doc_to_dict(d) for d in q.order_by(Document.id).all()]
    if not docs:
        raise HTTPException(400, "אין מסמכים מאושרים הממתינים לייבוא לתוכנת הנהלת החשבונות")

    results = conn.import_documents(docs, exporter.journal_lines)
    ok_count = 0
    with db.session_scope() as s:
        for res in results:
            d = s.get(Document, res["doc_id"])
            if not d:
                continue
            if res["ok"]:
                ok_count += 1
                d.status = "exported"
                d.external_sync_status = "synced"
                d.external_doc_id = res["external_doc_id"]
                d.external_sync_error = None
            else:
                d.external_sync_status = "error"
                d.external_sync_error = res["error"]
        run_status = "success" if ok_count == len(results) else ("partial" if ok_count > 0 else "error")
        s.add(IntegrationRun(
            provider=conn.provider_id, action="import_docs", actor=user.display_name,
            status=run_status, count=ok_count, details={"results": results}, created_at=db.now(),
        ))
    for res in results:
        if res["ok"]:
            db.audit(res["doc_id"], user.display_name, "exported",
                     {"provider": conn.provider_id, "external_doc_id": res["external_doc_id"]})
    return {"provider": conn.provider_id, "display_name": conn.display_name,
            "imported": ok_count, "total": len(results), "results": results}


@app.get("/api/integrations/runs")
def integration_runs(_auth=Depends(security.require_user)):
    with db.session_scope() as s:
        rows = s.query(IntegrationRun).order_by(IntegrationRun.id.desc()).limit(30).all()
        return [{
            "id": r.id, "provider": r.provider, "action": r.action, "actor": r.actor,
            "status": r.status, "count": r.count, "details": r.details, "created_at": r.created_at,
        } for r in rows]


# ------------------------------------------------------------------ summary & warmup
def _send_summary_impl():
    s = _compute_stats()
    with db.session_scope() as sess:
        docs = [db.doc_to_dict(d) for d in sess.query(Document).order_by(Document.id).all()]
    exceptions = [d for d in docs if d["status"] in ("needs_review", "failed")]
    report = exporter.EXPORT_ROOT / f"daily_report_{datetime.now():%Y-%m-%d}.xlsx"
    report.parent.mkdir(parents=True, exist_ok=True)
    exporter.write_report(docs, report)
    subject, html = emailer.summary_email(s, exceptions)
    try:
        emailer.send(subject, html, [report])
    except Exception as e:  # noqa
        raise HTTPException(502, f"שליחת המייל נכשלה: {e}")
    return {"sent": True, "subject": subject}


@app.post("/api/summary/send")
def send_summary(_auth=Depends(security.require_user), _csrf=Depends(security.verify_csrf)):
    return _send_summary_impl()


def _warmup_impl():
    o = cfg()["ollama"]
    payload = {"model": o["model"], "prompt": "", "keep_alive": o.get("keep_alive", "30m")}
    try:
        with httpx.Client(verify="/certs/ca.crt", timeout=180.0) as c:
            r = c.post(f"{o['url']}/api/generate", json=payload)
            r.raise_for_status()
            body = r.json()
        return {"ok": True, "model": o["model"], "done": body.get("done", True)}
    except Exception as e:  # noqa
        raise HTTPException(502, f"חימום המודל נכשל: {e}")


@app.post("/api/warmup")
def warmup(_auth=Depends(security.require_user), _csrf=Depends(security.verify_csrf)):
    return _warmup_impl()


# ====================================================================== Admin configuration & diagnostics
@app.get("/api/settings")
def get_settings_ep(_auth=Depends(security.require_admin)):
    return settings_store.redact_settings(settings_store.get_settings())


@app.put("/api/settings")
def put_settings_ep(patch: dict, auth=Depends(security.require_admin), _csrf=Depends(security.verify_csrf)):
    user, _ = auth
    updated = settings_store.update_settings(patch, actor=user.display_name)
    return settings_store.redact_settings(updated)


@app.post("/api/settings/test-email")
def test_email(auth=Depends(security.require_admin), _csrf=Depends(security.verify_csrf)):
    user, _ = auth
    try:
        emailer.send(
            "✅ בדיקת דואר — מערכת קליטת חשבוניות AI",
            emailer._wrap("בדיקת דואר תקינה", f"<p>הודעת בדיקה נשלחה ע\"י <b>{user.display_name}</b> דרך חיבור מאובטח (STARTTLS).</p>"),
        )
        return {"ok": True, "message": "מייל בדיקה נשלח בהצלחה"}
    except Exception as e:  # noqa
        raise HTTPException(502, f"שליחת מייל הבדיקה נכשלה: {e}")


# ====================================================================== Channel Ingestion (Email IMAP/Graph & WhatsApp)
@app.post("/api/channels/email/test")
def channel_email_test(patch: dict | None = None, _auth=Depends(security.require_admin), _csrf=Depends(security.verify_csrf)):
    try:
        return channels.test_email_channel(patch)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:  # noqa
        raise HTTPException(502, f"בדיקת חיבור תיבת הדואר נכשלה: {e}")


@app.post("/api/channels/email/poll")
def channel_email_poll(auth=Depends(security.require_admin), _csrf=Depends(security.verify_csrf)):
    user, _ = auth
    try:
        return channels.poll_email_channel(_save_channel_file, actor=f"user:{user.username}", force=True)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:  # noqa
        raise HTTPException(502, f"משיכת הודעות מתיבת הדואר נכשלה: {e}")


@app.post("/api/service/channels/email/poll", dependencies=[Depends(security.require_service_token)])
def service_channel_email_poll():
    try:
        return channels.poll_email_channel(_save_channel_file, actor="n8n:email_poll", force=False)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:  # noqa
        raise HTTPException(502, f"סריקת תיבת הדואר נכשלה: {e}")


@app.post("/api/channels/whatsapp/test")
def channel_whatsapp_test(patch: dict | None = None, _auth=Depends(security.require_admin), _csrf=Depends(security.verify_csrf)):
    try:
        return channels.test_whatsapp_channel(patch, dashboard_url=cfg().get("dashboard_url", "https://localhost"))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:  # noqa
        raise HTTPException(502, f"בדיקת חיבור WhatsApp נכשלה: {e}")


@app.get("/api/webhooks/whatsapp")
def whatsapp_webhook_verify(request: Request):
    """Meta WhatsApp Cloud API verification challenge handshake."""
    wa_cfg = (cfg().get("channels") or {}).get("whatsapp") or {}
    if not wa_cfg.get("enabled"):
        raise HTTPException(403, "ערוץ WhatsApp אינו פעיל")
    secret = (wa_cfg.get("webhook_secret") or "").strip()
    mode = request.query_params.get("hub.mode", "")
    token = request.query_params.get("hub.verify_token", "")
    challenge = request.query_params.get("hub.challenge", "")
    if not secret or mode != "subscribe" or not hmac.compare_digest(token, secret):
        raise HTTPException(403, "טוקן אימות שגוי")
    return PlainTextResponse(challenge)


@app.post("/api/webhooks/whatsapp")
async def whatsapp_webhook_receive(request: Request):
    """Receive incoming WhatsApp invoices (Meta Cloud, Twilio, Evolution, or custom webhook)."""
    wa_cfg = (cfg().get("channels") or {}).get("whatsapp") or {}
    if not wa_cfg.get("enabled"):
        raise HTTPException(403, "ערוץ WhatsApp אינו פעיל")

    raw_body = await request.body()
    if len(raw_body) > 22 * 1024 * 1024:
        raise HTTPException(413, "גוף הבקשה גדול מדי")
    if not channels.verify_whatsapp_request(wa_cfg, request.headers, raw_body):
        raise HTTPException(403, "חתימת Webhook או סוד אימות שגויים")

    ctype = (request.headers.get("content-type") or "").lower()
    if "application/x-www-form-urlencoded" in ctype:
        parsed = parse_qs(raw_body.decode("utf-8", errors="ignore"), keep_blank_values=True)
        payload = {k: (v[0] if len(v) == 1 else v) for k, v in parsed.items()}
    else:
        try:
            payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
        except ValueError as exc:
            raise HTTPException(400, f"JSON לא תקין: {exc}") from exc

    try:
        items = channels.extract_whatsapp_items(wa_cfg, payload)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:  # noqa
        raise HTTPException(502, f"הורדת מדיה מ-WhatsApp נכשלה: {exc}") from exc

    allowed_nums = wa_cfg.get("allowed_numbers") or []
    default_client = (wa_cfg.get("default_client") or "").strip() or None
    saved = []
    skipped = []
    errors = []

    for it in items:
        sender = it.get("sender") or ""
        if not channels.sender_allowed(sender, allowed_nums, is_phone=True):
            skipped.append({"sender": sender, "reason": "sender_not_allowed"})
            continue
        try:
            res = _save_channel_file(
                filename=it["filename"],
                data=it["data"],
                source="whatsapp",
                sender=sender[:250],
                subject=(it.get("subject") or "WhatsApp")[:250],
                client=it.get("client") or default_client,
                actor="webhook:whatsapp",
            )
            saved.append(res)
        except HTTPException as exc:
            errors.append(f"{it.get('filename')}: {exc.detail}")
        except Exception as exc:  # noqa
            errors.append(f"{it.get('filename')}: {exc}")

    return {
        "ok": True,
        "ingested_count": len(saved),
        "files": saved,
        "skipped": skipped,
        "errors": errors,
        "instance": INSTANCE_ID,
    }


@app.get("/api/ollama/models")
def ollama_models(_auth=Depends(security.require_admin)):
    return diagnostics.get_ollama_info()


@app.post("/api/ollama/test")
def ollama_test(req: OllamaTestReq, _auth=Depends(security.require_admin), _csrf=Depends(security.verify_csrf)):
    o = cfg()["ollama"]
    t0 = time.time()
    try:
        with httpx.Client(verify="/certs/ca.crt", timeout=120.0) as c:
            r = c.post(f"{o['url']}/api/generate", json={
                "model": req.model,
                "prompt": "החזר שתי מילים בעברית: המודל תקין",
                "stream": False,
                "keep_alive": o.get("keep_alive", "30m"),
            })
            r.raise_for_status()
            data = r.json()
        return {
            "ok": True,
            "model": req.model,
            "seconds": round(time.time() - t0, 1),
            "reply": (data.get("response") or "").strip()[:200],
        }
    except Exception as e:  # noqa
        raise HTTPException(502, f"בדיקת המודל נכשלה: {e}")


@app.post("/api/integrations/test")
def integration_test(patch: dict | None = None, _auth=Depends(security.require_admin), _csrf=Depends(security.verify_csrf)):
    cur = dict(cfg().get("integration") or {})
    if patch:
        for k, v in patch.items():
            if v == "***":
                continue
            cur[k] = v
    try:
        conn = get_connector(cur)
        return conn.test_connection()
    except Exception as e:  # noqa
        raise HTTPException(400, f"בדיקת החיבור נכשלה: {e}")


@app.post("/api/integrations/sync-customers")
def integration_sync_customers(auth=Depends(security.require_admin), _csrf=Depends(security.verify_csrf)):
    user, _ = auth
    integ = cfg().get("integration") or {}
    try:
        conn = get_connector(integ)
        items = conn.fetch_customers()
    except Exception as e:  # noqa
        raise HTTPException(400, f"סנכרון הלקוחות נכשל: {e}")

    with db.session_scope() as s:
        for it in items:
            ext_id = it["external_id"]
            c = s.query(Customer).filter(Customer.external_id == ext_id).first()
            if c is None:
                c = Customer(external_id=ext_id, provider=conn.provider_id, name=it["name"])
                s.add(c)
            c.provider = conn.provider_id
            c.name = it["name"]
            c.tax_id = it.get("tax_id")
            c.email = it.get("email")
            c.phone = it.get("phone")
            c.account_key = it.get("account_key")
            c.aliases = it.get("aliases") or []
            c.synced_at = db.utcnow()
        s.add(IntegrationRun(
            provider=conn.provider_id, action="sync_customers", actor=user.display_name,
            status="success", count=len(items), details={"customers": [i["name"] for i in items]},
            created_at=db.now(),
        ))
    db.audit(None, user.display_name, "customers_synced", {"provider": conn.provider_id, "count": len(items)})
    return {"ok": True, "provider": conn.provider_id, "count": len(items)}


@app.get("/api/diagnostics/status")
def diagnostics_status(_auth=Depends(security.require_admin)):
    return diagnostics.get_system_status()


@app.get("/api/admin/backups")
def admin_backups(_auth=Depends(security.require_admin)):
    return {"backups": diagnostics.list_backups()}


# ====================================================================== Archive Storage, Integrity & Retention
@app.get("/api/storage/stats")
def storage_stats(_auth=Depends(security.require_admin)):
    return storage.get_storage_stats()


@app.post("/api/storage/test")
def storage_test(patch: dict | None = None, _auth=Depends(security.require_admin), _csrf=Depends(security.verify_csrf)):
    try:
        return storage.test_storage(patch)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:  # noqa
        raise HTTPException(502, f"בדיקת אחסון הארכיון נכשלה: {e}") from e


@app.post("/api/storage/verify")
def storage_verify(auth=Depends(security.require_admin), _csrf=Depends(security.verify_csrf)):
    user, _ = auth
    return storage.verify_archive_integrity(actor=user.username)


@app.post("/api/storage/retention/run")
def storage_retention_run(
    dry_run: bool = False,
    auth=Depends(security.require_admin),
    _csrf=Depends(security.verify_csrf),
):
    user, _ = auth
    return storage.run_retention_cleanup(actor=user.username, dry_run=dry_run)


@app.post("/api/service/storage/retention/run", dependencies=[Depends(security.require_service_token)])
def service_storage_retention_run():
    return storage.run_retention_cleanup(actor="n8n:retention", dry_run=False)


@app.get("/api/diagnostics/bundle")
def diagnostics_bundle(hours: int = 24, auth=Depends(security.require_admin)):
    user, _ = auth
    data = diagnostics.build_diagnostics_zip(hours=hours)
    db.audit(None, user.display_name, "diagnostics_downloaded", {"hours": hours, "bytes": len(data)})
    fname = f"ai_accounting_diagnostics_{datetime.now():%Y%m%d_%H%M%S}.zip"
    return Response(
        content=data,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@app.post("/api/admin/reset")
def admin_reset(reset_all: bool = False, auth=Depends(security.require_admin), _csrf=Depends(security.verify_csrf)):
    import shutil
    user, _ = auth
    db.reset_demo_data(reset_all=reset_all)
    filing.wipe_processed()
    shutil.rmtree(exporter.EXPORT_ROOT, ignore_errors=True)
    settings_store.invalidate()
    if reset_all:
        security.ensure_default_admin()
        settings_store.get_settings()
        llm_rules_store.ensure_default_rules()
    else:
        db.audit(None, user.display_name, "demo_reset", None)
    return {"reset": True, "reset_all": reset_all}


# ====================================================================== LLM Rules
@app.get("/api/llm-rules")
def list_llm_rules(
    category: str | None = None,
    applies_to: str | None = None,
    enabled: bool | None = None,
    auth=Depends(security.require_admin),
):
    return {
        "rules": llm_rules_store.list_rules(category=category, applies_to=applies_to, enabled=enabled),
        "categories": list(llm_rules_store.VALID_CATEGORIES),
        "scopes": list(llm_rules_store.VALID_SCOPES),
    }


@app.post("/api/llm-rules", status_code=201)
def create_llm_rule(
    req: LlmRuleCreateReq,
    auth=Depends(security.require_admin),
    _csrf=Depends(security.verify_csrf),
):
    user, _ = auth
    try:
        rule = llm_rules_store.create_rule(req.model_dump(), actor=user.display_name)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"rule": rule}


@app.patch("/api/llm-rules/{rule_id}")
def update_llm_rule(
    rule_id: int,
    req: LlmRuleUpdateReq,
    auth=Depends(security.require_admin),
    _csrf=Depends(security.verify_csrf),
):
    user, _ = auth
    try:
        rule = llm_rules_store.update_rule(rule_id, req.model_dump(exclude_unset=True), actor=user.display_name)
    except KeyError as exc:
        raise HTTPException(404, "החוק לא נמצא") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"rule": rule}


@app.delete("/api/llm-rules/{rule_id}")
def delete_llm_rule(
    rule_id: int,
    auth=Depends(security.require_admin),
    _csrf=Depends(security.verify_csrf),
):
    user, _ = auth
    try:
        deleted = llm_rules_store.delete_rule(rule_id, actor=user.display_name)
    except KeyError as exc:
        raise HTTPException(404, "החוק לא נמצא") from exc
    return {"deleted": deleted}


@app.post("/api/llm-rules/restore-defaults")
def restore_llm_rule_defaults(
    req: LlmRuleRestoreReq | None = None,
    auth=Depends(security.require_admin),
    _csrf=Depends(security.verify_csrf),
):
    user, _ = auth
    replace = bool(req.replace) if req else False
    res = llm_rules_store.restore_defaults(replace=replace, actor=user.display_name)
    return res


@app.get("/api/llm-rules/export")
def export_llm_rules(auth=Depends(security.require_admin)):
    payload = llm_rules_store.export_payload()
    fname = f"llm_rules_{datetime.now():%Y%m%d_%H%M%S}.json"
    return Response(
        content=json.dumps(payload, ensure_ascii=False, indent=2),
        media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@app.post("/api/llm-rules/import")
def import_llm_rules(
    req: LlmRuleImportReq,
    auth=Depends(security.require_admin),
    _csrf=Depends(security.verify_csrf),
):
    user, _ = auth
    try:
        res = llm_rules_store.import_rules(
            [item.model_dump() for item in req.rules],
            mode=req.mode,
            actor=user.display_name,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return res


@app.get("/api/llm-rules/preview")
def preview_llm_prompt(mode: Literal["text", "vision"] = "text", auth=Depends(security.require_admin)):
    active = llm_rules_store.get_active_rules(mode)
    return {
        "mode": mode,
        "system_prompt": extraction.system_prompt(mode),
        "vision_user_prompt": extraction.VISION_USER_PROMPT if mode == "vision" else None,
        "active_rule_count": len(active),
        "active_rule_ids": [r["id"] for r in active],
    }


@app.get("/api/health")
def health():
    try:
        with db.engine().connect() as conn:
            conn.execute(text("SELECT 1"))
        return {"ok": True, "instance": INSTANCE_ID, "db_ok": True}
    except Exception:
        return JSONResponse({"ok": False, "instance": INSTANCE_ID, "db_ok": False}, status_code=503)


app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")
