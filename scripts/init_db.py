#!/usr/bin/env python3
"""Initialize the MySQL database from the command line.

Usage:
    python scripts/init_db.py
    python scripts/init_db.py --reset   # WARNING: drops & recreates all StudyMate tables
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config import get_config
from scripts.db_tools import apply_schema, ensure_admin, reset_database


def main():
    parser = argparse.ArgumentParser(description="Initialize StudyMate MySQL database")
    parser.add_argument("--reset", action="store_true", help="Drop and recreate all StudyMate tables")
    args = parser.parse_args()

    cfg = get_config()
    print(f"Connecting to MySQL at {cfg.DB_HOST}:{cfg.DB_PORT} ...")
    if args.reset:
        print(f"WARNING: Resetting database '{cfg.DB_NAME}' ...")
        try:
            reset_database(cfg.DB_HOST, cfg.DB_PORT, cfg.DB_USER, cfg.DB_PASSWORD, cfg.DB_NAME)
        except Exception as exc:
            print(f"Reset skipped/failed (database may not exist yet): {exc}")

    tables = apply_schema(cfg.DB_HOST, cfg.DB_PORT, cfg.DB_USER, cfg.DB_PASSWORD, cfg.DB_NAME)
    print(f"Applied schema to '{cfg.DB_NAME}' ({len(tables)} tables): {', '.join(tables)}")

    from app import create_app

    app = create_app("development")
    admin_id = ensure_admin(app)
    print(f"Default admin ensured (id={admin_id}, email={app.config['ADMIN_EMAIL']}).")
    print("Done!")


if __name__ == "__main__":
    main()
