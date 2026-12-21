"""Rivhit Online REST API connector (https://api.rivhit.co.il/online/RivhitOnlineAPI.svc)."""
import httpx

from .base import AccountingConnector

RIVHIT_BASE = "https://api.rivhit.co.il/online/RivhitOnlineAPI.svc"


class RivhitOnlineConnector(AccountingConnector):
    provider_id = "rivhit"
    display_name = "רווחית אונליין (Rivhit API)"

    def _token(self) -> str:
        tok = (self.config.get("rivhit_api_token") or "").strip()
        if not tok:
            raise ValueError("חסר API Token של רווחית אונליין בהגדרות")
        return tok

    def _post(self, method: str, payload: dict) -> dict:
        body = {"api_token": self._token(), **payload}
        with httpx.Client(timeout=20.0, verify=True) as c:
            r = c.post(f"{RIVHIT_BASE}/{method}", json=body)
            r.raise_for_status()
            data = r.json()
        if data.get("error_code", 0) != 0:
            raise RuntimeError(data.get("client_message") or data.get("debug_message") or f"Rivhit error {data.get('error_code')}")
        return data

    def test_connection(self) -> dict:
        res = self._post("Customer.List", {"customer_type": 1})
        count = len(((res.get("data") or {}).get("customer_list")) or [])
        return {"ok": True, "provider": self.provider_id, "message": f"חיבור תקין לרווחית אונליין ({count} לקוחות נמצאו)"}

    def fetch_customers(self) -> list[dict]:
        res = self._post("Customer.List", {})
        items = ((res.get("data") or {}).get("customer_list")) or []
        out = []
        for it in items:
            full = f"{it.get('first_name') or ''} {it.get('last_name') or ''}".strip() or f"לקוח {it.get('customer_id')}"
            out.append({
                "external_id": f"RIVHIT-{it.get('customer_id')}",
                "name": full,
                "tax_id": str(it.get("id_number") or "").strip() or None,
                "email": it.get("email"),
                "phone": it.get("phone") or it.get("cellphone"),
                "account_key": str(it.get("customer_id")),
                "aliases": [it.get("last_name")] if it.get("last_name") else [],
            })
        return out

    def import_documents(self, docs: list[dict], journal_builder) -> list[dict]:
        results = []
        for doc in docs:
            f = doc.get("fields") or {}
            lines = journal_builder(doc)
            payload = {
                "reference": f.get("invoice_number") or str(doc["id"]),
                "document_date": f.get("invoice_date"),
                "details": f"{f.get('vendor_name') or ''} {f.get('description') or ''}".strip()[:50],
                "lines": [
                    {"account": acc, "account_name": name, "debit": dr, "credit": cr}
                    for acc, name, dr, cr in lines
                ],
            }
            try:
                res = self._post("Document.New", payload)
                ext_id = str((res.get("data") or {}).get("document_number") or f"RIV-{doc['id']}")
                results.append({"doc_id": doc["id"], "ok": True, "external_doc_id": ext_id, "error": None})
            except Exception as e:  # noqa
                results.append({"doc_id": doc["id"], "ok": False, "external_doc_id": None, "error": str(e)})
        return results
