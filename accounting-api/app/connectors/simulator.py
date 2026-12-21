"""Built-in Demo Simulator for Rivhit / Hashavshevet live demos without external credentials."""
from datetime import datetime

from .base import AccountingConnector

SIM_CUSTOMERS = [
    {"external_id": "CUST-101", "name": "מסעדת הגפן בע\"מ", "tax_id": "510112233",
     "email": "office@hagefen.co.il", "phone": "03-5551001", "account_key": "10101",
     "aliases": ["מסעדת הגפן", "הגפן בעמ", "מסעדת_הגפן"]},
    {"external_id": "CUST-102", "name": "דני כהן – הנדסת חשמל", "tax_id": "055123456",
     "email": "danny@cohen-elec.co.il", "phone": "050-5552002", "account_key": "10102",
     "aliases": ["דני כהן הנדסת חשמל", "דני כהן", "דני_כהן_הנדסת_חשמל"]},
    {"external_id": "CUST-103", "name": "סטודיו נוגה עיצוב", "tax_id": "033445566",
     "email": "noga@studio-noga.co.il", "phone": "052-5553003", "account_key": "10103",
     "aliases": ["סטודיו נוגה", "נוגה עיצוב", "סטודיו_נוגה_עיצוב"]},
    {"external_id": "CUST-104", "name": "אלפא טכנולוגיות בע\"מ", "tax_id": "514001122",
     "email": "ap@alpha-tech.co.il", "phone": "09-7774004", "account_key": "10104",
     "aliases": ["אלפא טכנולוגיות"]},
    {"external_id": "CUST-105", "name": "משרד עו\"ד לוי ושות'", "tax_id": "515223344",
     "email": "accounts@levy-law.co.il", "phone": "03-6665005", "account_key": "10105",
     "aliases": ["עו\"ד לוי", "לוי ושות"]},
]


class DemoSimulatorConnector(AccountingConnector):
    provider_id = "simulator"

    @property
    def display_name(self) -> str:
        target = self.config.get("simulator_target", "rivhit")
        return "סימולטור רווחית (דמו)" if target == "rivhit" else "סימולטור חשבשבת (דמו)"

    def test_connection(self) -> dict:
        return {
            "ok": True,
            "provider": self.provider_id,
            "message": f"חיבור תקין אל {self.display_name} — מצב דמו מקומי מוכן לקליטת לקוחות ופקודות יומן",
        }

    def fetch_customers(self) -> list[dict]:
        return list(SIM_CUSTOMERS)

    def import_documents(self, docs: list[dict], journal_builder) -> list[dict]:
        prefix = "RVH" if self.config.get("simulator_target", "rivhit") == "rivhit" else "HSH"
        ym = datetime.now().strftime("%Y%m")
        results = []
        for idx, doc in enumerate(docs, start=1):
            lines = journal_builder(doc)
            dr = round(sum(l[2] for l in lines), 2)
            cr = round(sum(l[3] for l in lines), 2)
            if abs(dr - cr) > 0.01:
                results.append({"doc_id": doc["id"], "ok": False, "external_doc_id": None,
                                "error": f"פקודה לא מאוזנת (חובה {dr} != זכות {cr})"})
                continue
            voucher = f"{prefix}-{ym}-{doc['id']:04d}"
            results.append({"doc_id": doc["id"], "ok": True, "external_doc_id": voucher, "error": None})
        return results
