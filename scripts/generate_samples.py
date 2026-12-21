"""Generate synthetic Hebrew demo invoices + check real PDF text."""
import os
import random
import shutil
import subprocess
import tempfile
from pathlib import Path
from PIL import Image, ImageEnhance, ImageFilter
from pypdf import PdfReader

ROOT = Path(r"C:\git\ai-accounting")
OUT = ROOT / "demo_samples"
REAL_PDF = ROOT / "אישור תשלום מנהרות הכותל.pdf"
EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")


def valid_israeli_id(num: str) -> bool:
    if not num or not num.isdigit() or len(num) > 9:
        return False
    num = num.zfill(9)
    total = 0
    for i, ch in enumerate(num):
        x = int(ch) * (1 if i % 2 == 0 else 2)
        total += x - 9 if x > 9 else x
    return total % 10 == 0


# Verify IDs upfront
VALID_IDS = ["514231802", "515678902", "512004508", "513344556", "516102035", "517890125"]
for vid in VALID_IDS:
    assert valid_israeli_id(vid), f"Expected valid ח.פ.: {vid}"
assert not valid_israeli_id("514998879"), "Expected invalid ח.פ.: 514998879"


def invoice_html(
    *,
    doc_title: str,
    vendor_name: str,
    vendor_tax_id: str,
    vendor_addr: str,
    vendor_phone: str,
    invoice_number: str,
    invoice_date: str,
    client_name: str,
    client_tax_id: str,
    items: list[tuple[str, str, str, str]],  # desc, qty, unit_price, line_total
    net: str,
    vat: str,
    total: str,
    allocation_number: str | None = None,
    accent: str = "#1F4E79",
    vat_label: str = 'מע"מ (18%)',
    footer_note: str = "מסמך ממוחשב — תודה שקניתם אצלנו",
) -> str:
    rows = "".join(
        f"<tr><td>{desc}</td><td class='num'>{qty}</td><td class='num'>{unit} ₪</td><td class='num'><b>{lt} ₪</b></td></tr>"
        for desc, qty, unit, lt in items
    )
    alloc_html = (
        f"<div class='alloc'>מספר הקצאה: <b>{allocation_number}</b></div>"
        if allocation_number
        else ""
    )
    return f"""<!doctype html>
<html lang="he" dir="rtl">
<head>
<meta charset="utf-8">
<style>
  @page {{ size: A4; margin: 16mm; }}
  body {{ font-family: Arial, Tahoma, sans-serif; color: #1d2433; margin: 0; font-size: 14px; line-height: 1.5; }}
  .head {{ display: flex; justify-content: space-between; align-items: flex-start; border-bottom: 3px solid {accent}; padding-bottom: 14px; margin-bottom: 18px; }}
  .vendor h1 {{ margin: 0 0 4px; color: {accent}; font-size: 22px; }}
  .vendor div {{ color: #4b5565; font-size: 13px; }}
  .docbox {{ text-align: left; background: #f3f6fb; padding: 12px 16px; border-radius: 8px; border: 1px solid #d9e2ef; }}
  .docbox .title {{ font-size: 18px; font-weight: 700; color: {accent}; }}
  .docbox div {{ font-size: 13px; margin-top: 2px; }}
  .alloc {{ margin-top: 6px; padding: 4px 8px; background: #e3f6ea; border: 1px solid #8fd1a6; border-radius: 6px; color: #0b6b34; font-size: 13px; }}
  .billto {{ background: #fafbfd; border: 1px solid #e2e6ee; border-radius: 8px; padding: 10px 14px; margin-bottom: 18px; }}
  table {{ width: 100%; border-collapse: collapse; margin-bottom: 18px; }}
  th {{ background: {accent}; color: #fff; padding: 9px 10px; text-align: right; font-size: 13px; }}
  td {{ padding: 9px 10px; border-bottom: 1px solid #e2e6ee; }}
  .num {{ direction: ltr; text-align: left; }}
  .totals {{ width: 300px; margin-right: auto; border: 1px solid #d9e2ef; border-radius: 8px; overflow: hidden; }}
  .totals .row {{ display: flex; justify-content: space-between; padding: 8px 14px; border-bottom: 1px solid #e2e6ee; }}
  .totals .row.grand {{ background: {accent}; color: #fff; font-weight: 700; font-size: 16px; border-bottom: none; }}
  .foot {{ margin-top: 34px; border-top: 1px dashed #cbd2df; padding-top: 10px; color: #6b7486; font-size: 12px; text-align: center; }}
</style>
</head>
<body>
  <div class="head">
    <div class="vendor">
      <h1>{vendor_name}</h1>
      <div>ח.פ. / עוסק מורשה: <b>{vendor_tax_id}</b></div>
      <div>{vendor_addr} · טלפון: {vendor_phone}</div>
    </div>
    <div class="docbox">
      <div class="title">{doc_title}</div>
      <div>מספר מסמך: <b>{invoice_number}</b></div>
      <div>תאריך: <b>{invoice_date}</b></div>
      {alloc_html}
    </div>
  </div>
  <div class="billto">
    <b>לכבוד:</b> {client_name} &nbsp;|&nbsp; <b>ח.פ./ע.מ.:</b> {client_tax_id}
  </div>
  <table>
    <thead><tr><th>תיאור פריט / שירות</th><th style="width:70px">כמות</th><th style="width:110px">מחיר יחידה</th><th style="width:110px">סה"כ</th></tr></thead>
    <tbody>{rows}</tbody>
  </table>
  <div class="totals">
    <div class="row"><span>סה"כ לפני מע"מ</span><span>{net} ₪</span></div>
    <div class="row"><span>{vat_label}</span><span>{vat} ₪</span></div>
    <div class="row grand"><span>סה"כ לתשלום</span><span>{total} ₪</span></div>
  </div>
  <div class="foot">{footer_note}</div>
</body>
</html>"""


