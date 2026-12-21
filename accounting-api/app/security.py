"""Security: Argon2id passwords, DB sessions, CSRF, RBAC, rate limiting, headers & redaction."""
import hashlib
import hmac
import logging
import os
import re
import secrets
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import Depends, HTTPException, Request

from . import db
from .models import AuditLog, Session, User

COOKIE_NAME = "acct_session"
IDLE_MINUTES = 60
ABSOLUTE_HOURS = 8
MAX_FAILED_LOGINS = 5
LOCKOUT_MINUTES = 5
IP_WINDOW_SECONDS = 300
IP_MAX_ATTEMPTS = 20

_ph = PasswordHasher()
_ip_attempts: dict[str, deque[float]] = defaultdict(deque)

log = logging.getLogger("accounting.security")


def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _ph.verify(password_hash, password)
    except VerifyMismatchError:
        return False


def _token_hash(raw_token: str) -> str:
    secret = os.environ.get("SESSION_SECRET", "fallback-dev-secret").encode()
    return hmac.new(secret, raw_token.encode(), hashlib.sha256).hexdigest()


def ensure_default_admin():
    """Seed default admin/admin user with must_change_password=True if no users exist."""
    with db.session_scope() as s:
        if s.query(User).count() == 0:
            s.add(User(
                username="admin",
                display_name="מנהל מערכת",
                password_hash=hash_password("admin"),
                role="admin",
                is_active=True,
                must_change_password=True,
            ))


def client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    return fwd or (request.client.host if request.client else "unknown")


def check_ip_rate_limit(ip: str):
    now_ts = time.time()
    q = _ip_attempts[ip]
    while q and now_ts - q[0] > IP_WINDOW_SECONDS:
        q.popleft()
    if len(q) >= IP_MAX_ATTEMPTS:
        raise HTTPException(429, "יותר מדי ניסיונות התחברות מכתובת זו — נסה שוב בעוד מספר דקות")
    cutoff_ts = (datetime.now() - timedelta(seconds=IP_WINDOW_SECONDS)).isoformat(timespec="seconds")
    with db.session_scope() as s:
        recent_db = (
            s.query(AuditLog)
            .filter(
                AuditLog.action == "login_failed",
                AuditLog.ts >= cutoff_ts,
                AuditLog.details["ip"].astext == ip,
            )
            .count()
        )
    if recent_db >= IP_MAX_ATTEMPTS:
        raise HTTPException(429, "יותר מדי ניסיונות התחברות מכתובת זו — נסה שוב בעוד מספר דקות")


def record_ip_attempt(ip: str):
    _ip_attempts[ip].append(time.time())


