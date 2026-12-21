"""Document text extraction, Python Hebrew OCR, prompt building and AI-output normalization."""
import base64
import io
import json
import logging
import re
from datetime import datetime
from pathlib import Path

from .config import cfg

log = logging.getLogger("accounting.extraction")

PDF_EXT = {".pdf"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}


class UnreadableDocument(Exception):
    pass


# ------------------------------------------------------------------ reading
def extract_pdf_text(path: Path) -> str:
    from pypdf import PdfReader
    with open(path, "rb") as f:
        head = f.read(1024)
    if b"%PDF" not in head:
        raise UnreadableDocument("הקובץ אינו PDF תקין (חסרה כותרת PDF) — כנראה קובץ פגום")
    try:
        reader = PdfReader(str(path))
        parts = [(p.extract_text() or "") for p in reader.pages[:3]]
    except Exception as e:  # noqa
        raise UnreadableDocument(f"לא ניתן לפתוח את קובץ ה-PDF: {e}")
    text = "\n".join(parts)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text)
    return text.strip()


def _load_pil_pages(path: Path, max_pages: int = 1, dpi: int | None = None):
    """Load first page(s) of a PDF or image as EXIF-transposed PIL Image objects."""
    from PIL import Image, ImageOps

    ext = path.suffix.lower()
    try:
        if ext in PDF_EXT:
            from pdf2image import convert_from_path

            use_dpi = dpi if dpi is not None else int(cfg()["extraction"].get("vision_dpi", 150))
            return convert_from_path(str(path), dpi=use_dpi, first_page=1, last_page=max_pages)
        img = Image.open(path)
        img.load()
        img = ImageOps.exif_transpose(img)
        return [img]
    except Exception as e:  # noqa
        raise UnreadableDocument(f"לא ניתן לקרוא את התמונה/הסריקה: {e}")


def render_images(path: Path, max_pages=1):
    """Return list of base64 JPEG images for vision (first page(s))."""
    pages = _load_pil_pages(path, max_pages=max_pages, dpi=int(cfg()["extraction"].get("vision_dpi", 150)))
    images = []
    for img in pages:
        img = img.convert("RGB")
        img.thumbnail((1024, 1024))
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=82)
        images.append(base64.b64encode(buf.getvalue()).decode())
    return images


_OCR_PURE_NUM_RE = re.compile(r"^[\[(₪$€]?\d[\d.,:/\-]*[%)\]]?$")


def _ocr_words(data: dict, min_conf: float = 10.0) -> list[dict]:
    """Extract word bounding boxes from pytesseract Output.DICT."""
    out: list[dict] = []
    texts = data.get("text") or []
    confs = data.get("conf") or []
    for i, raw in enumerate(texts):
        txt = (raw or "").strip()
        if not txt:
            continue
        try:
            conf = float(confs[i])
        except (ValueError, TypeError, IndexError):
            conf = -1.0
        if conf < min_conf:
            continue
        if conf < 25.0 and not re.search(r"[א-ת\d]", txt):
            continue
        left = int(data["left"][i])
        top = int(data["top"][i])
        width = int(data["width"][i])
        height = int(data["height"][i])
        out.append({
            "text": txt,
            "l": left,
            "t": top,
            "r": left + width,
            "cy": top + height / 2.0,
            "h": height,
        })
    return out


def _ocr_overlap_x(a: dict, b: dict) -> float:
    inter = max(0, min(a["r"], b["r"]) - max(a["l"], b["l"]))
    min_w = max(1, min(a["r"] - a["l"], b["r"] - b["l"]))
    return inter / min_w


def _ocr_same_row(a: dict, b: dict) -> bool:
    return abs(a["cy"] - b["cy"]) <= max(14.0, max(a["h"], b["h"]) * 0.65)