def render_pdf(html: str, out_pdf: Path):
    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        hp = Path(td) / "doc.html"
        hp.write_text(html, encoding="utf-8")
        cmd = [
            str(EDGE),
            "--headless",
            "--disable-gpu",
            "--no-pdf-header-footer",
            f"--print-to-pdf={out_pdf}",
            hp.as_uri(),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if res.returncode != 0 or not out_pdf.exists():
            raise RuntimeError(f"Edge PDF failed for {out_pdf}: {res.stderr}")


def render_photo_receipt(out_jpg: Path):
    """Render a realistic smartphone photo of a printed Hebrew tax-invoice/receipt."""
    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    html = """<!doctype html>
<html lang="he" dir="rtl">
<head>
<meta charset="utf-8">
<style>
  body { margin: 0; background: #dfd7cb; display: flex; justify-content: center; align-items: center; min-height: 900px; font-family: Arial, Tahoma, sans-serif; }
  .paper { width: 460px; background: #fcfbf7; padding: 28px 26px; box-shadow: 0 10px 30px rgba(0,0,0,0.22); border: 1px solid #e4dfd5; color: #111; }
  .c { text-align: center; }
  h2 { margin: 0 0 6px; font-size: 28px; font-weight: 800; }
  .sub { font-size: 15px; color: #333; margin-bottom: 8px; }
  .hr { border-top: 2px dashed #666; margin: 12px 0; }
  .line { display: flex; justify-content: space-between; font-size: 17px; margin: 6px 0; padding: 2px 4px; }
  .big { font-size: 21px; font-weight: 700; border-top: 1px solid #999; padding-top: 6px; margin-top: 6px; }
  .foot { text-align: center; font-size: 14px; color: #444; margin-top: 14px; }
</style>
</head>
<body>
  <div class="paper">
    <div class="c">
      <h2>קפה לנדוור תל אביב</h2>
      <div class="sub">אבן גבירול 72, תל אביב · טל: 03-5554321</div>
      <div class="sub"><b>עוסק מורשה / ח.פ.: 514231802</b></div>
      <div style="font-size:18px;font-weight:700;margin-top:6px">חשבונית מס-קבלה</div>
    </div>
    <div class="hr"></div>
    <div class="line"><span>מספר מסמך:</span><b>55109</b></div>
    <div class="line"><span>תאריך:</span><b>05/12/2026</b></div>
    <div class="line"><span>לכבוד:</span><span>סטודיו נוגה עיצוב</span></div>
    <div class="hr"></div>
    <div class="line"><span>ארוחת בוקר עסקית x2</span><span>96.00 ₪</span></div>
    <div class="line"><span>קפה הפוך גדול x2</span><span>24.00 ₪</span></div>
    <div class="hr"></div>
    <div class="line"><span>סה"כ לפני מע"מ:</span><b>120.00 ₪</b></div>
    <div class="line"><span>מע"מ (18%):</span><b>21.60 ₪</b></div>
    <div class="line big"><span>סה"כ לתשלום:</span><span>141.60 ₪</span></div>
    <div class="hr"></div>
    <div class="foot">שולם בכרטיס אשראי · תודה ולהתראות!</div>
  </div>
</body>
</html>"""
    with tempfile.TemporaryDirectory() as td:
        hp = Path(td) / "receipt.html"
        png = Path(td) / "raw.png"
        hp.write_text(html, encoding="utf-8")
        cmd = [
            str(EDGE),
            "--headless",
            "--disable-gpu",
            "--window-size=640,940",
            f"--screenshot={png}",
            hp.as_uri(),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if res.returncode != 0 or not png.exists():
            raise RuntimeError(f"Edge screenshot failed: {res.stderr}")
        img = Image.open(png).convert("RGB")
        # Slight phone tilt and warm lighting to look like a real WhatsApp photo
        img = img.rotate(-1.2, resample=Image.BICUBIC, expand=True, fillcolor=(212, 204, 192))
        img = ImageEnhance.Brightness(img).enhance(0.96)
        img = ImageEnhance.Contrast(img).enhance(1.08)
        img.save(out_jpg, format="JPEG", quality=90)


def main():
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)

    c1 = "מסעדת_הגפן"
    c2 = "דני_כהן_הנדסת_חשמל"
    c3 = "סטודיו_נוגה_עיצוב"
    learn = "_learning_test"

    # 1. Clean tax invoice - fuel (פז)
    render_pdf(invoice_html(
        doc_title="חשבונית מס",
        vendor_name='פז שירותי דלק בע"מ',
        vendor_tax_id="514231802",
        vendor_addr="יגאל אלון 94, תל אביב",
        vendor_phone="03-6100100",
        invoice_number="77104",
        invoice_date="01/12/2026",
        client_name='מסעדת הגפן בע"מ',
        client_tax_id="510112233",
        items=[("תדלוק בנזין 95 — רכב מסחרי 42-819-30", "55 ליטר", "7.27", "400.00")],
        net="400.00", vat="72.00", total="472.00", accent="#0f4c81",
    ), OUT / c1 / "IMG_4021.pdf")

    # 2. Clean tax invoice - office supplies (אופיס דיפו)
    doc_office_html = invoice_html(
        doc_title="חשבונית מס",
        vendor_name='אופיס דיפו ישראל בע"מ',
        vendor_tax_id="515678902",
        vendor_addr="הסיבים 14, פתח תקווה",
        vendor_phone="03-9200200",
        invoice_number="88421",
        invoice_date="02/12/2026",
        client_name='מסעדת הגפן בע"מ',
        client_tax_id="510112233",
        items=[
            ("נייר צילום A4 ארגז 5 חבילות", "4", "150.00", "600.00"),
            ("טונר למדפסת משרדית", "1", "400.00", "400.00"),
        ],
        net="1,000.00", vat="180.00", total="1,180.00", accent="#1e5631",
    )
    render_pdf(doc_office_html, OUT / c1 / "doc_2026_02.pdf")

    # 3. Missing allocation number (> 5,000 ILS net)
    render_pdf(invoice_html(
        doc_title="חשבונית מס",
        vendor_name='שף מרקט סיטונאות מזון בע"מ',
        vendor_tax_id="512004508",
        vendor_addr="אזור התעשייה חולון, המרכבה 18",
        vendor_phone="03-5501122",
        invoice_number="90315",
        invoice_date="03/12/2026",
        client_name='מסעדת הגפן בע"מ',
        client_tax_id="510112233",
        items=[
            ("חומרי גלם למטבח — אספקה שבועית", "1", "5,400.00", "5,400.00"),
            ("שמן זית כתית מעולה 18 ליטר", "10", "300.00", "3,000.00"),
        ],
        net="8,400.00", vat="1,512.00", total="9,912.00", accent="#7a2e0e",
    ), OUT / c1 / "scan_8400.pdf")

    # 4. Duplicate invoice (different filename, exact same invoice #88421 from אופיס דיפו)
    render_pdf(doc_office_html, OUT / c1 / "document_copy.pdf")

    # 5. Clean tax invoice - software (קלאודטק)
    render_pdf(invoice_html(
        doc_title="חשבונית מס",
        vendor_name='קלאודטק תוכנה בע"מ',
        vendor_tax_id="513344556",
        vendor_addr="שדרות רוטשילד 22, תל אביב",
        vendor_phone="03-7778899",
        invoice_number="41022",
        invoice_date="02/12/2026",
        client_name="דני כהן – הנדסת חשמל",
        client_tax_id="055123456",
        items=[("רישיון שנתי לתוכנת שרטוט ותכנון חשמל", "1", "2,000.00", "2,000.00")],
        net="2,000.00", vat="360.00", total="2,360.00", accent="#2b4c7e",
    ), OUT / c2 / "inv_cloud.pdf")

    # 6. VAT arithmetic error (net 2,000, VAT printed as 240 instead of 360, total 2,240)
    render_pdf(invoice_html(
        doc_title="חשבונית מס",
        vendor_name='אלקטרו-גלים סחר בע"מ',
        vendor_tax_id="516102035",
        vendor_addr="החרש 8, חיפה",
        vendor_phone="04-8402233",
        invoice_number="61883",
        invoice_date="04/12/2026",
        client_name="דני כהן – הנדסת חשמל",
        client_tax_id="055123456",
        items=[("לוחות חשמל וציוד מיתוג", "1", "2,000.00", "2,000.00")],
        net="2,000.00", vat="240.00", total="2,240.00", accent="#5a2d82",
    ), OUT / c2 / "inv_vat_err.pdf")

    # 7. Invalid ח.פ. (514998879)
    render_pdf(invoice_html(
        doc_title="חשבונית מס",
        vendor_name='מוסך הצפון בע"מ',
        vendor_tax_id="514998879",
        vendor_addr="המוסכים 12, נתניה",
        vendor_phone="09-8621144",
        invoice_number="30914",
        invoice_date="04/12/2026",
        client_name="דני כהן – הנדסת חשמל",
        client_tax_id="055123456",
        items=[("טיפול תקופתי לרכב עבודה + החלפת בלמים", "1", "1,500.00", "1,500.00")],
        net="1,500.00", vat="270.00", total="1,770.00", accent="#3f4e4f",
    ), OUT / c2 / "inv_bad_id.pdf")

    # 8. Real Ticketsoft PDF (payment confirmation, NOT tax invoice)
    shutil.copy2(REAL_PDF, OUT / c2 / REAL_PDF.name)

    # 9. Clean tax invoice > 5,000 WITH valid allocation number
    render_pdf(invoice_html(
        doc_title="חשבונית מס",
        vendor_name='נכסי המרכז בע"מ',
        vendor_tax_id="517890125",
        vendor_addr="דרך מנחם בגין 125, תל אביב",
        vendor_phone="03-6950011",
        invoice_number="12045",
        invoice_date="01/12/2026",
        client_name="סטודיו נוגה עיצוב",
        client_tax_id="033445566",
        items=[("שכירות משרד וסטודיו — דצמבר 2026", "1", "6,000.00", "6,000.00")],
        net="6,000.00", vat="1,080.00", total="7,080.00",
        allocation_number="202612345", accent="#1f4e79",
    ), OUT / c3 / "rent_dec.pdf")

    # 10. Smartphone photo receipt (JPG) -> Vision path
    render_photo_receipt(OUT / c3 / "WhatsApp_Photo_Receipt.jpg")

    # 11. Corrupt PDF -> failed path
    (OUT / c3 / "broken_scan.pdf").write_bytes(b"\x00\x00\x00\x00CORRUPT_NOT_A_PDF_FILE_12345")

    # 12. Bonus learning-test invoice (second invoice from פז)
    render_pdf(invoice_html(
        doc_title="חשבונית מס",
        vendor_name='פז שירותי דלק בע"מ',
        vendor_tax_id="514231802",
        vendor_addr="יגאל אלון 94, תל אביב",
        vendor_phone="03-6100100",
        invoice_number="77209",
        invoice_date="06/12/2026",
        client_name='מסעדת הגפן בע"מ',
        client_tax_id="510112233",
        items=[("תדלוק סולר — רכב חלוקה", "41 ליטר", "7.32", "300.00")],
        net="300.00", vat="54.00", total="354.00", accent="#0f4c81",
    ), OUT / learn / "paz_second_invoice.pdf")

    # Verify PDF text extraction
    print("Generated demo files:")
    for p in sorted(OUT.rglob("*")):
        if not p.is_file():
            continue
        if p.suffix.lower() == ".pdf":
            if p.name == "broken_scan.pdf":
                print(f"  [CORRUPT] {p.relative_to(OUT)} ({p.stat().st_size} bytes)")
            else:
                txt = "".join((pg.extract_text() or "") for pg in PdfReader(str(p)).pages)
                print(f"  [PDF] {p.relative_to(OUT)} -> {len(txt.strip())} chars")
                assert len(txt.strip()) > 60, f"Too little text in {p}"
        else:
            print(f"  [IMG] {p.relative_to(OUT)} ({p.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
