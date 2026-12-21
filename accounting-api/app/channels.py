"""Direct ingestion channels: Email (IMAP / Microsoft Graph) & WhatsApp webhooks."""
import base64
import binascii
import copy
import email
import email.policy
import email.utils
import hashlib
import hmac
import imaplib
import ipaddress
import logging
import re
import time
from pathlib import Path
from urllib.parse import urlparse

import httpx

from . import settings_store

log = logging.getLogger("accounting.channels")

ALLOWED_EXT = {".pdf", ".jpg", ".jpeg", ".png", ".webp"}
MAX_DOWNLOAD_BYTES = 15 * 1024 * 1024
CHANNEL_SECRETS = {
    "email_ingest": ("imap_password", "graph_client_secret"),
    "whatsapp": ("access_token", "webhook_secret"),
}


def merge_channel_patch(channel_key: str, patch: dict | None) -> dict:
    """Merge an unsaved UI patch onto stored channel settings, preserving masked secrets."""
    current_all = settings_store.get_settings()
    base = copy.deepcopy(((current_all.get("channels") or {}).get(channel_key)) or {})
    if not isinstance(patch, dict):
        return base
    cleaned = copy.deepcopy(patch)
    for sec_field in CHANNEL_SECRETS.get(channel_key, ()):
        if sec_field in cleaned and cleaned[sec_field] == "***":
            cleaned[sec_field] = base.get(sec_field, "")
        cleaned.pop(f"has_{sec_field}", None)
    return settings_store.deep_merge(base, cleaned)


def normalize_phone(val: str) -> str:
    return re.sub(r"\D+", "", str(val or ""))


def _extract_email_addr(sender: str) -> str:
    _, addr = email.utils.parseaddr(str(sender or ""))
    return (addr or str(sender or "")).strip().lower()


def sender_allowed(sender: str, allowed_list: list[str] | tuple[str, ...] | None, is_phone: bool = False) -> bool:
    """Return True if allow-list is empty or sender matches an allowed address/domain/phone."""
    entries = [str(x).strip() for x in (allowed_list or []) if str(x).strip()]
    if not entries:
        return True
    if is_phone:
        s_digits = normalize_phone(sender)
        if not s_digits:
            return False
        s_tail = s_digits[-9:] if len(s_digits) >= 9 else s_digits
        for pat in entries:
            p_digits = normalize_phone(pat)
            if not p_digits:
                continue
            p_tail = p_digits[-9:] if len(p_digits) >= 9 else p_digits
            if s_digits == p_digits or (len(s_tail) >= 7 and s_tail == p_tail):
                return True
        return False

    addr = _extract_email_addr(sender)
    if not addr or "@" not in addr:
        return False
    domain = addr.split("@", 1)[1]
    for pat in entries:
        p = pat.lower()
        if "@" in p:
            if p.startswith("@"):
                if domain == p[1:]:
                    return True
            elif addr == p:
                return True
        elif domain == p:
            return True
    return False


def _validate_external_url(url: str, allowed_base: str = "") -> str:
    """Guard against SSRF when downloading remote WhatsApp media."""
    u = str(url or "").strip()
    if not u:
        raise ValueError("חסרה כתובת מדיה להורדה")
    parsed = urlparse(u)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("כתובת מדיה אינה חוקית")

    base_parsed = urlparse(allowed_base.strip()) if allowed_base and allowed_base.strip() else None
    matches_base = bool(
        base_parsed
        and base_parsed.scheme.lower() == scheme
        and (base_parsed.hostname or "").lower() == host
    )
    if scheme != "https" and not matches_base:
        raise ValueError("הורדת מדיה מותרת רק דרך HTTPS")

    if not matches_base:
        if host in ("localhost", "localhost.localdomain"):
            raise ValueError("כתובת יעד פנימית חסומה")
        try:
            ip = ipaddress.ip_address(host)
            if ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
                raise ValueError("כתובת IP חסומה מטעמי אבטחה")
        except ValueError as exc:
            # Not an IP literal -> domain name; only raise if we explicitly threw ValueError above
            if "חסומה" in str(exc):
                raise
    return u


def _download_media(
    url: str,
    headers: dict | None = None,
    auth: tuple[str, str] | None = None,
    allowed_base: str = "",
) -> bytes:
    safe_url = _validate_external_url(url, allowed_base=allowed_base)
    buf = bytearray()
    with httpx.Client(timeout=20.0, follow_redirects=True) as client:
        with client.stream("GET", safe_url, headers=headers or {}, auth=auth) as resp:
            resp.raise_for_status()
            for chunk in resp.iter_bytes():
                buf.extend(chunk)
                if len(buf) > MAX_DOWNLOAD_BYTES:
                    raise ValueError("קובץ המדיה חורג ממגבלת 15MB")
    return bytes(buf)