def _ocr_page_fused(img, ocr_lang: str) -> str:
    """Fuse heb+eng Hebrew text with eng numeric tokens to avoid Tesseract RTL digit truncation."""
    import pytesseract
    from pytesseract import Output

    if "heb" not in ocr_lang:
        return pytesseract.image_to_string(img, lang=ocr_lang, config="--oem 1 --psm 6", timeout=25)

    d_heb = _ocr_words(
        pytesseract.image_to_data(img, lang=ocr_lang, config="--oem 1 --psm 6", output_type=Output.DICT, timeout=25),
        min_conf=10.0,
    )
    if not d_heb:
        return ""
    d_eng = _ocr_words(
        pytesseract.image_to_data(img, lang="eng", config="--oem 1 --psm 6", output_type=Output.DICT, timeout=20),
        min_conf=25.0,
    )

    heb_alpha = [w for w in d_heb if re.search(r"[א-תA-Za-z]", w["text"])]
    eng_nums = [
        w for w in d_eng
        if _OCR_PURE_NUM_RE.match(w["text"])
        and not any(_ocr_same_row(w, hw) and _ocr_overlap_x(w, hw) > 0.25 for hw in heb_alpha)
    ]

    fused = [
        hw for hw in d_heb
        if not any(_ocr_same_row(hw, ew) and _ocr_overlap_x(hw, ew) > 0.25 for ew in eng_nums)
    ]
    fused.extend(eng_nums)
    fused.sort(key=lambda w: w["cy"])

    lines: list[dict] = []
    for w in fused:
        if not lines or abs(w["cy"] - lines[-1]["cy"]) > max(14.0, w["h"] * 0.65):
            lines.append({"cy": w["cy"], "words": [w]})
        else:
            lines[-1]["words"].append(w)
            lines[-1]["cy"] = sum(x["cy"] for x in lines[-1]["words"]) / len(lines[-1]["words"])

    return "\n".join(" ".join(w["text"] for w in sorted(ln["words"], key=lambda w: -w["r"])) for ln in lines)


def ocr_document(path: Path, max_pages: int = 2) -> str:
    """Run fast local Tesseract Hebrew+English OCR on scanned PDFs or receipt images."""
    ext_cfg = cfg().get("extraction") or {}
    if not ext_cfg.get("ocr_enabled", True):
        return ""
    ocr_lang = str(ext_cfg.get("ocr_lang") or "heb+eng").strip() or "heb+eng"
    ocr_dpi = int(ext_cfg.get("ocr_dpi") or 220)

    try:
        from PIL import Image, ImageOps

        pages = _load_pil_pages(path, max_pages=max_pages, dpi=ocr_dpi)
        parts: list[str] = []
        for page in pages:
            img = page.convert("L")
            img = ImageOps.autocontrast(img, cutoff=1)
            if img.width < 1200:
                new_w = min(2200, max(1200, img.width * 2))
                new_h = max(1, int(round(img.height * (new_w / max(1, img.width)))))
                img = img.resize((new_w, new_h), Image.Resampling.LANCZOS)
            txt = _ocr_page_fused(img, ocr_lang)
            if txt and txt.strip():
                parts.append(txt.strip())
    except UnreadableDocument:
        raise
    except Exception as exc:  # noqa
        log.warning("Hebrew OCR failed for %s (%s); falling back to vision", path.name, exc)
        return ""

    text = "\n".join(parts)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text)
    return text.strip()


def read_document(path: Path):
    """Return (mode, text, images). mode = text|ocr|vision."""
    if not path.exists() or path.stat().st_size == 0:
        raise UnreadableDocument("הקובץ ריק")
    ext = path.suffix.lower()
    ext_cfg = cfg()["extraction"]
    min_chars = int(ext_cfg["min_text_chars"])
    max_chars = int(ext_cfg["max_text_chars"])

    if ext in PDF_EXT:
        text = extract_pdf_text(path)
        if len(re.sub(r"\s", "", text)) >= min_chars:
            return "text", text[:max_chars], []
        ocr_text = ocr_document(path, max_pages=2)
        if len(re.sub(r"\s", "", ocr_text)) >= min_chars:
            return "ocr", ocr_text[:max_chars], []
        return "vision", (ocr_text or text), render_images(path)
    if ext in IMAGE_EXT:
        ocr_text = ocr_document(path, max_pages=1)
        if len(re.sub(r"\s", "", ocr_text)) >= min_chars:
            return "ocr", ocr_text[:max_chars], []
        return "vision", ocr_text, render_images(path)
    raise UnreadableDocument(f"סוג קובץ לא נתמך: {ext}")


