"""Accounting software connectors factory."""
from .base import AccountingConnector
from .hashavshevet import HashavshevetCloudConnector
from .rivhit import RivhitOnlineConnector
from .simulator import DemoSimulatorConnector


def get_connector(integration_cfg: dict) -> AccountingConnector:
    provider = (integration_cfg or {}).get("provider", "file")
    if provider == "simulator":
        return DemoSimulatorConnector(integration_cfg)
    if provider == "rivhit":
        return RivhitOnlineConnector(integration_cfg)
    if provider == "hashavshevet":
        return HashavshevetCloudConnector(integration_cfg)
    raise ValueError("לא הוגדר חיבור אונליין לתוכנת הנהלת חשבונות (מצב קובץ פעיל)")
