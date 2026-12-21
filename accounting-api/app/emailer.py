"""Hebrew RTL HTML emails (alerts + daily summary) over STARTTLS."""
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr
from pathlib import Path

from .config import cfg, doc_type_name


def _wrap(title: str, body: str) -> str:
    return f"""<!doctype html><html dir="rtl" lang="he"><head><meta charset="utf-8"></head>
<body style="margin:0;background:#f3f5f9;font-family:Segoe UI,Arial,sans-serif;direction:rtl;text-align:right;color:#1d2433">
<div style="max-width:680px;margin:24px auto;background:#fff;border-radius:12px;overflow:hidden;box-shadow:0 2px 8px rgba(0,0,0,.08)">
<div style="background:#1F4E79;color:#fff;padding:18px 24px;font-size:20px;font-weight:600">{title}</div>
<div style="padding:20px 24px;font-size:15px;line-height:1.6">{body}</div>
<div style="padding:12px 24px;background:#f7f8fb;color:#7a8394;font-size:12px">
נשלח אוטומטית ע"י מערכת קליטת החשבוניות המקומית · {cfg()['office_name']} · שום מסמך לא יצא מהמשרד</div>
</div></body></html>"""


def _money(v):
    return f"{v:,.2f} ₪" if isinstance(v, (int, float)) else "—"


def send(subject: str, html: str, attachments=None):
    e = cfg()["email"]
    if not e.get("enabled"):
        return False
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = formataddr((e["from_name"], e["from_address"]))
    msg["To"] = ", ".join(e["to_addresses"])
    msg.set_content("הודעה זו מיועדת לתצוגת HTML.")
    msg.add_alternative(html, subtype="html")
    for p in attachments or []:
        p = Path(p)
        msg.add_attachment(p.read_bytes(), maintype="application",
                           subtype="vnd.openxmlformats-officedocument.spreadsheetml.sheet", filename=p.name)
    with smtplib.SMTP(e["smtp_host"], int(e["smtp_port"]), timeout=20) as s:
        if e.get("use_tls"):
            ca = Path("/certs/ca.crt")
            ctx = ssl.create_default_context(cafile=str(ca)) if ca.exists() else ssl.create_default_context()
            s.starttls(context=ctx)
        if e.get("smtp_user"):
            s.login(e["smtp_user"], e["smtp_password"])
        s.send_message(msg)
    return True


def alert_email(doc: dict):
    f = doc.get("fields") or {}
    url = f"{cfg()['dashboard_url']}/#doc/{doc['id']}"
    if doc["status"] == "failed":
        subject = f"⚠️ מסמך לא קריא — {doc['original_filename']} ({doc['client']})"
        body = f"""<p>המסמך <b>{doc['original_filename']}</b> של הלקוח <b>{doc['client']}</b> לא נקרא.</p>
<p style="background:#fde2e1;padding:10px 14px;border-radius:8px">{doc.get('error') or ''}</p>
<p>יש לבקש מהלקוח קובץ תקין. הקובץ הועבר לתיקיית <code>_failed</code>.</p>"""
    else:
        vendor = f.get("vendor_name") or "ספק לא מזוהה"
        subject = f"🔎 נדרשת בדיקה: {vendor} ע\"ס {_money(f.get('total'))} ({doc['client']})"
        items = "".join(f"<li style='margin-bottom:6px'>{i['message']}</li>"
                        for i in doc.get("issues", []) if i["severity"] == "error")
        body = f"""<p>התקבלה חשבונית שנעצרה לבדיקה לפני הדיווח:</p>
<table style="border-collapse:collapse;width:100%;font-size:14px">
<tr><td style="padding:4px 0;color:#7a8394;width:140px">לקוח</td><td><b>{doc['client']}</b></td></tr>
<tr><td style="padding:4px 0;color:#7a8394">ספק</td><td>{vendor}</td></tr>
<tr><td style="padding:4px 0;color:#7a8394">סוג מסמך</td><td>{doc_type_name(f.get('doc_type'))}</td></tr>
<tr><td style="padding:4px 0;color:#7a8394">מס' חשבונית</td><td>{f.get('invoice_number') or '—'}</td></tr>
<tr><td style="padding:4px 0;color:#7a8394">תאריך</td><td>{f.get('invoice_date') or '—'}</td></tr>
<tr><td style="padding:4px 0;color:#7a8394">סה"כ</td><td><b>{_money(f.get('total'))}</b></td></tr>
</table>
<div style="background:#fff4e5;border-right:4px solid #f0a020;padding:10px 14px;margin:16px 0;border-radius:6px">
<b>מה נמצא:</b><ul style="margin:6px 0 0 0;padding-right:20px">{items}</ul></div>
<p style="text-align:center;margin-top:20px"><a href="{url}" style="background:#1F4E79;color:#fff;padding:10px 22px;
border-radius:8px;text-decoration:none;font-weight:600">פתח לבדיקה ותיקון</a></p>"""
    return subject, _wrap(subject, body)