# ------------------------------------------------------------------ prompts & schema
def system_prompt(mode: str = "text") -> str:
    from . import llm_rules_store

    c = cfg()
    cats = ", ".join(f'"{k}"={v["name"]}' for k, v in c["categories"].items())
    types = ", ".join(f'"{k}"={v}' for k, v in c["document_types"].items())
    if mode == "vision":
        prefix = "MODE: IMAGE_VISION_EXTRACTION.\n"
    elif mode == "ocr":
        prefix = "MODE: HEBREW_OCR_TEXT_EXTRACTION (text may contain minor OCR artifacts).\n"
    else:
        prefix = "MODE: TEXT_DOCUMENT_EXTRACTION.\n"

    active_rules = llm_rules_store.get_active_rules(mode)
    if active_rules:
        rules_lines = "\n".join(
            f"{idx}. [{r['category']}] {r['name']}: {r['instruction']}"
            for idx, r in enumerate(active_rules, start=1)
        )
        rules_block = f"\nExtraction rules (apply strictly):\n{rules_lines}\n"
    else:
        rules_block = ""

    return prefix + f"""Israeli bookkeeping extractor. Reply with ONE valid JSON object only (null if absent, never invent values).

Fields:
- doc_type: {types}
- vendor_name: issuing supplier/business name that ISSUED the invoice (keep Hebrew)
- vendor_tax_id: supplier ח.פ./ע.מ./עוסק מורשה digits (never copy customer ID)
- customer_name: recipient business after "לכבוד" without the word "לכבוד" (Hebrew, null if absent)
- customer_tax_id: recipient ח.פ./ע.מ. digits next to "לכבוד" (null if absent)
- invoice_number: document/invoice number (not the date)
- invoice_date: "YYYY-MM-DD" (convert Israeli DD/MM/YYYY, e.g. 02/12/2026 -> "2026-12-02")
- allocation_number: מספר הקצאה digits ONLY if "הקצאה" appears (else null)
- amount_before_vat: number
- vat_amount: number
- total: total payable including VAT (number)
- currency: "ILS" unless stated otherwise
- expense_category: {cats}
- description: short Hebrew description of what was purchased (max 6 words)
{rules_block}"""


def user_prompt(text: str) -> str:
    return f"Invoice text:\n\"\"\"\n{text}\n\"\"\"\nReturn the JSON now."


VISION_USER_PROMPT = "This image is an Israeli invoice/receipt (Hebrew). Extract the fields as JSON now."


# ------------------------------------------------------------------ normalization
FIELD_KEYS = ["doc_type", "vendor_name", "vendor_tax_id", "customer_name", "customer_tax_id",
              "invoice_number", "invoice_date", "allocation_number", "amount_before_vat",
              "vat_amount", "total", "currency", "expense_category", "description"]


def extraction_json_schema() -> dict:
    """Structured JSON Schema passed to Ollama 'format' so all canonical keys are always emitted."""
    c = cfg()
    return {
        "type": "object",
        "properties": {
            "doc_type": {"type": ["string", "null"], "enum": list(c["document_types"].keys()) + [None]},
            "vendor_name": {"type": ["string", "null"]},
            "vendor_tax_id": {"type": ["string", "null"]},
            "customer_name": {"type": ["string", "null"]},
            "customer_tax_id": {"type": ["string", "null"]},
            "invoice_number": {"type": ["string", "null"]},
            "invoice_date": {"type": ["string", "null"]},
            "allocation_number": {"type": ["string", "null"]},
            "amount_before_vat": {"type": ["number", "null"]},
            "vat_amount": {"type": ["number", "null"]},
            "total": {"type": ["number", "null"]},
            "currency": {"type": ["string", "null"]},
            "expense_category": {"type": ["string", "null"], "enum": list(c["categories"].keys()) + [None]},
            "description": {"type": ["string", "null"]},
        },
        "required": FIELD_KEYS,
    }

NUM_FIELDS = {"amount_before_vat", "vat_amount", "total"}


def parse_ai_json(raw):
    if isinstance(raw, dict):
        return raw
    if raw is None:
        return {}
    s = str(raw).strip()
    s = re.sub(r"^```(?:json)?|```$", "", s, flags=re.M).strip()
    try:
        obj = json.loads(s)
        if isinstance(obj, dict):
            return obj
    except Exception:  # noqa
        pass
    m = re.search(r"\{.*\}", s, flags=re.S)
    if m:
        try:
            obj = json.loads(m.group(0))
            if isinstance(obj, dict):
                return obj
        except Exception:  # noqa
            pass
    return {}


