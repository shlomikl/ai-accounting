"""Export approved documents to accounting-software import files (Hashavshevet / Rivhit)."""
from datetime import datetime
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from . import vendors
from .config import category_account, category_name, cfg, doc_type_name, export_profiles

EXPORT_ROOT = Path("/app/data/exports")

HEADER_FILL = PatternFill("solid", fgColor="1F4E79")
HEADER_FONT = Font(bold=True, color="FFFFFF")
THIN = Side(style="thin", color="BFBFBF")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)


def journal_lines(doc: dict):
    """Balanced journal entry for one document: list of (account, account_name, debit, credit)."""
    f = doc["fields"]
    c = cfg()
    net = float(f.get("amount_before_vat") or 0)
    vat = float(f.get("vat_amount") or 0)
    total = float(f.get("total") or (net + vat))
    deductible = f.get("doc_type") in c["vat_deductible_types"]
    v = vendors.ensure(f) or {"account": str(c["accounts"]["vendor_base"]), "name": f.get("vendor_name")}
    exp_acc = category_account(f.get("expense_category"))
    exp_name = category_name(f.get("expense_category")) or "הוצאות"
    lines = []
    if deductible and vat:
        lines.append((exp_acc, exp_name, round(net, 2), 0.0))
        lines.append((c["accounts"]["input_vat"], "מע\"מ תשומות", round(vat, 2), 0.0))
    else:
        lines.append((exp_acc, exp_name, round(total, 2), 0.0))
    lines.append((v["account"], v.get("name") or f.get("vendor_name") or "ספק", 0.0, round(total, 2)))
    if f.get("doc_type") == "credit_note":  # reverse direction
        lines = [(a, n, cr, dr) for a, n, dr, cr in lines]
    return lines


def _details(doc, maxlen):
    f = doc["fields"]
    s = f"{f.get('vendor_name') or ''} {f.get('description') or ''}".strip()
    return s[:maxlen]


def _rows_for_profile(profile: dict, docs: list):
    fmt = profile.get("date_format", "%d/%m/%Y")
    maxlen = profile.get("details_max_len", 50)
    rows = []
    line_no = 0
    for entry_no, doc in enumerate(docs, start=1):
        f = doc["fields"]
        d = datetime.strptime(f["invoice_date"], "%Y-%m-%d").strftime(fmt) if f.get("invoice_date") else ""
        base = {"date": d, "value_date": d, "reference": f.get("invoice_number") or str(doc["id"]),
                "reference2": f.get("allocation_number") or "", "details": _details(doc, maxlen),
                "entry_no": entry_no}
        lines = journal_lines(doc)
        if profile["layout"] == "pair":
            credit = [l for l in lines if l[3] > 0]
            debit = [l for l in lines if l[2] > 0]
            if len(credit) == 1:          # normal invoice: every debit vs the vendor
                for acc, _n, dr, _cr in debit:
                    line_no += 1
                    rows.append({**base, "batch_line": line_no, "debit_account": acc,
                                 "credit_account": credit[0][0], "amount": dr})
            else:                          # credit note: vendor vs every credit
                for acc, _n, _dr, cr in credit:
                    line_no += 1
                    rows.append({**base, "batch_line": line_no, "debit_account": debit[0][0],
                                 "credit_account": acc, "amount": cr})
        else:
            for acc, name, dr, cr in lines:
                line_no += 1
                rows.append({**base, "batch_line": line_no, "account": acc, "account_name": name,
                             "debit": dr or None, "credit": cr or None})
    return rows


def _style_sheet(ws, columns):
    ws.sheet_view.rightToLeft = True
    for i, col in enumerate(columns, start=1):
        cell = ws.cell(row=1, column=i)
        cell.fill, cell.font, cell.border = HEADER_FILL, HEADER_FONT, BORDER
        cell.alignment = Alignment(horizontal="center", vertical="center")
        width = max(len(str(col["header"])) + 4, 12)
        if col["key"] in ("details", "account_name", "vendor_name", "issues"):
            width = 38
        ws.column_dimensions[get_column_letter(i)].width = width
    ws.freeze_panes = "A2"


