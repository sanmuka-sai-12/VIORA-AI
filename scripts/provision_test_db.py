"""Provision the dedicated disposable PostgreSQL test database (`viora_test`) and restricted `viora_test_app` role.

Usage:
    $env:PYTHONPATH = "backend"
    python scripts/provision_test_db.py

Never targets the development database (`viora`) or cluster-wide dev roles (`viora`, `viora_app`).
"""

from __future__ import annotations

import argparse
import os
import re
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

PROTECTED_ROLES = frozenset({"viora", "viora_app", "postgres"})
ROLE_NAME_RE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


def _resolve_admin_url(explicit: str | None) -> str:
    if explicit:
        return explicit
    env_url = os.environ.get("VIORA_TEST_DATABASE_URL")
    if env_url:
        return env_url
    env_file = dotenv_values(REPO_ROOT / ".env")
    pw = os.environ.get("POSTGRES_PASSWORD") or env_file.get("POSTGRES_PASSWORD") or "change-this-local-password"
    return f"postgresql+psycopg://viora:{pw}@127.0.0.1:5432/viora_test"


def _validate_app_role(app_role: str, admin_username: str | None) -> str:
    if not ROLE_NAME_RE.match(app_role):
        raise SystemExit(
            f"Refusing invalid role name {app_role!r}: must match {ROLE_NAME_RE.pattern}."
        )
    if app_role in PROTECTED_ROLES or (admin_username and app_role == admin_username):
        raise SystemExit(
            f"Refusing to create or modify protected/cluster role {app_role!r}: "
            "use a dedicated test role such as 'viora_test_app'."
        )
    return app_role


def main() -> int:
    parser = argparse.ArgumentParser(description="Provision disposable viora_test database and viora_test_app role.")
    parser.add_argument("--admin-url", default=None, help="Schema-owner PostgreSQL URL targeting viora_test.")
    parser.add_argument(
        "--app-role",
        default=os.environ.get("VIORA_TEST_APP_ROLE", "viora_test_app"),
        help="Dedicated restricted role name for viora_test (default: viora_test_app).",
    )
    parser.add_argument(
        "--app-password",
        default=os.environ.get("VIORA_TEST_APP_PASSWORD", "ci-app-password"),
        help="Password for the restricted test role in viora_test.",
    )
    args = parser.parse_args()

    admin_url_str = _resolve_admin_url(args.admin_url)
    admin_url = make_url(admin_url_str)
    if admin_url.database != "viora_test":
        raise SystemExit(
            f"Refusing to provision database {admin_url.database!r}: only 'viora_test' is permitted."
        )
    app_role = _validate_app_role(args.app_role, admin_url.username)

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
                text("SELECT 1 FROM pg_roles WHERE rolname = :role_name"),
                {"role_name": app_role},
            ).scalar()
            raw_conn = conn.connection.driver_connection
            if not role_exists:
                raw_conn.execute(
                    sql.SQL(
                        "CREATE ROLE {} LOGIN PASSWORD {} "
                        "NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION NOINHERIT"
                    ).format(sql.Identifier(app_role), sql.Literal(args.app_password))
                )
                print(f"Created restricted role {app_role!r}.")
            else:
                raw_conn.execute(
                    sql.SQL("ALTER ROLE {} WITH LOGIN PASSWORD {}").format(
                        sql.Identifier(app_role), sql.Literal(args.app_password)
                    )
                )
                print(f"Updated password for existing test role {app_role!r}.")
            conn.execute(text("REVOKE CREATE ON SCHEMA public FROM PUBLIC"))
            grant_application_privileges(conn, app_role, "public")
            print(f"Granted enumerated DML privileges to {app_role!r} on schema 'public'.")
    finally:
        test_engine.dispose()

    app_url = admin_url.set(username=app_role, password=args.app_password).render_as_string(
        hide_password=False
    )
    print("\nReady. Export these variables before running `pytest -m postgres -v`:")
    print(f"  DATABASE_URL={app_url}")
    print(f"  VIORA_TEST_DATABASE_URL={admin_url.render_as_string(hide_password=False)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