def _imap_connect(cfg_e: dict):
    host = (cfg_e.get("imap_host") or "").strip()
    if not host:
        raise ValueError("לא הוגדר שרת IMAP")
    port = int(cfg_e.get("imap_port") or 993)
    use_ssl = bool(cfg_e.get("imap_use_ssl", True))
    if use_ssl:
        conn = imaplib.IMAP4_SSL(host, port, timeout=15)
    else:
        conn = imaplib.IMAP4(host, port, timeout=15)
        conn.starttls()
    user = (cfg_e.get("imap_user") or "").strip()
    pw = cfg_e.get("imap_password") or ""
    if user:
        conn.login(user, pw)
    return conn


def _graph_token(cfg_e: dict) -> str:
    tenant = (cfg_e.get("graph_tenant_id") or "").strip()
    client_id = (cfg_e.get("graph_client_id") or "").strip()
    client_secret = cfg_e.get("graph_client_secret") or ""
    mailbox = (cfg_e.get("graph_mailbox") or "").strip()
    if not (tenant and client_id and client_secret and mailbox):
        raise ValueError("יש להשלים Tenant ID, Client ID, Client Secret ותיבת דואר עבור Microsoft Graph")
    tok_url = f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token"
    with httpx.Client(timeout=15.0) as client:
        r = client.post(tok_url, data={
            "client_id": client_id,
            "client_secret": client_secret,
            "scope": "https://graph.microsoft.com/.default",
            "grant_type": "client_credentials",
        })
        r.raise_for_status()
        tok = (r.json() or {}).get("access_token")
    if not tok:
        raise ValueError("שרת Microsoft Graph לא החזיר Access Token")
    return tok


def test_email_channel(patch: dict | None = None) -> dict:
    """Verify IMAP or Microsoft Graph connectivity without modifying unread state."""
    cfg_e = merge_channel_patch("email_ingest", patch)
    proto = (cfg_e.get("protocol") or "imap").lower()
    if proto == "graph":
        tok = _graph_token(cfg_e)
        mailbox = (cfg_e.get("graph_mailbox") or "").strip()
        with httpx.Client(timeout=15.0) as client:
            r = client.get(
                f"https://graph.microsoft.com/v1.0/users/{mailbox}/mailFolders/inbox",
                headers={"Authorization": f"Bearer {tok}"},
            )
            r.raise_for_status()
            folder = r.json() or {}
        total = int(folder.get("totalItemCount") or 0)
        unseen = int(folder.get("unreadItemCount") or 0)
        return {
            "ok": True,
            "protocol": "graph",
            "mailbox": mailbox,
            "total_messages": total,
            "unseen_messages": unseen,
            "message": f"חיבור Microsoft Graph תקין ({mailbox}): {total} הודעות, {unseen} שלא נקראו",
        }

    mailbox = (cfg_e.get("imap_mailbox") or "INBOX").strip() or "INBOX"
    conn = _imap_connect(cfg_e)
    try:
        typ, data = conn.select(mailbox, readonly=True)
        if typ != "OK":
            raise ValueError(f"בחירת תיקייה {mailbox} נכשלה")
        total = int((data[0] or b"0").decode(errors="ignore") or 0)
        typ2, udata = conn.search(None, "UNSEEN")
        unseen = len((udata[0] or b"").split()) if typ2 == "OK" and udata else 0
    finally:
        try:
            conn.logout()
        except Exception:
            pass
    return {
        "ok": True,
        "protocol": "imap",
        "mailbox": mailbox,
        "total_messages": total,
        "unseen_messages": unseen,
        "message": f"חיבור IMAP תקין ({mailbox}): {total} הודעות, {unseen} שלא נקראו",
    }


