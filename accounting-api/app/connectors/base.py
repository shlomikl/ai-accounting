"""Base interface for accounting software connectors."""
from abc import ABC, abstractmethod


class AccountingConnector(ABC):
    provider_id: str = ""
    display_name: str = ""

    def __init__(self, config: dict):
        self.config = config or {}

    @abstractmethod
    def test_connection(self) -> dict:
        """Return {'ok': bool, 'message': str, ...}."""

    @abstractmethod
    def fetch_customers(self) -> list[dict]:
        """Return list of {'external_id', 'name', 'tax_id', 'email', 'phone', 'account_key', 'aliases'}."""

    @abstractmethod
    def import_documents(self, docs: list[dict], journal_builder) -> list[dict]:
        """Return list of {'doc_id', 'ok': bool, 'external_doc_id': str|None, 'error': str|None}."""
