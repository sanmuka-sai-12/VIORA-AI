"""Reproducible disposable PostgreSQL setup, seeding, verification, and cleanup for AUTH-3B.2 hosted testing.

Strictly targets the dedicated Docker container `viora-auth3b2-hosted` on `127.0.0.1:55432`
and database `viora_test`. Never targets `viora-ai-db-1`, port `5432`, or database `viora`.
Never modifies `.env` or executes live Supabase API calls.
"""

from __future__ import annotations

import argparse
import os
import secrets
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

from dotenv import dotenv_values
from psycopg import sql
from pydantic import SecretStr
from sqlalchemy import create_engine, delete, select, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import OperationalError

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from alembic import command
from alembic.config import Config
from viora.config import Settings
from viora.database_roles import (
    grant_application_privileges,
    grant_onboarding_verifier_privileges,
)
from viora.db import Database
from viora.identity.models import (
    AccountInvitation,
    ExternalIdentityMapping,
    ManagedActivationSession,
    ManagedInvitationProvision,
    MembershipRecord,
    RoleGrant,
    User,
    VerifiedIdentityAttribute,
)
from viora.identity.schemas import (
    AccountStatus,
    IdentityAttributeKind,
    InstitutionRole,
    MembershipStatus,
)
from viora.identity.supabase import SUPABASE_PROVIDER
from viora.institution.bootstrap import bootstrap_institution
from viora.institution.models import Institution

CONTAINER_NAME = "viora-auth3b2-hosted"
POSTGRES_IMAGE = "postgres:17.12"
HOST_BIND = "127.0.0.1"
HOST_PORT = 55432
DB_NAME = "viora_test"
ADMIN_ROLE = "viora_hosted_admin"
APP_ROLE = "viora_hosted_app"
VERIFIER_ROLE = "viora_hosted_verifier"
HOSTED_LOCAL_ENV_PATH = REPO_ROOT / ".env.hosted.local"
PROTECTED_PORTS = {5432}


def _assert_safe_url(raw_url: str) -> URL:
    url = make_url(raw_url)
    if url.host not in {"127.0.0.1", "localhost"} or url.port in PROTECTED_PORTS:
        raise SystemExit(f"Refusing unsafe database target port/host: {url.host}:{url.port}")
    if url.port != HOST_PORT or url.database != DB_NAME:
        raise SystemExit(
            f"Refusing non-disposable target ({url.host}:{url.port}/{url.database}); "
            f"expected 127.0.0.1:{HOST_PORT}/{DB_NAME}."
        )
    return url


def _write_hosted_local_env(values: dict[str, str]) -> None:
    lines = [
        "# Disposable hosted verification database endpoints (gitignored via .env.*).",
        "# Does NOT store AUTH_SUPABASE_SECRET_KEY or persistent AUTH_PROVIDER.",
    ]
    for key in sorted(values):
        lines.append(f"{key}={values[key]}")
    HOSTED_LOCAL_ENV_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _load_hosted_local_env() -> dict[str, str]:
    if not HOSTED_LOCAL_ENV_PATH.exists():
        raise SystemExit(
            f"Missing {HOSTED_LOCAL_ENV_PATH.name}. Run `python scripts/hosted_onboarding_db.py up` first."
        )
    raw = dotenv_values(HOSTED_LOCAL_ENV_PATH)
    return {k: str(v) for k, v in raw.items() if v is not None}


def _docker_ps_names() -> set[str]:
    res = subprocess.run(
        ["docker", "ps", "-a", "--format", "{{.Names}}"],
        capture_output=True,
        text=True,
        check=True,
    )
    return {line.strip() for line in res.stdout.splitlines() if line.strip()}


def _wait_postgres_ready(admin_url: str, timeout_s: int = 45) -> None:
    engine = create_engine(admin_url)
    deadline = time.monotonic() + timeout_s
    try:
        while time.monotonic() < deadline:
            try:
                with engine.connect() as conn:
                    conn.execute(text("SELECT 1"))
                    return
            except (OperationalError, OSError):
                time.sleep(1.0)
        raise SystemExit("Timed out waiting for viora-auth3b2-hosted PostgreSQL readiness.")
    finally:
        engine.dispose()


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