def _poll_imap(cfg_e: dict, save_fn, actor: str, max_messages: int) -> dict:
    mailbox = (cfg_e.get("imap_mailbox") or "INBOX").strip() or "INBOX"
    mark_read = bool(cfg_e.get("mark_as_read", True))
    allowed = cfg_e.get("allowed_senders") or []
    default_client = (cfg_e.get("default_client") or "").strip() or None

    processed_emails = 0
    skipped_senders = 0
    ingested_files: list[dict] = []
    errors: list[str] = []

    conn = _imap_connect(cfg_e)
    try:
        typ, _ = conn.select(mailbox, readonly=not mark_read)
        if typ != "OK":
            raise ValueError(f"בחירת תיקייה {mailbox} נכשלה")
        typ, data = conn.search(None, "UNSEEN")
        if typ != "OK" or not data:
            return {
                "ok": True, "protocol": "imap", "processed_emails": 0,
                "ingested_count": 0, "ingested_files": [], "skipped_senders": 0, "errors": [],
            }
        uids = [u for u in (data[0] or b"").split() if u][:max_messages]
        for msg_id in uids:
            processed_emails += 1
            try:
                ftyp, fdata = conn.fetch(msg_id, "(BODY.PEEK[])")
                if ftyp != "OK" or not fdata:
                    continue
                raw_bytes = None
                for part in fdata:
                    if isinstance(part, tuple) and len(part) >= 2 and isinstance(part[1], (bytes, bytearray)):
                        raw_bytes = bytes(part[1])
                        break
                if not raw_bytes:
                    continue
                msg = email.message_from_bytes(raw_bytes, policy=email.policy.default)
                sender = str(msg.get("From") or "")
                subject = str(msg.get("Subject") or "")
                if not sender_allowed(sender, allowed, is_phone=False):
                    skipped_senders += 1
                    continue

                saved_this_msg = 0
                for att in msg.iter_attachments():
                    fname = att.get_filename() or ""
                    if not fname:
                        ctype = (att.get_content_type() or "").lower()
                        ext_map = {
                            "application/pdf": ".pdf",
                            "image/jpeg": ".jpg",
                            "image/png": ".png",
                            "image/webp": ".webp",
                        }
                        if ctype in ext_map:
                            fname = f"email_att_{int(time.time())}{ext_map[ctype]}"
                    if Path(fname).suffix.lower() not in ALLOWED_EXT:
                        continue
                    payload = att.get_payload(decode=True) or b""
                    if not payload:
                        continue
                    try:
                        res = save_fn(
                            filename=fname,
                            data=payload,
                            source="email",
                            sender=sender[:250],
                            subject=subject[:250],
                            client=default_client,
                            actor=actor,
                        )
                        ingested_files.append(res)
                        saved_this_msg += 1
                    except Exception as exc:
                        errors.append(f"{fname}: {exc}")

                if mark_read and saved_this_msg >= 0:
                    conn.store(msg_id, "+FLAGS", "(\\Seen)")
            except Exception as exc:
                errors.append(f"email {msg_id!r}: {exc}")
    finally:
        try:
            conn.logout()
        except Exception:
            pass

    return {
        "ok": True,
        "protocol": "imap",
        "processed_emails": processed_emails,
        "ingested_count": len(ingested_files),
        "ingested_files": ingested_files,
        "skipped_senders": skipped_senders,
        "errors": errors,
    }


def _poll_graph(cfg_e: dict, save_fn, actor: str, max_messages: int) -> dict:
    tok = _graph_token(cfg_e)
    mailbox = (cfg_e.get("graph_mailbox") or "").strip()
    mark_read = bool(cfg_e.get("mark_as_read", True))
    allowed = cfg_e.get("allowed_senders") or []
    default_client = (cfg_e.get("default_client") or "").strip() or None

    processed_emails = 0
    skipped_senders = 0
    ingested_files: list[dict] = []
    errors: list[str] = []

    headers = {"Authorization": f"Bearer {tok}"}
    with httpx.Client(timeout=20.0) as client:
        r = client.get(
            f"https://graph.microsoft.com/v1.0/users/{mailbox}/mailFolders/inbox/messages",
            headers=headers,
            params={
                "$filter": "isRead eq false and hasAttachments eq true",
                "$top": str(max_messages),
                "$select": "id,subject,from",
            },
        )
        r.raise_for_status()
        msgs = (r.json() or {}).get("value") or []

        for m in msgs:
            processed_emails += 1
            mid = m.get("id")
            sender = ((m.get("from") or {}).get("emailAddress") or {}).get("address") or ""
            subject = m.get("subject") or ""
            if not sender_allowed(sender, allowed, is_phone=False):
                skipped_senders += 1
                continue
            ar = client.get(
                f"https://graph.microsoft.com/v1.0/users/{mailbox}/messages/{mid}/attachments",
                headers=headers,
            )
            ar.raise_for_status()
            for att in (ar.json() or {}).get("value") or []:
                fname = att.get("name") or ""
                b64 = att.get("contentBytes")
                if not fname or not b64 or Path(fname).suffix.lower() not in ALLOWED_EXT:
                    continue
                try:
                    raw = base64.b64decode(b64, validate=False)
                    res = save_fn(
                        filename=fname,
                        data=raw,
                        source="email",
                        sender=sender[:250],
                        subject=subject[:250],
                        client=default_client,
                        actor=actor,
                    )
                    ingested_files.append(res)
                except Exception as exc:
                    errors.append(f"{fname}: {exc}")
            if mark_read and mid:
                client.patch(
                    f"https://graph.microsoft.com/v1.0/users/{mailbox}/messages/{mid}",
                    headers=headers,
                    json={"isRead": True},
                )

    return {
        "ok": True,
        "protocol": "graph",
        "processed_emails": processed_emails,
        "ingested_count": len(ingested_files),
        "ingested_files": ingested_files,
        "skipped_senders": skipped_senders,
        "errors": errors,
    }


