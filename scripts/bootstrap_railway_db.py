"""Idempotent Railway PostgreSQL migration and restricted-role bootstrap script.

Normalizes Railway's default `postgres://` or `postgresql://` admin URL to
`postgresql+psycopg://`, runs Alembic migrations through `head`, creates or
updates two unprivileged login roles (`viora_app` and `viora_verifier`), applies
VIORA's explicit least-privilege grants, and verifies the exact RLS invariants
checked by `require_application_role()` at application startup.

Usage (from repository root):
    python scripts/bootstrap_railway_db.py --print-env
    # Reads RAILWAY_ADMIN_DATABASE_URL (or MIGRATION_DATABASE_URL) from env,
    # or prompts securely without echoing.

Optional env vars for deterministic password reuse across re-runs:
    VIORA_APP_DB_PASSWORD
    VIORA_VERIFIER_DB_PASSWORD
"""

from __future__ import annotations

import argparse
import getpass
import os
import re
import secrets
import sys
from pathlib import Path

from psycopg import sql
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from alembic import command
from alembic.config import Config
from viora.database_roles import (
    grant_application_privileges,
    grant_onboarding_verifier_privileges,
)

_ROLE_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{2,48}$")


def normalize_psycopg_url(raw_url: str) -> URL:
    """Convert postgres:// or postgresql:// URLs to SQLAlchemy postgresql+psycopg://."""
    cleaned = raw_url.strip()
    if not cleaned:
        raise ValueError("Database URL must not be empty.")
    try:
        parsed = make_url(cleaned)
    except ArgumentError:
        raise ValueError("Invalid database URL syntax.") from None

    if parsed.drivername in {"postgres", "postgresql"}:
        parsed = parsed.set(drivername="postgresql+psycopg")
    if parsed.drivername != "postgresql+psycopg" or not parsed.database:
        raise ValueError(
            "Expected a PostgreSQL URL (postgres://, postgresql://, or postgresql+psycopg://)."
        )
    if not parsed.host:
        raise ValueError("Database URL must include a host.")
    return parsed


def validate_role_name(name: str) -> str:
    cleaned = name.strip()
    if not _ROLE_NAME_RE.fullmatch(cleaned):
        raise ValueError(
            f"Invalid PostgreSQL role name {name!r}: use lowercase letters, digits, and underscores (3-49 chars)."
        )
    return cleaned


def build_role_url(admin_url: URL, role_name: str, password: str) -> str:
    return admin_url.set(username=role_name, password=password).render_as_string(
        hide_password=False
    )


def _create_or_update_restricted_role(conn, role_name: str, password: str) -> None:
    exists = conn.execute(
        text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": role_name}
    ).scalar()
    raw = conn.connection.driver_connection
    if not exists:
        raw.execute(
            sql.SQL(
                "CREATE ROLE {} LOGIN PASSWORD {} "
                "NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION NOINHERIT"
            ).format(sql.Identifier(role_name), sql.Literal(password))
        )
    else:
        raw.execute(
            sql.SQL(
                "ALTER ROLE {} WITH LOGIN PASSWORD {} "
                "NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION NOINHERIT"
            ).format(sql.Identifier(role_name), sql.Literal(password))
        )
    raw.execute(
        sql.SQL("REVOKE CREATE ON SCHEMA public FROM {}").format(
            sql.Identifier(role_name)
        )
    )


def _verify_privileges(conn, app_role: str, verifier_role: str) -> None:
    for role in (app_role, verifier_role):
        flags = conn.execute(
            text(
                "SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb, rolreplication, rolinherit "
                "FROM pg_roles WHERE rolname = :r"
            ),
            {"r": role},
        ).one()
        if any(flags):
            raise RuntimeError(f"Role {role!r} has unsafe PostgreSQL role flags: {flags}")

    unsafe_app = conn.scalar(
        text(
            """
            SELECT EXISTS (
                SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')
                AND (
                    pg_has_role(:r, c.relowner, 'MEMBER')
                    OR has_table_privilege(:r, c.oid, 'TRUNCATE')
                    OR has_table_privilege(:r, c.oid, 'TRIGGER')
                )
            ) OR has_schema_privilege(:r, 'public', 'CREATE')
            OR EXISTS (
                SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = 'tenant_id' AND NOT a.attisdropped
                WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')
                AND (NOT c.relrowsecurity OR NOT c.relforcerowsecurity)
            )
            """
        ),
        {"r": app_role},
    )
    if unsafe_app is not False:
        raise RuntimeError(
            f"Role {app_role!r} failed require_application_role() RLS/ownership checks."
        )

    app_insert_users = conn.scalar(
        text("SELECT has_table_privilege(:r, 'public.users', 'INSERT')"),
        {"r": app_role},
    )
    app_exec_finalize = conn.scalar(
        text(
            "SELECT has_function_privilege("
            ":r, 'public.finalize_managed_invitation_activation(uuid, text, text, text, text)', 'EXECUTE')"
        ),
        {"r": app_role},
    )
    verifier_select_provisions = conn.scalar(
        text(
            "SELECT has_table_privilege(:r, 'public.managed_invitation_provisions', 'SELECT')"
        ),
        {"r": verifier_role},
    )
    verifier_exec_finalize = conn.scalar(
        text(
            "SELECT has_function_privilege("
            ":r, 'public.finalize_managed_invitation_activation(uuid, text, text, text, text)', 'EXECUTE')"
        ),
        {"r": verifier_role},
    )
    if not app_insert_users:
        raise RuntimeError(f"Role {app_role!r} is missing INSERT on public.users.")
    if app_exec_finalize:
        raise RuntimeError(
            f"Role {app_role!r} must not execute finalize_managed_invitation_activation."
        )
    if not verifier_select_provisions or not verifier_exec_finalize:
        raise RuntimeError(
            f"Role {verifier_role!r} is missing required onboarding verifier grants."
        )