def summary_email(stats: dict, exceptions: list):
    rows = "".join(
        f"<tr><td style='padding:6px;border-bottom:1px solid #eee'>{d['client']}</td>"
        f"<td style='padding:6px;border-bottom:1px solid #eee'>{(d.get('fields') or {}).get('vendor_name') or d['original_filename']}</td>"
        f"<td style='padding:6px;border-bottom:1px solid #eee'>{_money((d.get('fields') or {}).get('total'))}</td>"
        f"<td style='padding:6px;border-bottom:1px solid #eee;color:#b42318'>"
        f"{'; '.join(i['message'] for i in d.get('issues', []) if i['severity']=='error')[:140] or (d.get('error') or '')}</td></tr>"
        for d in exceptions)
    card = ("<td style='background:#f3f6fb;border-radius:10px;padding:12px;text-align:center;width:25%'>"
            "<div style='font-size:22px;font-weight:700;color:#1F4E79'>{v}</div><div style='font-size:12px;color:#7a8394'>{l}</div></td>")
    cards = "".join(card.format(v=v, l=l) for v, l in [
        (stats["total_docs"], "מסמכים נקלטו"), (_money(stats["total_amount"]), "סך הוצאות"),
        (_money(stats["input_vat"]), "מע\"מ תשומות לקיזוז"), (f"{stats['hours_saved']:.1f}", "שעות עבודה נחסכו")])
    body = f"""<p>סיכום קליטת החשבוניות להיום:</p>
<table style="width:100%;border-spacing:8px"><tr>{cards}</tr></table>
<p>✅ מאושרים / יוצאו: <b>{stats['approved'] + stats['exported']}</b> &nbsp;·&nbsp; 🟢 תקינים ממתינים לאישור: <b>{stats['ready']}</b>
&nbsp;·&nbsp; 🔴 לבדיקה: <b>{stats['needs_review']}</b> &nbsp;·&nbsp; ⚠️ לא קריאים: <b>{stats['failed']}</b></p>
{'<h3 style="color:#b42318;margin-bottom:6px">חריגים שממתינים לטיפול</h3><table style="width:100%;border-collapse:collapse;font-size:13px">'
 '<tr style="background:#f7f8fb"><th style="padding:6px;text-align:right">לקוח</th><th style="padding:6px;text-align:right">ספק</th>'
 '<th style="padding:6px;text-align:right">סכום</th><th style="padding:6px;text-align:right">סיבה</th></tr>' + rows + '</table>' if exceptions else '<p>🎉 אין חריגים פתוחים.</p>'}
<p style="text-align:center;margin-top:20px"><a href="{cfg()['dashboard_url']}" style="background:#1F4E79;color:#fff;padding:10px 22px;
border-radius:8px;text-decoration:none;font-weight:600">לדשבורד</a></p>
<p style="color:#7a8394;font-size:12px">מצורף דוח אקסל מלא של כל המסמכים.</p>"""
    subject = f"📊 סיכום יומי: {stats['total_docs']} מסמכים, {stats['needs_review'] + stats['failed']} חריגים"
    return subject, _wrap(subject, body)