def poll_email_channel(save_fn, actor: str = "channel:email", force: bool = False, max_messages: int = 25) -> dict:
    """Poll configured IMAP or Microsoft Graph mailbox and save valid attachments."""
    cfg_e = merge_channel_patch("email_ingest", None)
    if not cfg_e.get("enabled") and not force:
        return {
            "ok": True,
            "skipped": True,
            "reason": "disabled",
            "processed_emails": 0,
            "ingested_count": 0,
            "ingested_files": [],
        }
    proto = (cfg_e.get("protocol") or "imap").lower()
    if proto == "graph":
        return _poll_graph(cfg_e, save_fn, actor, max_messages)
    return _poll_imap(cfg_e, save_fn, actor, max_messages)


def test_whatsapp_channel(patch: dict | None = None, dashboard_url: str = "https://localhost") -> dict:
    """Validate WhatsApp provider settings and external API credentials where applicable."""
    wa = merge_channel_patch("whatsapp", patch)
    provider = (wa.get("provider") or "meta_cloud").lower()
    secret = (wa.get("webhook_secret") or "").strip()
    token = (wa.get("access_token") or "").strip()
    webhook_url = f"{str(dashboard_url or 'https://localhost').rstrip('/')}/api/webhooks/whatsapp"

    if len(secret) < 8:
        raise ValueError("נדרש סוד Webhook (Webhook Secret) באורך 8 תווים לפחות")

    if provider == "meta_cloud":
        pid = (wa.get("phone_number_id") or "").strip()
        if not pid or not token:
            raise ValueError("עבור Meta Cloud API נדרשים Phone Number ID ו-Access Token")
        with httpx.Client(timeout=10.0) as client:
            r = client.get(
                f"https://graph.facebook.com/v20.0/{pid}",
                params={"fields": "display_phone_number,verified_name"},
                headers={"Authorization": f"Bearer {token}"},
            )
            r.raise_for_status()
            info = r.json() or {}
        name = info.get("verified_name") or info.get("display_phone_number") or pid
        return {
            "ok": True,
            "provider": provider,
            "webhook_url": webhook_url,
            "details": info,
            "message": f"חיבור Meta Cloud API תקין ({name})",
        }

    if provider == "twilio":
        sid = (wa.get("twilio_account_sid") or "").strip()
        if not sid or not token:
            raise ValueError("עבור Twilio נדרשים Account SID ו-Auth Token")
        with httpx.Client(timeout=10.0) as client:
            r = client.get(f"https://api.twilio.com/2010-04-01/Accounts/{sid}.json", auth=(sid, token))
            r.raise_for_status()
            info = r.json() or {}
        return {
            "ok": True,
            "provider": provider,
            "webhook_url": webhook_url,
            "details": {"friendly_name": info.get("friendly_name"), "status": info.get("status")},
            "message": f"חיבור Twilio תקין ({info.get('friendly_name') or sid})",
        }

    if provider == "evolution":
        base = (wa.get("api_base_url") or "").strip().rstrip("/")
        if not base or not token:
            raise ValueError("עבור Evolution API נדרשים כתובת בסיס (API Base URL) ו-API Key")
        _validate_external_url(base, allowed_base=base)
        with httpx.Client(timeout=10.0) as client:
            r = client.get(f"{base}/instance/fetchInstances", headers={"apikey": token})
            r.raise_for_status()
        return {
            "ok": True,
            "provider": provider,
            "webhook_url": webhook_url,
            "message": f"חיבור Evolution API תקין ({base})",
        }

    return {
        "ok": True,
        "provider": "custom_webhook",
        "webhook_url": webhook_url,
        "message": "הגדרות WhatsApp (Webhook מותאם אישית) תקינות ומוכנות לקליטה",
    }


def verify_whatsapp_request(wa_cfg: dict, headers, raw_body: bytes) -> bool:
    """Fail-closed verification using X-Webhook-Secret or Meta X-Hub-Signature-256."""
    secret = (wa_cfg.get("webhook_secret") or "").strip()
    if not secret:
        return False
    hdr_secret = (headers.get("x-webhook-secret") or "").strip()
    if hdr_secret and hmac.compare_digest(hdr_secret, secret):
        return True
    sig = (headers.get("x-hub-signature-256") or "").strip()
    if sig.lower().startswith("sha256="):
        expected = "sha256=" + hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(sig.lower(), expected.lower())
    return False