def to_number(v):
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return round(float(v), 2)
    s = str(v).replace("₪", "").replace("ש\"ח", "").replace("NIS", "").replace("ILS", "")
    s = s.replace(",", "").strip()
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    return round(float(m.group(0)), 2) if m else None


def to_date(v):
    if not v:
        return None
    s = str(v).strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d.%m.%Y", "%d-%m-%Y", "%d/%m/%y", "%d.%m.%y", "%Y/%m/%d"):
        try:
            return datetime.strptime(s[:10] if fmt == "%Y-%m-%d" else s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    m = re.search(r"(\d{1,2})[./-](\d{1,2})[./-](\d{2,4})", s)
    if m:
        d, mo, y = m.groups()
        y = int(y) + 2000 if len(y) == 2 else int(y)
        try:
            return datetime(y, int(mo), int(d)).strftime("%Y-%m-%d")
        except ValueError:
            return None
    return None


def digits(v):
    if v is None:
        return None
    d = re.sub(r"\D", "", str(v))
    return d or None


DOC_TYPE_HE = [
    ("חשבונית מס קבלה", "tax_invoice_receipt"), ("חשבונית מס/קבלה", "tax_invoice_receipt"),
    ("חשבונית מס-קבלה", "tax_invoice_receipt"), ("זיכוי", "credit_note"),
    ("חשבונית מס", "tax_invoice"), ("אישור תשלום", "payment_confirmation"), ("קבלה", "receipt"),
]


def norm_doc_type(v, text=""):
    keys = cfg()["document_types"]
    if v in keys:
        return v
    s = str(v or "")
    for he, k in DOC_TYPE_HE:
        if he in s:
            return k
    for k, he in keys.items():
        if he == s:
            return k
    return "other" if v else None


def norm_category(v):
    cats = cfg()["categories"]
    if v in cats:
        return v
    s = str(v or "")
    for k, c in cats.items():
        if c["name"] == s or (s and s in c["name"]):
            return k
    return "other"


CATEGORY_KEYWORDS: list[tuple[str, tuple[str, ...]]] = [
    ("fuel", ("דלק", "סולר", "בנזין", "פז ", "פז שירותי", "סונול", "דור אלון", "מוסך", "צמיג", "אחזקת רכב", "טיפול לרכב", "שטיפת רכב")),
    ("software", ("תוכנה", "קלאוד", "ענן", "רישיון", "אחסון אתר", "שרת", "דומיין", "saas", "cloud", "microsoft", "google workspace", "adobe", "aws", "azure")),
    ("office", ("אופיס", "ציוד משרדי", "נייר", "מדפסת", "דיו", "טונר", "כלי כתיבה", "אלקטרו", "ציוד היקפי", "מקלדת", "עכבר", "מסך", "מחשב")),
    ("rent", ("שכירות", "דמי שכירות", "נכסי", "ארנונה", "דמי ניהול", "אחזקת מבנה")),
    ("telecom", ("תקשורת", "סלולר", "אינטרנט", "בזק", "פרטנר", "סלקום", "פלאפון", "הוט", "סיבים", "טלפון")),
    ("hospitality", ("קפה", "מסעדה", "כיבוד", "אירוח", "מזון", "קייטרינג", "מאפייה", "ארוחה", "ארוחת בוקר", "סיטונאות מזון")),
    ("travel", ("חניה", "חניון", "פנגו", "סלופארק", "כביש 6", "מנהרות", "אגרה", "נסיע", "רכבת", "מונית", "אוטובוס", "טיסה", "מלון")),
    ("professional", ("ייעוץ", 'עו"ד', "עורך דין", 'רו"ח', "רואה חשבון", "שכר טרחה", "משפטי", "הנהלת חשבונות", "ביקורת", "ביטוח")),
    ("utilities", ("חברת החשמל", "חשבון חשמל", "צריכת חשמל", "תאגיד מים", "חשבון מים", "גז", "מי אביבים", "הגיחון")),
]


def _match_keywords(hay: str, cats: dict) -> str | None:
    if not hay.strip():
        return None
    low = hay.lower()
    for cat_key, keywords in CATEGORY_KEYWORDS:
        if cat_key not in cats:
            continue
        for kw in keywords:
            if kw.lower() in low:
                return cat_key
    return None


def infer_category_fallback(vendor_name: str | None, description: str | None, text: str = "") -> str | None:
    """Match vendor+description first, then full text, against Israeli expense keywords."""
    cats = cfg()["categories"]
    primary = " ".join(str(x or "") for x in (vendor_name, description))
    return _match_keywords(primary, cats) or _match_keywords(text, cats)


_TAX_LABEL_RE = r"(?<![א-ת])(?:ח\.?\s?פ\.?|ח\"פ|ע\.?\s?מ\.?|ע\"מ|עוסק\s+מורשה|מס['׳]?\s*עוסק)"


def _pad_tax_id(raw: str | None) -> str | None:
    d = digits(raw)
    if not d:
        return None
    return d.zfill(9) if len(d) == 8 else d


def _clean_entity_name(s: str) -> str | None:
    s = re.sub(r"^[\s:\-–—/|]+|[\s:\-–—/|]+$", "", s or "")
    s = re.sub(r"\s{2,}", " ", s).strip()
    if not s or not re.search(r"[א-תA-Za-z]{2}", s):
        return None
    return s


def _extract_customer_from_body(body: str) -> tuple[str | None, str | None]:
    cid = None
    # Visual-reversed tax prefix: "055123456 ח.פ./ע.מ דני כהן – הנדסת חשמל"
    m_rev = re.match(
        rf"^(?P<cid>\d[\d\- ]{{6,11}}\d)\s*(?:{_TAX_LABEL_RE}(?:\s*/\s*{_TAX_LABEL_RE})?\s*[:\-–—]?\s*)?(?P<cname>.+)$",
        body.strip(),
    )
    if m_rev and re.search(r"[א-תA-Za-z]{2}", m_rev.group("cname")):
        cid = _pad_tax_id(m_rev.group("cid"))
        body = m_rev.group("cname")
    else:
        # Logical order tax suffix: "מסעדת הגפן בע\"מ ח.פ. 510112233"
        m_fwd = re.search(rf"{_TAX_LABEL_RE}(?:\s*/\s*{_TAX_LABEL_RE})?\s*[:\-–—]?\s*(\d[\d\- ]{{6,11}}\d)", body)
        if m_fwd:
            cid = _pad_tax_id(m_fwd.group(1))
            body = body[:m_fwd.start()] + " " + body[m_fwd.end():]
        else:
            # Bare trailing/leading tax digits separated by whitespace or punctuation
            m_tail = re.search(r"(?:^|[\s,(])(\d{8,9})(?:$|[\s,)])", body)
            if m_tail:
                cid = _pad_tax_id(m_tail.group(1))
                body = body[:m_tail.start()] + " " + body[m_tail.end():]
    body = re.sub(rf"{_TAX_LABEL_RE}(?:\s*/\s*{_TAX_LABEL_RE})?", " ", body)
    return _clean_entity_name(body), cid


def regex_fallbacks(text: str):
    """Deterministic helpers for Israeli tax IDs, allocation numbers and 'לכבוד' customer lines."""
    out = {}
    if not text:
        return out

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    for idx, line in enumerate(lines):
        if "לכבוד" not in line:
            continue
        # 1) pypdf RTL visual-reversed line: "055123456 ח.פ./ע.מ דני כהן – הנדסת חשמללכבוד:"
        m_vis = re.match(r"^(?P<body>.+?)\s*לכבוד\s*:?\s*$", line)
        if m_vis and not re.match(r"^לכבוד\b", line):
            cname, cid = _extract_customer_from_body(m_vis.group("body"))
            if cname:
                out["customer_name"] = cname
            if cid:
                out["customer_tax_id"] = cid
            if cname or cid:
                break
        # 2) Logical RTL/LTR line: "לכבוד: מסעדת הגפן בע\"מ ח.פ. 510112233" or next line
        m_log = re.search(r"לכבוד\s*[:\-]?\s*(?P<body>.*)$", line)
        if m_log:
            body = m_log.group("body").strip()
            if not body and idx + 1 < len(lines):
                nxt = lines[idx + 1]
                if not re.search(r"(?:תאריך|חשבונית|סה\"כ|מע\"מ|סכום)", nxt):
                    body = nxt
            if body:
                cname, cid = _extract_customer_from_body(body)
                if cname:
                    out["customer_name"] = cname
                if cid:
                    out["customer_tax_id"] = cid
                if cname or cid:
                    break

    cust_tid = out.get("customer_tax_id")

    # Vendor tax ID: logical order first, then pypdf visual-reversed ("513344556ח.פ. / עוסק מורשה")
    for pattern in (
        rf"{_TAX_LABEL_RE}\s*[:\-]?\s*(\d[\d\- ]{{7,11}}\d)",
        rf"(\d[\d\- ]{{6,11}}\d)\s*{_TAX_LABEL_RE}",
    ):
        for m in re.finditer(pattern, text):
            cand = _pad_tax_id(m.group(1))
            if cand and cand != cust_tid:
                out["vendor_tax_id"] = cand
                break
        if "vendor_tax_id" in out:
            break

    # Allocation number: forward or visual-reversed
    m = re.search(r"(?:מספר|מס['׳]?)\s*הקצאה\s*[:\-]?\s*(\d{6,12})", text)
    if not m:
        m = re.search(r"(\d{6,12})\s*(?:מספר|מס['׳]?)\s*הקצאה", text)
    if m:
        out["allocation_number"] = m.group(1)
    return out


def normalize(raw_obj: dict, text: str = ""):
    """Return (fields, auto_fields)."""
    raw_obj = raw_obj if isinstance(raw_obj, dict) else {}
    f = {k: raw_obj.get(k) for k in FIELD_KEYS}
    auto = []
    for k in NUM_FIELDS:
        f[k] = to_number(f[k])
    f["invoice_date"] = to_date(f["invoice_date"])
    f["vendor_tax_id"] = _pad_tax_id(f["vendor_tax_id"])
    f["customer_tax_id"] = _pad_tax_id(f.get("customer_tax_id"))
    f["allocation_number"] = digits(f["allocation_number"])
    f["invoice_number"] = (str(f["invoice_number"]).strip() if f["invoice_number"] not in (None, "") else None)
    f["doc_type"] = norm_doc_type(f["doc_type"], text)
    f["expense_category"] = norm_category(f["expense_category"])
    f["currency"] = (f["currency"] or "ILS")
    if str(f["currency"]).strip() in ("₪", "ש\"ח", "שח", "NIS"):
        f["currency"] = "ILS"

    had_kavod = "כבוד" in str(raw_obj.get("customer_name") or "")
    for k in ("vendor_name", "customer_name", "description"):
        if f[k] is not None:
            cleaned = str(f[k]).strip()
            if k == "customer_name":
                cleaned = re.sub(r"\s*ל?כבוד\s*:?\s*$", "", cleaned).strip()
            if k in ("vendor_name", "customer_name"):
                cleaned = re.sub(r"^[\s:\-–—]+|[\s:\-–—]+$", "", cleaned).strip()
            f[k] = cleaned or None

    # Guard against hallucinated allocation_number (copying tax ID or date when "הקצאה" is absent)
    if text and "הקצאה" not in text:
        f["allocation_number"] = None
    elif f["allocation_number"] and f["allocation_number"] in (f.get("vendor_tax_id"), f.get("customer_tax_id")):
        f["allocation_number"] = None

    # Deterministic fallbacks for לכבוד customer & Israeli tax/allocation IDs
    fb = regex_fallbacks(text)
    for k, v in fb.items():
        if not v:
            continue
        if not f.get(k):
            f[k] = v
            auto.append(k)
        elif k == "customer_name" and (had_kavod or f.get("customer_name") == f.get("vendor_name")):
            f[k] = v
            auto.append(k)
        elif k == "customer_tax_id" and f.get("customer_tax_id") == f.get("vendor_tax_id") and v != f.get("vendor_tax_id"):
            f[k] = v
            auto.append(k)

    # Deterministic category fallback (also rescues clear rent/hospitality/fuel misclassified as "office")
    if f["expense_category"] in (None, "", "other"):
        inferred = infer_category_fallback(f.get("vendor_name"), f.get("description"), text)
        if inferred:
            f["expense_category"] = inferred
            auto.append("expense_category")
    elif f["expense_category"] == "office":
        inferred = infer_category_fallback(f.get("vendor_name"), f.get("description"), "")
        if inferred in ("rent", "hospitality", "fuel"):
            f["expense_category"] = inferred
            auto.append("expense_category")
    return f, auto