def authenticate_user(username: str, password: str, request: Request) -> tuple[User, str, Session]:
    ip = client_ip(request)
    check_ip_rate_limit(ip)
    uname = (username or "").strip().lower()
    now_dt = db.utcnow()
    err_status, err_detail = None, None
    with db.session_scope() as s:
        user = s.query(User).filter(User.username == uname).first()
        if not user or not user.is_active:
            record_ip_attempt(ip)
            db.audit(None, uname or "unknown", "login_failed", {"reason": "unknown_or_inactive", "ip": ip})
            err_status, err_detail = 401, "שם משתמש או סיסמה שגויים"
        elif user.locked_until and user.locked_until > now_dt:
            mins = max(1, int((user.locked_until - now_dt).total_seconds() // 60) + 1)
            err_status, err_detail = 423, f"החשבון ננעל זמנית עקב ניסיונות שגויים — נסה בעוד {mins} דקות"
        elif not verify_password(user.password_hash, password):
            record_ip_attempt(ip)
            user.failed_attempts += 1
            if user.failed_attempts >= MAX_FAILED_LOGINS:
                user.locked_until = now_dt + timedelta(minutes=LOCKOUT_MINUTES)
                db.audit(None, user.username, "account_locked", {"ip": ip, "attempts": user.failed_attempts})
            else:
                db.audit(None, user.username, "login_failed", {"ip": ip, "attempts": user.failed_attempts})
            err_status, err_detail = 401, "שם משתמש או סיסמה שגויים"
        else:
            user.failed_attempts = 0
            user.locked_until = None
            user.last_login_at = now_dt

            raw_token = secrets.token_urlsafe(32)
            csrf_token = secrets.token_urlsafe(24)
            sess = Session(
                id=_token_hash(raw_token),
                user_id=user.id,
                csrf_token=csrf_token,
                ip_address=ip,
                user_agent=(request.headers.get("user-agent") or "")[:250],
                last_seen_at=now_dt,
                expires_at=now_dt + timedelta(hours=ABSOLUTE_HOURS),
            )
            s.add(sess)
            db.audit(None, user.username, "login_success", {"ip": ip})
            return user, raw_token, sess
    raise HTTPException(err_status, err_detail)


def load_session(request: Request) -> tuple[User, Session]:
    raw_token = request.cookies.get(COOKIE_NAME)
    if not raw_token:
        raise HTTPException(401, "נדרשת התחברות למערכת")
    tid = _token_hash(raw_token)
    now_dt = db.utcnow()
    err_detail = None
    with db.session_scope() as s:
        sess = s.get(Session, tid)
        if not sess:
            err_detail = "החיבור פג תוקף — יש להתחבר מחדש"
        elif sess.expires_at < now_dt or (now_dt - sess.last_seen_at) > timedelta(minutes=IDLE_MINUTES):
            s.delete(sess)
            err_detail = "החיבור פג תוקף מחוסר פעילות — יש להתחבר מחדש"
        else:
            user = s.get(User, sess.user_id)
            if not user or not user.is_active:
                s.delete(sess)
                err_detail = "המשתמש אינו פעיל"
            else:
                sess.last_seen_at = now_dt
                return user, sess
    raise HTTPException(401, err_detail)


def require_user_allow_pwchange(request: Request) -> tuple[User, Session]:
    return load_session(request)


def require_user(request: Request) -> tuple[User, Session]:
    user, sess = load_session(request)
    if user.must_change_password:
        raise HTTPException(403, {"detail": "נדרשת החלפת סיסמה ראשונית", "code": "password_change_required"})
    return user, sess


def require_admin(auth: tuple[User, Session] = Depends(require_user)) -> tuple[User, Session]:
    user, sess = auth
    if user.role != "admin":
        raise HTTPException(403, "פעולה זו מותרת למנהל מערכת בלבד")
    return user, sess


def verify_csrf(request: Request, auth: tuple[User, Session] = Depends(require_user_allow_pwchange)):
    _user, sess = auth
    hdr = request.headers.get("x-csrf-token", "")
    if not hdr or not hmac.compare_digest(hdr, sess.csrf_token):
        raise HTTPException(403, "אימות אבטחה (CSRF) נכשל — רענן את הדף")
    return auth


def require_service_token(request: Request):
    expected = os.environ.get("N8N_SERVICE_TOKEN", "")
    auth = request.headers.get("authorization", "")
    if not expected or not auth.lower().startswith("bearer "):
        raise HTTPException(401, "Service token required")
    provided = auth[7:].strip()
    if not hmac.compare_digest(provided, expected):
        raise HTTPException(401, "Invalid service token")


def delete_session(request: Request):
    raw_token = request.cookies.get(COOKIE_NAME)
    if not raw_token:
        return
    tid = _token_hash(raw_token)
    with db.session_scope() as s:
        sess = s.get(Session, tid)
        if sess:
            s.delete(sess)


def rotate_session(old_sess_id: str, user: User, request: Request) -> tuple[str, Session]:
    now_dt = db.utcnow()
    raw_token = secrets.token_urlsafe(32)
    csrf_token = secrets.token_urlsafe(24)
    with db.session_scope() as s:
        old = s.get(Session, old_sess_id)
        if old:
            s.delete(old)
        sess = Session(
            id=_token_hash(raw_token),
            user_id=user.id,
            csrf_token=csrf_token,
            ip_address=client_ip(request),
            user_agent=(request.headers.get("user-agent") or "")[:250],
            last_seen_at=now_dt,
            expires_at=now_dt + timedelta(hours=ABSOLUTE_HOURS),
        )
        s.add(sess)
        return raw_token, sess


# ---- Secret redaction for logs & diagnostics bundles
_SECRET_PATTERNS = [
    (re.compile(r'(?i)(password|passwd|secret|token|api_key|api_token|private_key|authorization|cookie)\s*([:=])\s*([^\s,"\';]+)'),
     r'\1\2***'),
    (re.compile(r'(?i)(bearer\s+)[A-Za-z0-9._\-]+'), r'\1***'),
    (re.compile(r'enc:[A-Za-z0-9_\-=]+'), 'enc:***'),
]


def redact_text(text: str) -> str:
    out = text or ""
    for pat, repl in _SECRET_PATTERNS:
        out = pat.sub(repl, out)
    # Also redact exact env secrets if present
    for env_k in ("POSTGRES_SUPER_PASSWORD", "ACCOUNTING_DB_PASSWORD", "N8N_DB_PASSWORD",
                  "N8N_SERVICE_TOKEN", "APP_ENCRYPTION_KEY", "SESSION_SECRET", "N8N_ENCRYPTION_KEY"):
        v = os.environ.get(env_k, "")
        if v and len(v) > 6:
            out = out.replace(v, "***")
    return out