def _ext_from_mime(mime: str | None) -> str:
    m = str(mime or "").lower()
    if "pdf" in m:
        return ".pdf"
    if "png" in m:
        return ".png"
    if "webp" in m:
        return ".webp"
    return ".jpg"


def _meta_media_download(media_id: str, token: str) -> tuple[bytes, str | None]:
    if not token:
        raise ValueError("חסר Access Token להורדת מדיה מ-Meta Cloud API")
    headers = {"Authorization": f"Bearer {token}"}
    with httpx.Client(timeout=15.0) as client:
        meta = client.get(f"https://graph.facebook.com/v20.0/{media_id}", headers=headers)
        meta.raise_for_status()
        info = meta.json() or {}
    media_url = info.get("url")
    if not media_url:
        raise ValueError("Meta Graph API לא החזיר כתובת מדיה")
    data = _download_media(media_url, headers=headers)
    return data, info.get("mime_type")


def extract_whatsapp_items(wa_cfg: dict, payload: dict) -> list[dict]:
    """Normalize Meta Cloud, Twilio, Evolution, or direct JSON WhatsApp payloads."""
    items: list[dict] = []
    if not isinstance(payload, dict):
        return items

    token = (wa_cfg.get("access_token") or "").strip()
    provider = (wa_cfg.get("provider") or "meta_cloud").lower()
    allowed_base = (wa_cfg.get("api_base_url") or "").strip()
    sid = (wa_cfg.get("twilio_account_sid") or "").strip()

    # 1) Meta Cloud API nested webhook format
    if isinstance(payload.get("entry"), list):
        for entry in payload["entry"]:
            for change in entry.get("changes") or []:
                val = change.get("value") or {}
                for msg in val.get("messages") or []:
                    mtype = msg.get("type")
                    if mtype not in ("document", "image"):
                        continue
                    block = msg.get(mtype) or {}
                    media_id = block.get("id")
                    if not media_id:
                        continue
                    data, mime = _meta_media_download(media_id, token)
                    fname = block.get("filename") or f"whatsapp_{int(time.time())}{_ext_from_mime(block.get('mime_type') or mime)}"
                    items.append({
                        "filename": fname,
                        "data": data,
                        "sender": str(msg.get("from") or ""),
                        "subject": str(block.get("caption") or "WhatsApp"),
                        "client": None,
                    })
        return items

    # 2) Direct JSON / Evolution API / Twilio form webhook
    data_obj = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    sender = str(
        payload.get("sender")
        or payload.get("From")
        or payload.get("from")
        or (data_obj.get("key") or {}).get("remoteJid")
        or ""
    )
    subject = str(payload.get("caption") or payload.get("Body") or payload.get("subject") or "WhatsApp")
    client_override = payload.get("client")
    filename = str(payload.get("filename") or "").strip()
    raw_b64 = str(payload.get("content_base64") or data_obj.get("base64") or "").strip()

    if raw_b64:
        if "," in raw_b64 and raw_b64.lower().startswith("data:"):
            raw_b64 = raw_b64.split(",", 1)[1]
        try:
            raw_bytes = base64.b64decode(raw_b64, validate=False)
        except (ValueError, binascii.Error) as exc:
            raise ValueError(f"תוכן Base64 לא תקין: {exc}") from exc
        if not filename:
            filename = f"whatsapp_{int(time.time())}{_ext_from_mime(payload.get('mime_type'))}"
        items.append({
            "filename": filename,
            "data": raw_bytes,
            "sender": sender,
            "subject": subject,
            "client": client_override,
        })
        return items

    media_url = str(payload.get("media_url") or payload.get("MediaUrl0") or "").strip()
    if media_url:
        headers = {}
        auth = None
        if provider == "twilio" and sid and token:
            auth = (sid, token)
        elif provider == "evolution" and token:
            headers = {"apikey": token}
        elif token:
            headers = {"Authorization": f"Bearer {token}"}
        raw_bytes = _download_media(media_url, headers=headers, auth=auth, allowed_base=allowed_base)
        if not filename:
            filename = f"whatsapp_{int(time.time())}{_ext_from_mime(payload.get('mime_type') or payload.get('MediaContentType0'))}"
        items.append({
            "filename": filename,
            "data": raw_bytes,
            "sender": sender,
            "subject": subject,
            "client": client_override,
        })
    return items