def _verify_effective_privileges(conn) -> None:
    for role in (APP_ROLE, VERIFIER_ROLE):
        flags = conn.execute(
            text(
                "SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb, rolreplication, rolinherit "
                "FROM pg_roles WHERE rolname = :r"
            ),
            {"r": role},
        ).one()
        assert not any(flags), f"Role {role} has unsafe role flags: {flags}"

    checks = {
        "app_can_insert_invitations": conn.scalar(
            text("SELECT has_table_privilege(:r, 'public.account_invitations', 'INSERT')"),
            {"r": APP_ROLE},
        ),
        "app_can_update_external_user_id": conn.scalar(
            text(
                "SELECT has_column_privilege(:r, 'public.account_invitations', 'external_user_id', 'UPDATE')"
            ),
            {"r": APP_ROLE},
        ),
        "app_can_read_provisions": conn.scalar(
            text(
                "SELECT has_table_privilege(:r, 'public.managed_invitation_provisions', 'SELECT')"
            ),
            {"r": APP_ROLE},
        ),
        "app_can_read_activation_sessions": conn.scalar(
            text(
                "SELECT has_table_privilege(:r, 'public.managed_activation_sessions', 'SELECT')"
            ),
            {"r": APP_ROLE},
        ),
        "app_can_exec_record_prov": conn.scalar(
            text(
                "SELECT has_function_privilege(:r, 'public.record_managed_invitation_provisioning(uuid, text, text, text, text)', 'EXECUTE')"
            ),
            {"r": APP_ROLE},
        ),
        "app_can_exec_finalize": conn.scalar(
            text(
                "SELECT has_function_privilege(:r, 'public.finalize_managed_invitation_activation(uuid, text, text, text, text)', 'EXECUTE')"
            ),
            {"r": APP_ROLE},
        ),
        "verifier_can_select_provisions": conn.scalar(
            text(
                "SELECT has_table_privilege(:r, 'public.managed_invitation_provisions', 'SELECT')"
            ),
            {"r": VERIFIER_ROLE},
        ),
        "verifier_can_write_activation_sessions": conn.scalar(
            text(
                "SELECT has_table_privilege(:r, 'public.managed_activation_sessions', 'INSERT')"
            ),
            {"r": VERIFIER_ROLE},
        ),
        "verifier_can_exec_record_prov": conn.scalar(
            text(
                "SELECT has_function_privilege(:r, 'public.record_managed_invitation_provisioning(uuid, text, text, text, text)', 'EXECUTE')"
            ),
            {"r": VERIFIER_ROLE},
        ),
        "verifier_can_exec_finalize": conn.scalar(
            text(
                "SELECT has_function_privilege(:r, 'public.finalize_managed_invitation_activation(uuid, text, text, text, text)', 'EXECUTE')"
            ),
            {"r": VERIFIER_ROLE},
        ),
        "verifier_cannot_update_invitations": not conn.scalar(
            text("SELECT has_table_privilege(:r, 'public.account_invitations', 'UPDATE')"),
            {"r": VERIFIER_ROLE},
        ),
    }

    failed = [k for k, v in checks.items() if k in {
        "app_can_update_external_user_id",
        "app_can_read_provisions",
        "app_can_read_activation_sessions",
        "app_can_exec_record_prov",
        "app_can_exec_finalize",
    } and v]
    required_true = [k for k in checks if k not in {
        "app_can_update_external_user_id",
        "app_can_read_provisions",
        "app_can_read_activation_sessions",
        "app_can_exec_record_prov",
        "app_can_exec_finalize",
    } and not checks[k]]

    if failed or required_true:
        raise SystemExit(
            f"Role privilege verification failed: unexpected_true={failed}, missing_true={required_true}"
        )


