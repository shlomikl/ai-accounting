"""Match the invoice bill-to recipient ('לכבוד') to synced accounting customers."""
import re
from difflib import SequenceMatcher

from . import db, filing
from .config import cfg
from .models import Customer


def _norm_name(s: str | None) -> str:
    if not s:
        return ""
    s = s.replace('בע"מ', "").replace("בעמ", "").replace("עוסק מורשה", "").replace("ע.מ.", "")
    s = re.sub(r"[\"'`׳״\-–—_.,/\\()]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _digits(s: str | None) -> str:
    if not s:
        return ""
    d = re.sub(r"\D", "", s)
    return d.zfill(9) if len(d) == 8 else d


def match_customer(fields: dict) -> dict | None:
    """Only runs when integration provider is configured (not 'file') and customers exist."""
    integ = cfg().get("integration") or {}
    if integ.get("provider", "file") == "file":
        return None
    with db.session_scope() as s:
        customers = s.query(Customer).all()
        if not customers:
            return None

        ctid = _digits(fields.get("customer_tax_id"))
        cname = _norm_name(fields.get("customer_name"))

        # 1. Exact tax ID match
        if ctid:
            for c in customers:
                if _digits(c.tax_id) == ctid:
                    return {"customer_id": c.id, "name": c.name, "tax_id": c.tax_id,
                            "confidence": 1.0, "method": "tax_id"}

        # 2. Fuzzy name match (including aliases)
        if cname:
            best, best_score = None, 0.0
            for c in customers:
                candidates = [c.name] + list(c.aliases or [])
                for cand in candidates:
                    nc = _norm_name(cand)
                    if not nc:
                        continue
                    if nc == cname:
                        score = 0.98
                    elif nc in cname or cname in nc:
                        score = 0.88
                    else:
                        score = SequenceMatcher(None, cname, nc).ratio()
                    if score > best_score:
                        best_score = score
                        best = c
            if best and best_score >= 0.72:
                return {"customer_id": best.id, "name": best.name, "tax_id": best.tax_id,
                        "confidence": round(best_score, 2), "method": "name"}
    return None


def match_customer_by_sender(sender: str | None) -> dict | None:
    """Match incoming email address or WhatsApp phone to a synced customer when integration is active."""
    raw = (sender or "").strip()
    if not raw:
        return None
    integ = cfg().get("integration") or {}
    if integ.get("provider", "file") == "file":
        return None
    lower = raw.lower()
    email_candidate = lower
    # Extract email inside "Display Name <addr@domain>" if present
    m_addr = re.search(r"[\w.+-]+@[\w.-]+\.\w+", lower)
    if m_addr:
        email_candidate = m_addr.group(0)
    phone_digits = re.sub(r"\D", "", raw.split("@", 1)[0])
    phone_tail = phone_digits[-9:] if len(phone_digits) >= 9 else phone_digits

    with db.session_scope() as s:
        customers = s.query(Customer).all()
        if not customers:
            return None
        if "@" in email_candidate:
            for c in customers:
                if c.email and c.email.strip().lower() == email_candidate:
                    return {"customer_id": c.id, "name": c.name, "method": "sender_email"}
        if len(phone_tail) >= 8:
            for c in customers:
                c_digits = re.sub(r"\D", "", c.phone or "")
                c_tail = c_digits[-9:] if len(c_digits) >= 9 else c_digits
                if c_tail and c_tail == phone_tail:
                    return {"customer_id": c.id, "name": c.name, "method": "sender_phone"}
    return None


def apply_customer_match(doc_client: str, fields: dict) -> tuple[str, dict | None, list]:
    """Return (resolved_client, match_info, extra_issues)."""
    m = match_customer(fields)
    if not m:
        return doc_client, None, []

    extra_issues = []
    if doc_client == filing.UNASSIGNED:
        resolved = m["name"]
    else:
        resolved = doc_client
        # Compare folder client to matched customer
        if _norm_name(doc_client) != _norm_name(m["name"]) and SequenceMatcher(
            None, _norm_name(doc_client), _norm_name(m["name"])
        ).ratio() < 0.75:
            extra_issues.append({
                "code": "customer_mismatch",
                "field": "client",
                "message": f"הלקוח שזוהה בחשבונית (לכבוד: {m['name']}) שונה מתיקיית הקליטה ({doc_client})",
                "severity": "warning",
            })
    return resolved, m, extra_issues


def customer_to_dict(c: Customer) -> dict:
    return {
        "id": c.id,
        "external_id": c.external_id,
        "provider": c.provider,
        "name": c.name,
        "tax_id": c.tax_id,
        "email": c.email,
        "phone": c.phone,
        "account_key": c.account_key,
        "aliases": c.aliases or [],
        "synced_at": c.synced_at.isoformat() if c.synced_at else None,
    }
