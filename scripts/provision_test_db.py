"""Provision the dedicated disposable PostgreSQL test database (`viora_test`) and restricted `viora_app` role.

Usage:
    $env:PYTHONPATH = "backend"
    python scripts/provision_test_db.py

Never targets the development database (`viora`). Only operates on `viora_test`.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from dotenv import dotenv_values
from psycopg import sql
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from alembic import command
from alembic.config import Config
from viora.database_roles import grant_application_privileges


def _resolve_admin_url(explicit: str | None) -> str:
    if explicit:
        return explicit
    env_url = os.environ.get("VIORA_TEST_DATABASE_URL")
    if env_url:
        return env_url
    env_file = dotenv_values(REPO_ROOT / ".env")
    pw = os.environ.get("POSTGRES_PASSWORD") or env_file.get("POSTGRES_PASSWORD") or "change-this-local-password"
    return f"postgresql+psycopg://viora:{pw}@127.0.0.1:5432/viora_test"


def main() -> int:
    parser = argparse.ArgumentParser(description="Provision disposable viora_test database and viora_app role.")
    parser.add_argument("--admin-url", default=None, help="Schema-owner PostgreSQL URL targeting viora_test.")
    parser.add_argument(
        "--app-password",
        default=os.environ.get("VIORA_TEST_APP_PASSWORD", "ci-app-password"),
        help="Password for the restricted viora_app role in viora_test.",
    )
    args = parser.parse_args()

    admin_url_str = _resolve_admin_url(args.admin_url)
    admin_url = make_url(admin_url_str)
    if admin_url.database != "viora_test":
        raise SystemExit(
            f"Refusing to provision database {admin_url.database!r}: only 'viora_test' is permitted."
        )

    maintenance_url = admin_url.set(database="postgres")
    maint_engine = create_engine(maintenance_url, isolation_level="AUTOCOMMIT")
    try:
        with maint_engine.connect() as conn:
            exists = conn.execute(
                text("SELECT 1 FROM pg_database WHERE datname = 'viora_test'")
            ).scalar()
            if not exists:
                conn.connection.driver_connection.execute(
                    sql.SQL("CREATE DATABASE {}").format(sql.Identifier("viora_test"))
                )
                print("Created database 'viora_test'.")
            else:
                print("Database 'viora_test' already exists.")
    finally:
        maint_engine.dispose()

    os.environ["MIGRATION_DATABASE_URL"] = admin_url.render_as_string(hide_password=False)
    alembic_cfg = Config(str(REPO_ROOT / "alembic.ini"))
    command.upgrade(alembic_cfg, "head")
    print("Applied Alembic migrations to 'viora_test'.")

    test_engine = create_engine(admin_url)
    try:
        with test_engine.begin() as conn:
            role_exists = conn.execute(
                text("SELECT 1 FROM pg_roles WHERE rolname = 'viora_app'")
            ).scalar()
            if not role_exists:
                conn.execute(
                    text(
                        "CREATE ROLE viora_app LOGIN PASSWORD :pw "
                        "NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION NOINHERIT"
                    ),
                    {"pw": args.app_password},
                )
                print("Created restricted role 'viora_app'.")
            else:
                conn.execute(
                    text("ALTER ROLE viora_app WITH LOGIN PASSWORD :pw"),
                    {"pw": args.app_password},
                )
                print("Updated password for existing role 'viora_app'.")
            conn.execute(text("REVOKE CREATE ON SCHEMA public FROM PUBLIC"))
            grant_application_privileges(conn, "viora_app", "public")
            print("Granted enumerated DML privileges to 'viora_app' on schema 'public'.")
    finally:
        test_engine.dispose()

    app_url = admin_url.set(username="viora_app", password=args.app_password).render_as_string(
        hide_password=False
    )
    print("\nReady. Export these variables before running `pytest -m postgres -v`:")
    print(f"  DATABASE_URL={app_url}")
    print(f"  VIORA_TEST_DATABASE_URL={admin_url.render_as_string(hide_password=False)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
