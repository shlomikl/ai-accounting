"""PostgreSQL-backed store for dynamic LLM extraction rules."""
from sqlalchemy import text

from . import db
from .models import LlmRule

VALID_CATEGORIES = ("doc_type", "vendor", "customer", "amounts", "dates", "general")
VALID_SCOPES = ("both", "text", "vision")
MAX_RULE_COUNT = 200

DEFAULT_LLM_RULES: list[dict] = [
    {
        "name": "סוגי מסמך ישראליים",
        "category": "doc_type",
        "applies_to": "both",
        "priority": 10,
        "enabled": True,
        "instruction": (
            'For doc_type: "חשבונית מס" -> tax_invoice; '
            '"חשבונית מס קבלה" or "חשבונית מס/קבלה" -> tax_invoice_receipt; '
            '"קבלה" only -> receipt; "אישור תשלום" / payment confirmation -> payment_confirmation.'
        ),
    },
    {
        "name": "הבחנה בין ספק ללקוח (לכבוד)",
        "category": "customer",
        "applies_to": "both",
        "priority": 20,
        "enabled": True,
        "instruction": (
            'The customer (written after "לכבוד") is NOT the vendor — the vendor is the business '
            "that issued the document. Set customer_name and customer_tax_id to null if absent."
        ),
    },
    {
        "name": "פורמט מספרים ומטבע",
        "category": "amounts",
        "applies_to": "both",
        "priority": 30,
        "enabled": True,
        "instruction": (
            "Numbers (amount_before_vat, vat_amount, total) must be plain JSON numbers without "
            'currency symbols or thousands separators (e.g. 1234.5). Use "ILS" for currency unless stated otherwise.'
        ),
    },
    {
        "name": "מזהי עוסק ומספר הקצאה",
        "category": "vendor",
        "applies_to": "both",
        "priority": 40,
        "enabled": True,
        "instruction": (
            "Extract vendor_tax_id (ח.פ. / ע.מ. / עוסק מורשה), customer_tax_id, and allocation_number "
            "(מספר הקצאה) as digits only. Never invent missing digits."
        ),
    },
    {
        "name": "ערכים חסרים ותאריך",
        "category": "dates",
        "applies_to": "both",
        "priority": 50,
        "enabled": True,
        "instruction": (
            "Use null when a value does not appear in the document — never invent values. "
            "Format invoice_date strictly as YYYY-MM-DD and keep description in Hebrew (max 6 words)."
        ),
    },
    {
        "name": "קריאת סכומים מתמונה (Vision)",
        "category": "amounts",
        "applies_to": "vision",
        "priority": 60,
        "enabled": True,
        "instruction": (
            'Inspect the totals section of the image carefully: extract amount_before_vat (לפני מע"מ), '
            'vat_amount (מע"מ), and total (סה"כ) separately without guessing.'
        ),
    },
]


def _serialize(row: LlmRule) -> dict:
    return {
        "id": row.id,
        "name": row.name,
        "category": row.category,
        "applies_to": row.applies_to,
        "instruction": row.instruction,
        "priority": row.priority,
        "enabled": row.enabled,
        "is_system": row.is_system,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "updated_by": row.updated_by,
    }


def _normalize_rule_input(data: dict) -> dict:
    name = (data.get("name") or "").strip()
    if not name or len(name) > 120:
        raise ValueError("שם החוק חייב להכיל 1 עד 120 תווים")

    category = (data.get("category") or "general").strip()
    if category not in VALID_CATEGORIES:
        raise ValueError(f"קטגוריה לא חוקית: {category}")

    applies_to = (data.get("applies_to") or "both").strip()
    if applies_to not in VALID_SCOPES:
        raise ValueError(f"מצב החלה לא חוקי: {applies_to}")

    instruction = (data.get("instruction") or "").strip()
    if not instruction or len(instruction) > 2000:
        raise ValueError("תוכן ההנחיה ל-AI חייב להכיל 1 עד 2000 תווים")

    try:
        priority = int(data.get("priority", 100))
    except (TypeError, ValueError) as exc:
        raise ValueError("עדיפות חייבת להיות מספר שלם") from exc
    if priority < 0 or priority > 9999:
        raise ValueError("עדיפות חייבת להיות בין 0 ל-9999")

    enabled = bool(data.get("enabled", True))
    return {
        "name": name,
        "category": category,
        "applies_to": applies_to,
        "instruction": instruction,
        "priority": priority,
        "enabled": enabled,
    }


