"""Deterministic validation rules (Israeli VAT / invoice regulations)."""
from datetime import date

from . import db
from .config import allocation_threshold, cfg, vat_rate
from .models import Document


def valid_israeli_id(num: str) -> bool:
    """Check digit validation for 9-digit Israeli ID / company number (ח.פ. / ע.מ.)."""
    if not num or not num.isdigit() or len(num) > 9:
        return False
    num = num.zfill(9)
    total = 0
    for i, ch in enumerate(num):
        x = int(ch) * (1 if i % 2 == 0 else 2)
        total += x - 9 if x > 9 else x
    return total % 10 == 0


def complete_amounts(f: dict):
    """Fill missing amount fields from the others. Returns list of auto-filled keys."""
    auto = []
    net, vat, total = f.get("amount_before_vat"), f.get("vat_amount"), f.get("total")
    rate = vat_rate(f.get("invoice_date"))
    deductible = f.get("doc_type") in cfg()["vat_deductible_types"]
    if total is not None and net is None and vat is not None:
        f["amount_before_vat"] = round(total - vat, 2); auto.append("amount_before_vat")
    elif total is not None and vat is None and net is not None:
        f["vat_amount"] = round(total - net, 2); auto.append("vat_amount")
    elif total is None and net is not None and vat is not None:
        f["total"] = round(net + vat, 2); auto.append("total")
    elif total is not None and net is None and vat is None:
        if deductible:
            f["amount_before_vat"] = round(total / (1 + rate), 2)
            f["vat_amount"] = round(total - f["amount_before_vat"], 2)
            auto += ["amount_before_vat", "vat_amount"]
        else:
            f["amount_before_vat"] = total
            f["vat_amount"] = 0.0
            auto += ["amount_before_vat", "vat_amount"]
    return auto


def issue(code, field, message, severity="error"):
    return {"code": code, "field": field, "message": message, "severity": severity}


def validate(f: dict, doc_id=None, file_hash=None):
    issues = []
    c = cfg()
    tol = c["vat"]["tolerance_ils"]
    d = f.get("invoice_date")
    net, vat, total = f.get("amount_before_vat"), f.get("vat_amount"), f.get("total")
    dtype = f.get("doc_type")
    deductible = dtype in c["vat_deductible_types"]

    # ---- required fields
    if not f.get("vendor_name"):
        issues.append(issue("missing_vendor", "vendor_name", "חסר שם ספק"))
    if not d:
        issues.append(issue("missing_date", "invoice_date", "חסר תאריך מסמך"))
    if total is None:
        issues.append(issue("missing_total", "total", "חסר סכום כולל"))
    if not f.get("invoice_number"):
        issues.append(issue("missing_number", "invoice_number", "חסר מספר חשבונית / אסמכתא"))
    if not dtype:
        issues.append(issue("missing_type", "doc_type", "סוג המסמך לא זוהה"))

    # ---- date sanity
    if d:
        try:
            dd = date.fromisoformat(d)
            if dd > date.today():
                issues.append(issue("future_date", "invoice_date", "תאריך המסמך עתידי"))
            elif (date.today() - dd).days > 365:
                issues.append(issue("old_date", "invoice_date",
                                    "המסמך ישן מ-12 חודשים — בדוק אם ניתן עוד לקזז מע\"מ", "warning"))
        except ValueError:
            issues.append(issue("bad_date", "invoice_date", "תאריך לא תקין"))

    # ---- document type: VAT deductibility
    if dtype and not deductible:
        label = c["document_types"].get(dtype, dtype)
        issues.append(issue("not_tax_invoice", "doc_type",
                            f"המסמך הוא \"{label}\" ולא חשבונית מס — לא ניתן לקזז מע\"מ תשומות. יש לבקש חשבונית מס מהספק"))

    # ---- vendor tax id
    tid = f.get("vendor_tax_id")
    if deductible:
        if not tid:
            issues.append(issue("missing_tax_id", "vendor_tax_id", "חסר מספר עוסק מורשה / ח.פ. של הספק"))
        elif not valid_israeli_id(tid):
            issues.append(issue("invalid_tax_id", "vendor_tax_id",
                                f"מספר עוסק/ח.פ. {tid} אינו תקין (ספרת ביקורת שגויה)"))
    elif tid and not valid_israeli_id(tid):
        issues.append(issue("invalid_tax_id", "vendor_tax_id",
                            f"מספר עוסק/ח.פ. {tid} אינו תקין (ספרת ביקורת שגויה)", "warning"))

    # ---- VAT arithmetic
    if deductible and net is not None and vat is not None:
        rate = vat_rate(d)
        expected = round(net * rate, 2)
        if abs(expected - vat) > tol:
            issues.append(issue("vat_mismatch", "vat_amount",
                                f"סכום המע\"מ ({vat:,.2f} ₪) אינו תואם {int(rate*100)}% מהסכום לפני מע\"מ "
                                f"(צפוי {expected:,.2f} ₪)"))
    if net is not None and vat is not None and total is not None:
        if abs(net + vat - total) > tol:
            issues.append(issue("total_mismatch", "total",
                                f"סכום לפני מע\"מ + מע\"מ ({net + vat:,.2f} ₪) אינו שווה לסה\"כ ({total:,.2f} ₪)"))

    # ---- allocation number (Israel invoice model)
    if deductible and net is not None:
        thr = allocation_threshold(d)
        if net > thr and not f.get("allocation_number"):
            lost = vat or 0
            issues.append(issue("missing_allocation", "allocation_number",
                                f"חשבונית מעל {thr:,.0f} ₪ לפני מע\"מ ללא מספר הקצאה — "
                                f"מע\"מ תשומות בסך {lost:,.2f} ₪ בסיכון. יש לבקש מהספק מספר הקצאה"))
        elif f.get("allocation_number") and len(f["allocation_number"]) != 9:
            issues.append(issue("bad_allocation", "allocation_number",
                                "מספר הקצאה צריך להכיל 9 ספרות", "warning"))

    # ---- duplicates
    # only documents received BEFORE this one count as the "original"
    cutoff = doc_id or 10**12
    with db.session_scope() as s:
        if file_hash:
            dup = (
                s.query(Document)
                .filter(Document.file_hash == file_hash, Document.id < cutoff,
                        ~Document.status.in_(("rejected", "failed")))
                .order_by(Document.id)
                .first()
            )
            if dup:
                issues.append(issue("duplicate_file", "invoice_number",
                                    f"קובץ זהה כבר נקלט (מסמך #{dup.id} — {dup.original_filename})"))
        if f.get("invoice_number") and (tid or f.get("vendor_name")):
            rows = (
                s.query(Document)
                .filter(Document.id < cutoff,
                        ~Document.status.in_(("rejected", "failed", "processing")))
                .all()
            )
            for r in rows:
                o = r.fields or {}
                same_vendor = (tid and o.get("vendor_tax_id") == tid) or \
                              (not tid and o.get("vendor_name") == f.get("vendor_name"))
                if same_vendor and str(o.get("invoice_number")) == str(f["invoice_number"]):
                    if not any(i["code"] == "duplicate_file" for i in issues):
                        issues.append(issue("duplicate", "invoice_number",
                                            f"חשבונית כפולה — חשבונית מס' {f['invoice_number']} של ספק זה כבר נקלטה "
                                            f"(מסמך #{r.id})"))
                    break
    return issues


def status_for(issues):
    return "needs_review" if any(i["severity"] == "error" for i in issues) else "ready"
