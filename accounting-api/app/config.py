"""Configuration accessors (live PostgreSQL settings + export profiles)."""
from functools import lru_cache
from pathlib import Path

import yaml

from . import settings_store

CONFIG_DIR = Path("/app/config")


def cfg() -> dict:
    return settings_store.get_settings()


@lru_cache
def export_profiles() -> dict:
    with open(CONFIG_DIR / "export_profiles.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)


def _by_date(entries, date_str, key):
    chosen = entries[0][key]
    for e in sorted(entries, key=lambda x: x["from"]):
        if not date_str or e["from"] <= date_str:
            chosen = e[key]
    return chosen


def vat_rate(date_str):
    return _by_date(cfg()["vat"]["rates"], date_str, "rate")


def allocation_threshold(date_str):
    return _by_date(cfg()["allocation"]["thresholds"], date_str, "amount")


def category_name(key):
    c = cfg()["categories"].get(key or "")
    return c["name"] if c else ""


def category_account(key):
    c = cfg()["categories"].get(key or "") or cfg()["categories"]["other"]
    return c["account"]


def doc_type_name(key):
    return cfg()["document_types"].get(key or "", key or "")