def ensure_default_rules() -> int:
    """Seed DEFAULT_LLM_RULES when the llm_rules table is empty."""
    ts = db.now()
    with db.session_scope() as s:
        existing = s.query(LlmRule).count()
        if existing > 0:
            return 0
        for item in DEFAULT_LLM_RULES:
            s.add(
                LlmRule(
                    name=item["name"],
                    category=item["category"],
                    applies_to=item["applies_to"],
                    instruction=item["instruction"],
                    priority=item["priority"],
                    enabled=item["enabled"],
                    is_system=True,
                    created_at=ts,
                    updated_at=ts,
                    updated_by="system",
                )
            )
        return len(DEFAULT_LLM_RULES)


def list_rules(
    category: str | None = None,
    applies_to: str | None = None,
    enabled: bool | None = None,
) -> list[dict]:
    with db.session_scope() as s:
        q = s.query(LlmRule)
        if category:
            q = q.filter(LlmRule.category == category)
        if applies_to:
            q = q.filter(LlmRule.applies_to == applies_to)
        if enabled is not None:
            q = q.filter(LlmRule.enabled == enabled)
        rows = q.order_by(LlmRule.priority.asc(), LlmRule.id.asc()).all()
        return [_serialize(r) for r in rows]


def get_active_rules(mode: str = "text") -> list[dict]:
    scope = "vision" if mode == "vision" else "text"
    with db.session_scope() as s:
        rows = (
            s.query(LlmRule)
            .filter(LlmRule.enabled.is_(True), LlmRule.applies_to.in_(["both", scope]))
            .order_by(LlmRule.priority.asc(), LlmRule.id.asc())
            .all()
        )
        return [_serialize(r) for r in rows]


def create_rule(data: dict, actor: str) -> dict:
    norm = _normalize_rule_input(data)
    ts = db.now()
    with db.session_scope() as s:
        if s.query(LlmRule).count() >= MAX_RULE_COUNT:
            raise ValueError(f"ניתן להגדיר עד {MAX_RULE_COUNT} חוקים")
        row = LlmRule(
            **norm,
            is_system=False,
            created_at=ts,
            updated_at=ts,
            updated_by=actor,
        )
        s.add(row)
        s.flush()
        result = _serialize(row)
    db.audit(
        None,
        actor,
        "llm_rule_created",
        {"id": result["id"], "name": result["name"], "category": result["category"], "applies_to": result["applies_to"]},
    )
    return result


def update_rule(rule_id: int, patch: dict, actor: str) -> dict:
    with db.session_scope() as s:
        row = s.get(LlmRule, rule_id)
        if not row:
            raise KeyError(rule_id)
        merged = {
            "name": patch["name"] if patch.get("name") is not None else row.name,
            "category": patch["category"] if patch.get("category") is not None else row.category,
            "applies_to": patch["applies_to"] if patch.get("applies_to") is not None else row.applies_to,
            "instruction": patch["instruction"] if patch.get("instruction") is not None else row.instruction,
            "priority": patch["priority"] if patch.get("priority") is not None else row.priority,
            "enabled": patch["enabled"] if patch.get("enabled") is not None else row.enabled,
        }
        norm = _normalize_rule_input(merged)
        for k, v in norm.items():
            setattr(row, k, v)
        row.updated_at = db.now()
        row.updated_by = actor
        s.flush()
        result = _serialize(row)
    db.audit(
        None,
        actor,
        "llm_rule_updated",
        {
            "id": result["id"],
            "name": result["name"],
            "enabled": result["enabled"],
            "priority": result["priority"],
        },
    )
    return result


