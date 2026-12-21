"""PostgreSQL database connection and helper layer (SQLAlchemy 2)."""
import os
from contextlib import contextmanager
from datetime import datetime, timezone

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from .models import AuditLog, Batch, Customer, Document, IntegrationRun, LlmRule, Session, Setting, User, Vendor


def database_url() -> str:
    if os.environ.get("DATABASE_URL"):
        url = os.environ["DATABASE_URL"].strip()
        if url.startswith("postgres://"):
            url = "postgresql+psycopg://" + url[len("postgres://"):]
        elif url.startswith("postgresql://"):
            url = "postgresql+psycopg://" + url[len("postgresql://"):]
        return url
    pw = os.environ.get("ACCOUNTING_DB_PASSWORD", "")
    host = os.environ.get("POSTGRES_HOST", "postgres")
    port = os.environ.get("POSTGRES_PORT", "5432")
    db = os.environ.get("POSTGRES_DB", "accounting")
    user = os.environ.get("POSTGRES_USER", "accounting_app")
    sslmode = os.environ.get("POSTGRES_SSLMODE", "verify-full")
    rootcert = os.environ.get("POSTGRES_SSLROOTCERT", "/certs/ca.crt")
    return f"postgresql+psycopg://{user}:{pw}@{host}:{port}/{db}?sslmode={sslmode}&sslrootcert={rootcert}"


_engine = None
_SessionLocal = None


def engine():
    global _engine
    if _engine is None:
        pool_size = int(os.environ.get("DB_POOL_SIZE", "10"))
        max_overflow = int(os.environ.get("DB_MAX_OVERFLOW", "10"))
        _engine = create_engine(
            database_url(),
            pool_pre_ping=True,
            pool_size=pool_size,
            max_overflow=max_overflow,
        )
    return _engine


@contextmanager
def advisory_lock(lock_id: int):
    """Acquire a cluster-wide PostgreSQL advisory lock for startup coordination across replicas."""
    with engine().connect() as conn:
        conn.execute(text("SELECT pg_advisory_lock(:id)"), {"id": lock_id})
        conn.commit()
        try:
            yield
        finally:
            try:
                conn.execute(text("SELECT pg_advisory_unlock(:id)"), {"id": lock_id})
                conn.commit()
            except Exception:
                pass


def SessionLocal():
    global _SessionLocal
    if _SessionLocal is None:
        _SessionLocal = sessionmaker(bind=engine(), expire_on_commit=False, autoflush=False)
    return _SessionLocal()


@contextmanager
def session_scope():
    s = SessionLocal()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def doc_to_dict(doc: Document | None) -> dict | None:
    if doc is None:
        return None
    return {
        "id": doc.id,
        "client": doc.client,
        "customer_id": doc.customer_id,
        "customer_match_confidence": doc.customer_match_confidence,
        "customer_match_method": doc.customer_match_method,
        "original_filename": doc.original_filename,
        "original_path": doc.original_path,
        "stored_path": doc.stored_path,
        "file_hash": doc.file_hash,
        "status": doc.status,
        "mode": doc.mode,
        "raw_text": doc.raw_text,
        "ai_fields": doc.ai_fields or {},
        "fields": doc.fields or {},
        "edited_fields": doc.edited_fields or [],
        "auto_fields": doc.auto_fields or [],
        "issues": doc.issues or [],
        "error": doc.error,
        "reject_reason": doc.reject_reason,
        "batch_id": doc.batch_id,
        "external_sync_status": doc.external_sync_status,
        "external_doc_id": doc.external_doc_id,
        "external_sync_error": doc.external_sync_error,
        "processing_seconds": doc.processing_seconds,
        "created_at": doc.created_at,
        "processed_at": doc.processed_at,
        "approved_at": doc.approved_at,
        "approved_by": doc.approved_by,
    }


def get_doc(doc_id: int) -> dict | None:
    with session_scope() as s:
        return doc_to_dict(s.get(Document, doc_id))


def update_doc(doc_id: int, **cols):
    if not cols:
        return
    with session_scope() as s:
        doc = s.get(Document, doc_id)
        if not doc:
            return
        for k, v in cols.items():
            setattr(doc, k, v)


def audit(doc_id: int | None, actor: str, action: str, details=None):
    with session_scope() as s:
        s.add(AuditLog(document_id=doc_id, ts=now(), actor=actor, action=action, details=details))


def pg_version() -> str:
    with session_scope() as s:
        return s.execute(text("SELECT version()")).scalar_one()


def reset_demo_data(reset_all: bool = False):
    """Clear transactional demo rows; when reset_all=True also reset settings/users/customers."""
    with session_scope() as s:
        s.query(AuditLog).delete()
        s.query(Document).delete()
        s.query(Vendor).delete()
        s.query(Batch).delete()
        s.query(IntegrationRun).delete()
        s.execute(text("ALTER SEQUENCE documents_id_seq RESTART WITH 1"))
        s.execute(text("ALTER SEQUENCE audit_log_id_seq RESTART WITH 1"))
        s.execute(text("ALTER SEQUENCE integration_runs_id_seq RESTART WITH 1"))
        if reset_all:
            s.query(Session).delete()
            s.query(Customer).delete()
            s.query(Setting).delete()
            s.query(User).delete()
            s.query(LlmRule).delete()
            s.execute(text("ALTER SEQUENCE customers_id_seq RESTART WITH 1"))
            s.execute(text("ALTER SEQUENCE users_id_seq RESTART WITH 1"))
            s.execute(text("ALTER SEQUENCE llm_rules_id_seq RESTART WITH 1"))
