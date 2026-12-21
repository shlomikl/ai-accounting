"""Runtime settings backed by PostgreSQL with Fernet encryption for secrets."""
import copy
import os
import threading
import time
from pathlib import Path

import yaml
from cryptography.fernet import Fernet, InvalidToken

from . import db
from .models import Setting

CONFIG_DIR = Path("/app/config")
MAIN_KEY = "main"
_lock = threading.RLock()
_cache: dict | None = None
_cache_version = None
_last_check: float = 0.0
_CACHE_CHECK_TTL = 0.0

SECRET_PATHS = [
    ("email", "smtp_password"),
    ("integration", "rivhit_api_token"),
    ("integration", "wizcloud_private_key"),
    ("channels", "email_ingest", "imap_password"),
    ("channels", "email_ingest", "graph_client_secret"),
    ("channels", "whatsapp", "access_token"),
    ("channels", "whatsapp", "webhook_secret"),
    ("storage", "s3_secret_access_key"),
]


def _parent_and_field(d: dict, path: tuple[str, ...]) -> tuple[dict | None, str]:
    cur: object = d
    for key in path[:-1]:
        if not isinstance(cur, dict):
            return None, path[-1]
        cur = cur.get(key)
    return (cur if isinstance(cur, dict) else None), path[-1]


def _fernet() -> Fernet | None:
    key = os.environ.get("APP_ENCRYPTION_KEY", "").strip()
    if not key:
        return None
    return Fernet(key.encode() if isinstance(key, str) else key)


def encrypt_secret(val: str | None) -> str:
    if not val:
        return ""
    if str(val).startswith("enc:"):
        return str(val)
    f = _fernet()
    if not f:
        return str(val)
    return "enc:" + f.encrypt(str(val).encode("utf-8")).decode("ascii")


def decrypt_secret(val: str | None) -> str:
    if not val:
        return ""
    s = str(val)
    if not s.startswith("enc:"):
        return s
    f = _fernet()
    if not f:
        return ""
    try:
        return f.decrypt(s[4:].encode("ascii")).decode("utf-8")
    except InvalidToken:
        return ""


def load_yaml_defaults() -> dict:
    with open(CONFIG_DIR / "config.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)


def deep_merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def _encrypt_in_place(d: dict):
    for path in SECRET_PATHS:
        parent, field = _parent_and_field(d, path)
        if parent is not None and parent.get(field):
            parent[field] = encrypt_secret(parent[field])


def _decrypt_in_place(d: dict):
    for path in SECRET_PATHS:
        parent, field = _parent_and_field(d, path)
        if parent is not None and parent.get(field):
            parent[field] = decrypt_secret(parent[field])


def redact_settings(d: dict) -> dict:
    out = copy.deepcopy(d)
    for path in SECRET_PATHS:
        parent, field = _parent_and_field(out, path)
        if parent is not None:
            val = parent.get(field)
            parent[field] = "***" if val else ""
            parent[f"has_{field}"] = bool(val)
    return out


def get_settings() -> dict:
    """Return decrypted live settings with cross-replica PostgreSQL coherence."""
    global _cache, _cache_version, _last_check
    with _lock:
        now_m = time.monotonic()
        if _cache is not None and (now_m - _last_check) < _CACHE_CHECK_TTL:
            return copy.deepcopy(_cache)
        defaults = load_yaml_defaults()
        with db.session_scope() as s:
            if _cache is not None:
                ver = s.query(Setting.updated_at).filter(Setting.key == MAIN_KEY).scalar()
                if ver is not None and ver == _cache_version:
                    _last_check = time.monotonic()
                    return copy.deepcopy(_cache)
            row = s.get(Setting, MAIN_KEY)
            if row is None:
                stored = copy.deepcopy(defaults)
                _encrypt_in_place(stored)
                now_dt = db.utcnow()
                row = Setting(key=MAIN_KEY, value=stored, updated_at=now_dt, updated_by="system")
                s.add(row)
                merged = copy.deepcopy(defaults)
                ver_dt = now_dt
            else:
                merged = deep_merge(defaults, row.value or {})
                _decrypt_in_place(merged)
                ver_dt = row.updated_at
        _cache = merged
        _cache_version = ver_dt
        _last_check = time.monotonic()
        return copy.deepcopy(_cache)


def update_settings(patch: dict, actor: str = "admin") -> dict:
    """Merge partial settings patch into DB, preserving masked secrets if unchanged."""
    global _cache, _cache_version, _last_check
    with _lock:
        current = get_settings()
        cleaned = copy.deepcopy(patch or {})
        # Never let UI overwrite secrets with mask placeholder "***"
        for path in SECRET_PATHS:
            cleaned_parent, field = _parent_and_field(cleaned, path)
            if cleaned_parent is not None and field in cleaned_parent:
                if cleaned_parent[field] == "***":
                    curr_parent, _ = _parent_and_field(current, path)
                    cleaned_parent[field] = (curr_parent or {}).get(field, "")
                cleaned_parent.pop(f"has_{field}", None)
        merged = deep_merge(current, cleaned)
        # Allow replacing categories cleanly if passed explicitly
        if isinstance(patch, dict) and "categories" in patch and isinstance(patch["categories"], dict):
            merged["categories"] = copy.deepcopy(patch["categories"])
        to_store = copy.deepcopy(merged)
        _encrypt_in_place(to_store)
        now_dt = db.utcnow()
        with db.session_scope() as s:
            row = s.get(Setting, MAIN_KEY)
            if row is None:
                s.add(Setting(key=MAIN_KEY, value=to_store, updated_at=now_dt, updated_by=actor))
            else:
                row.value = to_store
                row.updated_at = now_dt
                row.updated_by = actor
        _cache = merged
        _cache_version = now_dt
        _last_check = time.monotonic()
        db.audit(None, actor, "settings_updated", {"sections": list(cleaned.keys())})
        return copy.deepcopy(_cache)


def invalidate():
    global _cache, _cache_version, _last_check
    with _lock:
        _cache = None
        _cache_version = None
        _last_check = 0.0
