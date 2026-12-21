"""Hashavshevet Cloud (WizCloud API) REST connector."""
import httpx

from .base import AccountingConnector


class HashavshevetCloudConnector(AccountingConnector):
    provider_id = "hashavshevet"
    display_name = "חשבשבת בענן (WizCloud API)"

    def _cfg(self) -> tuple[str, str, str]:
        url = (self.config.get("wizcloud_url") or "https://api.wizcloud.co.il").rstrip("/")
        pkey = (self.config.get("wizcloud_private_key") or "").strip()
        dbname = (self.config.get("wizcloud_db_name") or "").strip()
        if not pkey or not dbname:
            raise ValueError("חסרים Private Key או שם מסד נתונים (DB Name) של חשבשבת בענן")
        return url, pkey, dbname

    def _session(self) -> tuple[httpx.Client, str, str]:
        url, pkey, dbname = self._cfg()
        client = httpx.Client(timeout=20.0, verify=True)
        r = client.get(f"{url}/createSession/{pkey}/{dbname}")
        r.raise_for_status()
        data = r.json() if r.headers.get("content-type", "").startswith("application/json") else {"token": r.text.strip()}
        token = data.get("token") or data.get("sessionId") or ""
        return client, url, token

    def test_connection(self) -> dict:
        c, _url, token = self._session()
        c.close()
        return {"ok": True, "provider": self.provider_id,
                "message": f"חיבור תקין לחשבשבת בענן (Session נוצר בהצלחה: {bool(token)})"}

    def fetch_customers(self) -> list[dict]:
        c, url, token = self._session()
        try:
            r = c.get(f"{url}/accounts", headers={"Authorization": f"Bearer {token}"})
            r.raise_for_status()
            items = r.json() if isinstance(r.json(), list) else (r.json().get("accounts") or [])
            out = []
            for it in items:
                key = str(it.get("accountKey") or it.get("key") or "")
                if not key:
                    continue
                out.append({
                    "external_id": f"WIZ-{key}",
                    "name": it.get("fullName") or it.get("name") or key,
                    "tax_id": str(it.get("vatNumber") or it.get("idNumber") or "").strip() or None,
                    "email": it.get("email"),
                    "phone": it.get("phone"),
                    "account_key": key,
                    "aliases": [],
                })
            return out
        finally:
            c.close()

    def import_documents(self, docs: list[dict], journal_builder) -> list[dict]:
        c, url, token = self._session()
        results = []
        try:
            for doc in docs:
                f = doc.get("fields") or {}
                lines = journal_builder(doc)
                payload = {
                    "reference": f.get("invoice_number") or str(doc["id"]),
                    "reference2": f.get("allocation_number") or "",
                    "date": f.get("invoice_date"),
                    "details": f"{f.get('vendor_name') or ''} {f.get('description') or ''}".strip()[:50],
                    "entries": [
                        {"accountKey": acc, "debit": dr, "credit": cr}
                        for acc, _name, dr, cr in lines
                    ],
                }
                try:
                    chk = c.post(f"{url}/chkBatch", json=payload, headers={"Authorization": f"Bearer {token}"})
                    chk.raise_for_status()
                    imp = c.post(f"{url}/jtransApi", json=payload, headers={"Authorization": f"Bearer {token}"})
                    imp.raise_for_status()
                    data = imp.json() if imp.headers.get("content-type", "").startswith("application/json") else {}
                    ext_id = str(data.get("batchNo") or data.get("id") or f"WIZ-{doc['id']}")
                    results.append({"doc_id": doc["id"], "ok": True, "external_doc_id": ext_id, "error": None})
                except Exception as e:  # noqa
                    results.append({"doc_id": doc["id"], "ok": False, "external_doc_id": None, "error": str(e)})
        finally:
            c.close()
        return results
