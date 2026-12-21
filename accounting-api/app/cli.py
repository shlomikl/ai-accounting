"""Management CLI for resetting the demo safely inside accounting-api."""
import argparse
import shutil
from pathlib import Path

from . import db, exporter, filing, llm_rules_store, security, settings_store


def main():
    parser = argparse.ArgumentParser(description="AI Accounting Demo CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)
    rst = sub.add_parser("reset", help="Reset demo data")
    rst.add_argument("--all", action="store_true", help="Also reset users, settings, and synced customers")
    args = parser.parse_args()

    if args.cmd == "reset":
        db.reset_demo_data(reset_all=args.all)
        filing.wipe_processed()
        shutil.rmtree(exporter.EXPORT_ROOT, ignore_errors=True)
        settings_store.invalidate()
        if args.all:
            security.ensure_default_admin()
            settings_store.get_settings()
            llm_rules_store.ensure_default_rules()
        print(f"Reset complete (reset_all={args.all})")


if __name__ == "__main__":
    main()