def cmd_up(_args: argparse.Namespace) -> int:
    names = _docker_ps_names()
    if CONTAINER_NAME in names and HOSTED_LOCAL_ENV_PATH.exists():
        env = _load_hosted_local_env()
        migration_url = env["MIGRATION_DATABASE_URL"]
        app_url = env["DATABASE_URL"]
        verifier_url = env["AUTH_ONBOARDING_DATABASE_URL"]
        _assert_safe_url(migration_url)
        admin_pw = make_url(migration_url).password or ""
        app_pw = make_url(app_url).password or ""
        verifier_pw = make_url(verifier_url).password or ""
        subprocess.run(["docker", "start", CONTAINER_NAME], capture_output=True, check=False)
    else:
        if CONTAINER_NAME in names:
            subprocess.run(["docker", "rm", "-f", CONTAINER_NAME], check=True)
        admin_pw = secrets.token_urlsafe(24)
        app_pw = secrets.token_urlsafe(24)
        verifier_pw = secrets.token_urlsafe(24)
        subprocess.run(
            [
                "docker",
                "run",
                "-d",
                "--name",
                CONTAINER_NAME,
                "-e",
                f"POSTGRES_USER={ADMIN_ROLE}",
                "-e",
                f"POSTGRES_PASSWORD={admin_pw}",
                "-e",
                f"POSTGRES_DB={DB_NAME}",
                "-p",
                f"{HOST_BIND}:{HOST_PORT}:5432",
                POSTGRES_IMAGE,
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        migration_url = f"postgresql+psycopg://{ADMIN_ROLE}:{admin_pw}@{HOST_BIND}:{HOST_PORT}/{DB_NAME}"
        app_url = f"postgresql+psycopg://{APP_ROLE}:{app_pw}@{HOST_BIND}:{HOST_PORT}/{DB_NAME}"
        verifier_url = f"postgresql+psycopg://{VERIFIER_ROLE}:{verifier_pw}@{HOST_BIND}:{HOST_PORT}/{DB_NAME}"
        _write_hosted_local_env(
            {
                "HOSTED_PG_CONTAINER": CONTAINER_NAME,
                "HOSTED_PG_PORT": str(HOST_PORT),
                "HOSTED_PG_DB": DB_NAME,
                "MIGRATION_DATABASE_URL": migration_url,
                "DATABASE_URL": app_url,
                "AUTH_ONBOARDING_DATABASE_URL": verifier_url,
            }
        )

    _wait_postgres_ready(migration_url)
    os.environ["MIGRATION_DATABASE_URL"] = migration_url
    alembic_cfg = Config(str(REPO_ROOT / "alembic.ini"))
    command.upgrade(alembic_cfg, "head")
    command.check(alembic_cfg)

    admin_engine = create_engine(migration_url)
    try:
        with admin_engine.begin() as conn:
            _create_or_update_restricted_role(conn, APP_ROLE, app_pw)
            _create_or_update_restricted_role(conn, VERIFIER_ROLE, verifier_pw)
            conn.execute(text("REVOKE CREATE ON SCHEMA public FROM PUBLIC"))
            grant_application_privileges(conn, APP_ROLE, "public")
            grant_onboarding_verifier_privileges(conn, VERIFIER_ROLE, "public")
            _verify_effective_privileges(conn)
            rev = conn.scalar(text("SELECT version_num FROM alembic_version"))
    finally:
        admin_engine.dispose()

    print(f"Container ready: {CONTAINER_NAME} ({HOST_BIND}:{HOST_PORT}/{DB_NAME})")
    print(f"Alembic revision: {rev}")
    print(f"Restricted roles verified: {APP_ROLE}, {VERIFIER_ROLE}")
    print(f"Disposable endpoint config written to: {HOSTED_LOCAL_ENV_PATH.name} (gitignored, no Supabase secrets)")
    return 0


def cmd_seed_owner(args: argparse.Namespace) -> int:
    env = _load_hosted_local_env()
    admin_url = env["MIGRATION_DATABASE_URL"]
    _assert_safe_url(admin_url)

    dotenv = dotenv_values(REPO_ROOT / ".env")
    supabase_url = (
        args.supabase_url
        or os.environ.get("AUTH_SUPABASE_URL")
        or str(dotenv.get("AUTH_SUPABASE_URL") or "")
    ).strip().rstrip("/")
    if not supabase_url:
        raise SystemExit("Missing AUTH_SUPABASE_URL (pass --supabase-url or set in .env).")
    issuer = f"{supabase_url}/auth/v1"

    owner_email = (
        args.owner_email
        or os.environ.get("VIORA_HOSTED_OWNER_EMAIL")
        or str(dotenv.get("AUTH3A_TEST_EMAIL") or "")
    ).strip().lower()
    owner_uid = (
        args.owner_uid
        or os.environ.get("VIORA_HOSTED_OWNER_UID")
        or str(dotenv.get("AUTH3A_TEST_UID") or "")
    ).strip()
    if not owner_email or not owner_uid:
        raise SystemExit(
            "Provide --owner-email and --owner-uid (or set AUTH3A_TEST_EMAIL / AUTH3A_TEST_UID in .env)."
        )
    UUID(owner_uid)  # validate UUID syntax

    db = Database(Settings(database_url=SecretStr(admin_url)))
    try:
        with db.sessions.begin() as session:
            existing_uid = session.scalar(
                select(ExternalIdentityMapping.user_id).where(
                    ExternalIdentityMapping.provider == SUPABASE_PROVIDER,
                    ExternalIdentityMapping.issuer == issuer,
                    ExternalIdentityMapping.external_subject == owner_uid,
                )
            )
            existing_email_uid = session.scalar(
                select(VerifiedIdentityAttribute.user_id).where(
                    VerifiedIdentityAttribute.kind == IdentityAttributeKind.email.value,
                    VerifiedIdentityAttribute.normalized_value == owner_email,
                )
            )
            if existing_uid is not None:
                if existing_email_uid is not None and existing_email_uid != existing_uid:
                    raise SystemExit(
                        f"Email {owner_email!r} is already bound to a different user_id ({existing_email_uid})."
                    )
                user_id = existing_uid
                if existing_email_uid is None:
                    session.add(
                        VerifiedIdentityAttribute(
                            user_id=user_id,
                            kind=IdentityAttributeKind.email.value,
                            normalized_value=owner_email,
                            verified_at=datetime.now(UTC),
                        )
                    )
                user = session.get(User, user_id)
                if user is not None and user.status != AccountStatus.active:
                    user.status = AccountStatus.active
            elif existing_email_uid is not None:
                other_sub = session.scalar(
                    select(ExternalIdentityMapping.external_subject).where(
                        ExternalIdentityMapping.provider == SUPABASE_PROVIDER,
                        ExternalIdentityMapping.issuer == issuer,
                        ExternalIdentityMapping.user_id == existing_email_uid,
                    )
                )
                if other_sub is not None and other_sub != owner_uid:
                    raise SystemExit(
                        f"Email {owner_email!r} is already mapped to a different external subject."
                    )
                user_id = existing_email_uid
                session.add(
                    ExternalIdentityMapping(
                        provider=SUPABASE_PROVIDER,
                        issuer=issuer,
                        external_subject=owner_uid,
                        user_id=user_id,
                    )
                )
            else:
                user_id = uuid4()
                session.add(
                    User(
                        user_id=user_id,
                        display_name=args.owner_name,
                        status=AccountStatus.active,
                    )
                )
                session.flush()
                session.add(
                    VerifiedIdentityAttribute(
                        user_id=user_id,
                        kind=IdentityAttributeKind.email.value,
                        normalized_value=owner_email,
                        verified_at=datetime.now(UTC),
                    )
                )
                session.add(
                    ExternalIdentityMapping(
                        provider=SUPABASE_PROVIDER,
                        issuer=issuer,
                        external_subject=owner_uid,
                        user_id=user_id,
                    )
                )

            existing_inst = session.scalar(
                select(Institution).where(Institution.name == args.institution_name)
            )
            if existing_inst is not None:
                primary_tenant = existing_inst.tenant_id
            else:
                primary_tenant = None

            isolated_inst = session.scalar(
                select(Institution).where(Institution.name == args.isolated_institution_name)
            )
            isolated_tenant = isolated_inst.tenant_id if isolated_inst is not None else None

        if primary_tenant is None:
            primary_tenant = bootstrap_institution(
                db.sessions,
                name=args.institution_name,
                owner_user_id=user_id,
            ).tenant_id
        else:
            with db.sessions.begin() as session:
                session.execute(
                    text("SELECT set_config('viora.tenant_id', :t, true)"),
                    {"t": str(primary_tenant)},
                )
                if (
                    session.scalar(
                        select(MembershipRecord).where(
                            MembershipRecord.tenant_id == primary_tenant,
                            MembershipRecord.user_id == user_id,
                        )
                    )
                    is None
                ):
                    session.add(
                        MembershipRecord(
                            tenant_id=primary_tenant,
                            user_id=user_id,
                            status=MembershipStatus.active,
                            consent_required=False,
                        )
                    )
                    session.add(
                        RoleGrant(
                            tenant_id=primary_tenant,
                            user_id=user_id,
                            role=InstitutionRole.institution_owner,
                        )
                    )

        if isolated_tenant is None:
            isolated_tenant = uuid4()
            with db.sessions.begin() as session:
                session.execute(
                    text("SELECT set_config('viora.tenant_id', :t, true)"),
                    {"t": str(isolated_tenant)},
                )
                session.add(Institution(tenant_id=isolated_tenant, name=args.isolated_institution_name, active=True))
    finally:
        db.close()

    print(f"Primary tenant ID : {primary_tenant}")
    print(f"Isolated tenant ID: {isolated_tenant}")
    print(f"Mapped owner user : {user_id} ({owner_email} -> {owner_uid})")
    return 0


def cmd_verify_db(args: argparse.Namespace) -> int:
    env = _load_hosted_local_env()
    admin_url = env["MIGRATION_DATABASE_URL"]
    _assert_safe_url(admin_url)

    engine = create_engine(admin_url)
    try:
        with engine.connect() as conn:
            inv = conn.execute(
                text(
                    "SELECT invitation_id, invited_email, status, intended_role, external_user_id, "
                    "accepted_at, activated_at, revoked_at, failure_code "
                    "FROM account_invitations "
                    "WHERE invited_tenant_id = :t AND (:email = '' OR invited_email = :email) "
                    "ORDER BY created_at DESC LIMIT 5"
                ),
                {"t": UUID(args.tenant_id), "email": (args.student_email or "").strip().lower()},
            ).mappings().all()
            if not inv:
                print("No invitations found matching filter.")
                return 1
            for row in inv:
                prov_count = conn.scalar(
                    text(
                        "SELECT count(*) FROM managed_invitation_provisions WHERE invitation_id = :iid"
                    ),
                    {"iid": row["invitation_id"]},
                )
                residual_tokens = conn.scalar(
                    text(
                        "SELECT count(*) FROM managed_activation_sessions "
                        "WHERE invitation_id = :iid AND encrypted_token IS NOT NULL"
                    ),
                    {"iid": row["invitation_id"]},
                )
                ext_count = conn.scalar(
                    text(
                        "SELECT count(*) FROM external_identities WHERE external_subject = :sub"
                    ),
                    {"sub": row["external_user_id"]},
                ) if row["external_user_id"] else 0
                print(
                    f"invitation_id={row['invitation_id']} email={row['invited_email']} "
                    f"status={row['status']} role={row['intended_role']} "
                    f"accepted={row['accepted_at'] is not None} prov_records={prov_count} "
                    f"ext_mappings={ext_count} residual_encrypted_tokens={residual_tokens} "
                    f"failure_code={row['failure_code']}"
                )
    finally:
        engine.dispose()
    return 0


def cmd_cleanup(args: argparse.Namespace) -> int:
    if args.destroy_container:
        if HOSTED_LOCAL_ENV_PATH.exists():
            env = _load_hosted_local_env()
            _assert_safe_url(env["MIGRATION_DATABASE_URL"])
        subprocess.run(["docker", "rm", "-f", CONTAINER_NAME], capture_output=True, check=False)
        if HOSTED_LOCAL_ENV_PATH.exists():
            HOSTED_LOCAL_ENV_PATH.unlink()
        print(f"Destroyed disposable container {CONTAINER_NAME} and removed {HOSTED_LOCAL_ENV_PATH.name}.")
        return 0

    env = _load_hosted_local_env()
    admin_url = env["MIGRATION_DATABASE_URL"]
    _assert_safe_url(admin_url)

    engine = create_engine(admin_url)
    try:
        with engine.begin() as conn:
            if args.student_email:
                target_email = args.student_email.strip().lower()
                uid = conn.scalar(
                    select(VerifiedIdentityAttribute.user_id).where(
                        VerifiedIdentityAttribute.kind == "email",
                        VerifiedIdentityAttribute.normalized_value == target_email,
                    )
                )
                inv_rows = conn.execute(
                    text(
                        "SELECT invitation_id, user_id, external_user_id FROM account_invitations "
                        "WHERE invited_email = :em"
                    ),
                    {"em": target_email},
                ).all()
                is_owner = conn.scalar(
                    text(
                        "SELECT EXISTS (SELECT 1 FROM role_grants rg "
                        "JOIN verified_identity_attributes via ON via.user_id = rg.user_id "
                        "WHERE via.kind = 'email' AND via.normalized_value = :em "
                        "AND rg.role = 'institution_owner')"
                    ),
                    {"em": target_email},
                )
                if is_owner:
                    raise SystemExit(
                        f"Refusing to remove owner identity {target_email!r} during student cleanup."
                    )
                for iid, inv_uid, _ in inv_rows:
                    conn.execute(
                        delete(ManagedActivationSession).where(
                            ManagedActivationSession.invitation_id == iid
                        )
                    )
                    conn.execute(
                        delete(ManagedInvitationProvision).where(
                            ManagedInvitationProvision.invitation_id == iid
                        )
                    )
                    conn.execute(
                        delete(AccountInvitation).where(
                            AccountInvitation.invitation_id == iid
                        )
                    )
                    target_uid = uid or inv_uid
                    conn.execute(
                        text("DELETE FROM external_identities WHERE user_id = :u"),
                        {"u": target_uid},
                    )
                    conn.execute(
                        text("DELETE FROM role_grants WHERE user_id = :u"),
                        {"u": target_uid},
                    )
                    conn.execute(
                        text("DELETE FROM memberships WHERE user_id = :u"),
                        {"u": target_uid},
                    )
                    conn.execute(
                        text("DELETE FROM users WHERE user_id = :u"),
                        {"u": target_uid},
                    )
                print(f"Cleaned disposable test DB rows for invited email {target_email}.")
            else:
                print("Specify --student-email <email> or --destroy-container for cleanup.")
    finally:
        engine.dispose()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Disposable Postgres manager for AUTH-3B.2 hosted testing.")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("up", help="Start viora-auth3b2-hosted, migrate to head, provision & verify roles.")

    seed_p = sub.add_parser("seed-owner", help="Seed synthetic test institutions and map existing owner.")
    seed_p.add_argument("--owner-email", default=None)
    seed_p.add_argument("--owner-uid", default=None)
    seed_p.add_argument("--owner-name", default="Hosted Verification Owner")
    seed_p.add_argument("--institution-name", default="Hosted Verification College")
    seed_p.add_argument("--isolated-institution-name", default="Isolated Peer College")
    seed_p.add_argument("--supabase-url", default=None)

    ver_p = sub.add_parser("verify-db", help="Inspect sanitized onboarding DB state for a tenant.")
    ver_p.add_argument("--tenant-id", required=True)
    ver_p.add_argument("--student-email", default="")

    cln_p = sub.add_parser("cleanup", help="Remove test-owned DB records or destroy disposable container.")
    cln_p.add_argument("--student-email", default=None)
    cln_p.add_argument("--destroy-container", action="store_true")

    args = parser.parse_args()
    if args.command == "up":
        return cmd_up(args)
    if args.command == "seed-owner":
        return cmd_seed_owner(args)
    if args.command == "verify-db":
        return cmd_verify_db(args)
    if args.command == "cleanup":
        return cmd_cleanup(args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
