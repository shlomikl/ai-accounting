"""Vendor memory: vendor card numbers and learned expense categories (PostgreSQL)."""
import re

from . import db
from .config import cfg
from .models import Vendor


def vendor_key(fields: dict):
    if fields.get("vendor_tax_id"):
        return "id:" + fields["vendor_tax_id"]
    if fields.get("vendor_name"):
        return "name:" + re.sub(r"\s+", " ", fields["vendor_name"]).strip()
    return None


def _to_dict(v: Vendor | None) -> dict | None:
    if v is None:
        return None
    return {
        "key": v.key, "name": v.name, "tax_id": v.tax_id,
        "account": v.account, "category": v.category,
        "learned": v.learned, "updated_at": v.updated_at,
    }


def get(fields) -> dict | None:
    k = vendor_key(fields)
    if not k:
        return None
    with db.session_scope() as s:
        return _to_dict(s.get(Vendor, k))


def ensure(fields) -> dict | None:
    k = vendor_key(fields)
    if not k:
        return None
    with db.session_scope() as s:
        v = s.get(Vendor, k)
        if v:
            return _to_dict(v)
        n = s.query(Vendor).count()
        account = str(int(cfg()["accounts"]["vendor_base"]) + n + 1)
        v = Vendor(
            key=k,
            name=fields.get("vendor_name"),
            tax_id=fields.get("vendor_tax_id"),
            account=account,
            category=fields.get("expense_category"),
            learned=0,
            updated_at=db.now(),
        )
        s.add(v)
        s.flush()
        return _to_dict(v)


def apply_learning(fields) -> list:
    row = get(fields)
    if row and row["learned"] and row["category"] and row["category"] != fields.get("expense_category"):
        fields["expense_category"] = row["category"]
        return ["expense_category"]
    return []


def learn(fields, actor="user") -> bool:
    row = ensure(fields)
    if not row:
        return False
    changed = row["category"] != fields.get("expense_category")
    with db.session_scope() as s:
        v = s.get(Vendor, row["key"])
        v.name = fields.get("vendor_name") or v.name
        v.category = fields.get("expense_category")
        v.learned = 1
        v.updated_at = db.now()
    return changed


def all_vendors() -> list[dict]:
    with db.session_scope() as s:
        return [_to_dict(v) for v in s.query(Vendor).order_by(Vendor.name).all()]