def write_profile(profile_key: str, docs: list, out_dir: Path, base_name: str):
    profile = export_profiles()[profile_key]
    cols = profile["columns"]
    rows = _rows_for_profile(profile, docs)
    files = []
    if "xlsx" in profile.get("outputs", ["xlsx"]):
        wb = Workbook()
        ws = wb.active
        ws.title = profile.get("sheet_name", "Sheet1")
        ws.append([c["header"] for c in cols])
        for r in rows:
            ws.append([r.get(c["key"]) for c in cols])
        for row in ws.iter_rows(min_row=2):
            for cell, col in zip(row, cols):
                cell.border = BORDER
                if col.get("text"):
                    cell.number_format = "@"
                    if cell.value is not None:
                        cell.value = str(cell.value)
                elif isinstance(cell.value, float):
                    cell.number_format = "#,##0.00"
        _style_sheet(ws, cols)
        p = out_dir / f"{base_name}_{profile_key}.xlsx"
        wb.save(p)
        files.append(p.name)
    if "txt" in profile.get("outputs", []):
        p = out_dir / f"{base_name}_{profile_key}.txt"
        lines = ["\t".join(c["header"] for c in cols)]
        for r in rows:
            vals = []
            for c in cols:
                v = r.get(c["key"])
                vals.append("" if v is None else (f"{v:.2f}" if isinstance(v, float) else str(v)))
            lines.append("\t".join(vals))
        p.write_text("\r\n".join(lines) + "\r\n", encoding="cp1255", errors="replace")
        files.append(p.name)
    return files


REPORT_COLS = [
    ("id", "#"), ("client", "לקוח"), ("status_he", "סטטוס"), ("invoice_date", "תאריך"),
    ("doc_type_he", "סוג מסמך"), ("vendor_name", "ספק"), ("vendor_tax_id", "ח.פ./ע.מ."),
    ("invoice_number", "מס' חשבונית"), ("allocation_number", "מס' הקצאה"),
    ("amount_before_vat", "לפני מע\"מ"), ("vat_amount", "מע\"מ"), ("total", "סה\"כ"),
    ("category_he", "סוג הוצאה"), ("account", "כרטיס"), ("issues", "הערות / חריגים"),
    ("new_filename", "שם קובץ"),
]

STATUS_HE = {"processing": "בעיבוד", "ready": "תקין — ממתין לאישור", "needs_review": "לבדיקה",
             "failed": "לא קריא", "approved": "מאושר", "rejected": "נדחה", "exported": "יוצא להנה\"ח"}


def write_report(docs: list, path: Path, title="דוח חשבוניות"):
    wb = Workbook()
    ws = wb.active
    ws.title = "חשבוניות"
    ws.append([h for _, h in REPORT_COLS])
    red = PatternFill("solid", fgColor="FDE2E1")
    green = PatternFill("solid", fgColor="E2F5E9")
    for d in docs:
        f = d.get("fields") or {}
        row = {
            "id": d["id"], "client": d["client"], "status_he": STATUS_HE.get(d["status"], d["status"]),
            "doc_type_he": doc_type_name(f.get("doc_type")), "category_he": category_name(f.get("expense_category")),
            "account": category_account(f.get("expense_category")) if f else "",
            "issues": " | ".join(i["message"] for i in d.get("issues") or []) or (d.get("error") or ""),
            "new_filename": Path(d.get("stored_path") or "").name, **f,
        }
        ws.append([row.get(k) for k, _ in REPORT_COLS])
        fill = red if d["status"] in ("needs_review", "failed") else green if d["status"] in ("approved", "exported", "ready") else None
        for cell in ws[ws.max_row]:
            cell.border = BORDER
            if fill:
                cell.fill = fill
            if isinstance(cell.value, float):
                cell.number_format = "#,##0.00"
    _style_sheet(ws, [{"key": k, "header": h} for k, h in REPORT_COLS])
    wb.save(path)
    return path