def delete_rule(rule_id: int, actor: str) -> dict:
    with db.session_scope() as s:
        row = s.get(LlmRule, rule_id)
        if not row:
            raise KeyError(rule_id)
        deleted = _serialize(row)
        s.delete(row)
    db.audit(None, actor, "llm_rule_deleted", {"id": deleted["id"], "name": deleted["name"]})
    return deleted


def restore_defaults(replace: bool, actor: str) -> dict:
    ts = db.now()
    inserted = 0
    with db.session_scope() as s:
        if replace:
            s.query(LlmRule).delete()
            s.execute(text("ALTER SEQUENCE llm_rules_id_seq RESTART WITH 1"))
            existing_names: set[str] = set()
        else:
            existing_names = {r.name for r in s.query(LlmRule.name).all()}

        for item in DEFAULT_LLM_RULES:
            if item["name"] in existing_names:
                continue
            s.add(
                LlmRule(
                    name=item["name"],
                    category=item["category"],
                    applies_to=item["applies_to"],
                    instruction=item["instruction"],
                    priority=item["priority"],
                    enabled=item["enabled"],
                    is_system=True,
                    created_at=ts,
                    updated_at=ts,
                    updated_by=actor,
                )
            )
            inserted += 1
        s.flush()
        total = s.query(LlmRule).count()

    db.audit(None, actor, "llm_rules_restored", {"replace": replace, "inserted": inserted, "total": total})
    return {"replace": replace, "inserted": inserted, "total": total}


def export_payload() -> dict:
    rules = [
        {
            "name": r["name"],
            "category": r["category"],
            "applies_to": r["applies_to"],
            "instruction": r["instruction"],
            "priority": r["priority"],
            "enabled": r["enabled"],
        }
        for r in list_rules()
    ]
    return {
        "schema_version": 1,
        "exported_at": db.now(),
        "rules": rules,
    }


def import_rules(rules: list[dict], mode: str, actor: str) -> dict:
    if mode not in ("merge", "replace"):
        raise ValueError("מצב ייבוא חייב להיות merge או replace")
    if not rules:
        raise ValueError("רשימת החוקים לייבוא ריקה")
    if len(rules) > MAX_RULE_COUNT:
        raise ValueError(f"ניתן לייבא עד {MAX_RULE_COUNT} חוקים בפעולה אחת")

    normalized = [_normalize_rule_input(item) for item in rules]
    ts = db.now()
    added = 0
    updated = 0

    with db.session_scope() as s:
        if mode == "replace":
            s.query(LlmRule).delete()
            s.execute(text("ALTER SEQUENCE llm_rules_id_seq RESTART WITH 1"))
            by_name: dict[str, LlmRule] = {}
        else:
            by_name = {r.name: r for r in s.query(LlmRule).all()}

        for item in normalized:
            existing = by_name.get(item["name"])
            if existing is not None:
                existing.category = item["category"]
                existing.applies_to = item["applies_to"]
                existing.instruction = item["instruction"]
                existing.priority = item["priority"]
                existing.enabled = item["enabled"]
                existing.updated_at = ts
                existing.updated_by = actor
                updated += 1
            else:
                if s.query(LlmRule).count() >= MAX_RULE_COUNT:
                    raise ValueError(f"חריגה ממכסת {MAX_RULE_COUNT} החוקים")
                row = LlmRule(
                    **item,
                    is_system=False,
                    created_at=ts,
                    updated_at=ts,
                    updated_by=actor,
                )
                s.add(row)
                s.flush()
                by_name[row.name] = row
                added += 1

        s.flush()
        total = s.query(LlmRule).count()

    db.audit(None, actor, "llm_rules_imported", {"mode": mode, "added": added, "updated": updated, "total": total})
    return {"mode": mode, "added": added, "updated": updated, "total": total}