def _run_migrations(admin_psycopg_url: str) -> None:
    os.environ["MIGRATION_DATABASE_URL"] = admin_psycopg_url
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    command.upgrade(cfg, "head")
    command.check(cfg)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Migrate Railway PostgreSQL and provision restricted VIORA runtime roles."
    )
    parser.add_argument(
        "--admin-url",
        default=None,
        help="Railway Postgres admin URL (prefer RAILWAY_ADMIN_DATABASE_URL env var or prompt to avoid shell history).",
    )
    parser.add_argument("--app-role", default="viora_app")
    parser.add_argument("--verifier-role", default="viora_verifier")
    parser.add_argument(
        "--print-env",
        action="store_true",
        help="Print Railway DATABASE_URL and AUTH_ONBOARDING_DATABASE_URL values after verification.",
    )
    parser.add_argument(
        "--skip-migrations",
        action="store_true",
        help="Skip `alembic upgrade head` (only re-apply and verify role privileges).",
    )
    args = parser.parse_args(argv)

    app_role = validate_role_name(args.app_role)
    verifier_role = validate_role_name(args.verifier_role)
    if app_role == verifier_role:
        raise SystemExit("app-role and verifier-role must be distinct roles.")

    raw_admin = (
        args.admin_url
        or os.environ.get("RAILWAY_ADMIN_DATABASE_URL")
        or os.environ.get("MIGRATION_DATABASE_URL")
        or getpass.getpass("Railway Postgres admin URL (hidden): ")
    )
    admin_url = normalize_psycopg_url(raw_admin)
    if admin_url.username in {app_role, verifier_role}:
        raise SystemExit(
            "Admin URL must use the Railway owner/postgres user, not a restricted runtime role."
        )

    admin_psycopg_str = admin_url.render_as_string(hide_password=False)
    app_pw = os.environ.get("VIORA_APP_DB_PASSWORD") or secrets.token_urlsafe(24)
    verifier_pw = os.environ.get("VIORA_VERIFIER_DB_PASSWORD") or secrets.token_urlsafe(
        24
    )

    if not args.skip_migrations:
        print("Running Alembic migrations to head...")
        _run_migrations(admin_psycopg_str)
        print("Migrations applied and verified.")

    engine = create_engine(admin_psycopg_str, connect_args={"connect_timeout": 15})
    try:
        with engine.begin() as conn:
            _create_or_update_restricted_role(conn, app_role, app_pw)
            _create_or_update_restricted_role(conn, verifier_role, verifier_pw)
            grant_application_privileges(conn, app_role, schema="public")
            grant_onboarding_verifier_privileges(conn, verifier_role, schema="public")
            _verify_privileges(conn, app_role, verifier_role)
    finally:
        engine.dispose()

    print(
        f"Provisioned and verified restricted roles: app={app_role!r}, verifier={verifier_role!r}."
    )
    if args.print_env:
        print("\nSet these variables on your Railway backend service:")
        print(f"DATABASE_URL={build_role_url(admin_url, app_role, app_pw)}")
        print(
            f"AUTH_ONBOARDING_DATABASE_URL={build_role_url(admin_url, verifier_role, verifier_pw)}"
        )
        print("\nNote: for internal Railway networking, replace the public host:port")
        print("with your Postgres service's internal host (postgres.railway.internal:5432).")
    else:
        print("Re-run with --print-env to display the generated restricted URLs once.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
