"""Dedicated PostgreSQL setup and idempotent college demonstration provisioning.

Strictly targets Docker container `viora-demo-db` on `127.0.0.1:56432` and
database `viora_demo`. Never targets ports 5432 or 55432 or databases `viora`
or `viora_test`. Never modifies persistent `.env` or touches hosted Supabase.
"""

from __future__ import annotations

import argparse
import base64
import getpass
import json
import os
import secrets
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import UUID, uuid4

from dotenv import dotenv_values
from psycopg import sql
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from sqlalchemy import create_engine, func, select, text, update
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import OperationalError

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from alembic import command
from alembic.config import Config
from viora.authorization.public import bind_tenant
from viora.config import Settings
from viora.database_roles import (
    grant_application_privileges,
    grant_onboarding_verifier_privileges,
)
from viora.db import Database
from viora.identity.auth import MAX_PASSWORD_LENGTH, MIN_PASSWORD_LENGTH, Passwords
from viora.identity.models import (
    AuthSession,
    MembershipRecord,
    PasswordCredential,
    RoleGrant,
    User,
    VerifiedIdentityAttribute,
)
from viora.identity.provision import provision_account, verify_invited_email
from viora.identity.schemas import (
    AccountStatus,
    IdentityAttributeKind,
    InstitutionRole,
    MembershipStatus,
)
from viora.institution.bootstrap import bootstrap_institution
from viora.institution.models import (
    AcademicYear,
    Campus,
    ClassCoordinator,
    Department,
    DepartmentHead,
    Institution,
    Programme,
    Section,
    Semester,
    StudentEnrolment,
    StudentProfile,
    Subject,
    SubjectOffering,
    TeacherAssignment,
)
from viora.institution.repository import SqlAcademicRepository
from viora.institution.schemas import FacultyProfileUpdate, StudentProfileUpdate

CONTAINER_NAME = "viora-demo-db"
POSTGRES_IMAGE = "postgres:17.12"
HOST_BIND = "127.0.0.1"
HOST_PORT = 56432
DB_NAME = "viora_demo"
ADMIN_ROLE = "viora_demo_admin"
APP_ROLE = "viora_demo_app"
VERIFIER_ROLE = "viora_demo_verifier"
DEMO_LOCAL_ENV_PATH = REPO_ROOT / ".env.demo.local"
DEFAULT_CREDENTIALS_PATH = REPO_ROOT / ".env.demo.credentials.local"
PROTECTED_PORTS = {5432, 55432}
PROTECTED_DATABASES = {"viora", "viora_test"}


class ManifestInstitution(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=200)


class ManifestPerson(BaseModel):
    model_config = ConfigDict(extra="forbid")
    display_name: str = Field(min_length=1, max_length=200)
    email: str = Field(min_length=3, max_length=320)

    @field_validator("email")
    @classmethod
    def _normalize_email(cls, v: str) -> str:
        cleaned = v.strip().lower()
        if "@" not in cleaned:
            raise ValueError("Manifest email must include '@'")
        return cleaned


class ManifestDepartment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=200)
    hod: ManifestPerson | None = None


class ManifestProgramme(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=200)
    department: str | None = None


class ManifestSemester(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=200)
    programme: str | None = None
    sections: list[str] = Field(default_factory=list)


class ManifestAcademicYear(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=200)
    semesters: list[ManifestSemester] = Field(default_factory=list)


class ManifestOfferingPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    academic_year: str = Field(min_length=1, max_length=200)
    semester: str = Field(min_length=1, max_length=200)
    programme: str | None = None
    sections: list[str] = Field(default_factory=list)


class ManifestSubject(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=200)
    department: str | None = None
    offerings: list[ManifestOfferingPlan] = Field(default_factory=list)


class ManifestSectionAssignment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subject: str = Field(min_length=1, max_length=200)
    section: str = Field(min_length=1, max_length=200)
    semester: str | None = None
    academic_year: str | None = None


class ManifestFaculty(ManifestPerson):
    model_config = ConfigDict(extra="forbid")
    role: Literal["subject_teacher", "class_coordinator", "department_head"] = (
        "subject_teacher"
    )
    department: str | None = None
    subject_expertise: str | None = None
    section_offerings: list[ManifestSectionAssignment] = Field(default_factory=list)


class DemoManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    institution: ManifestInstitution
    campus_name: str | None = None
    owner: ManifestPerson
    departments: list[ManifestDepartment] = Field(default_factory=list)
    programmes: list[ManifestProgramme] = Field(default_factory=list)
    academic_years: list[ManifestAcademicYear] = Field(default_factory=list)
    subjects: list[ManifestSubject] = Field(default_factory=list)
    faculty: list[ManifestFaculty] = Field(default_factory=list)
    students: list[dict[str, Any]] = Field(default_factory=list)

    @field_validator("students")
    @classmethod
    def _forbid_persistent_students(
        cls, value: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        if value:
            raise ValueError(
                "Manifest must not declare persistent students in DEMO-1."
            )
        return value


def _norm(value: str) -> str:
    return value.strip().lower()


def _assert_safe_url(raw_url: str) -> URL:
    url = make_url(raw_url)
    if url.host not in {"127.0.0.1", "localhost"}:
        raise SystemExit(f"Refusing non-loopback database target: {url.host}")
    if url.port in PROTECTED_PORTS or url.database in PROTECTED_DATABASES:
        raise SystemExit(
            f"Refusing protected database target ({url.host}:{url.port}/{url.database})."
        )
    if url.port != HOST_PORT or url.database != DB_NAME:
        raise SystemExit(
            f"Refusing non-demonstration target ({url.host}:{url.port}/{url.database}); "
            f"expected 127.0.0.1:{HOST_PORT}/{DB_NAME}."
        )
    return url


def _write_demo_local_env(values: dict[str, str]) -> None:
    lines = [
        "# Demonstration PostgreSQL endpoints (gitignored via .env.*).",
        "# Never targets ports 5432 or 55432, and always runs AUTH_PROVIDER=local.",
    ]
    for key in sorted(values):
        lines.append(f"{key}={values[key]}")
    DEMO_LOCAL_ENV_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _load_demo_local_env() -> dict[str, str]:
    if not DEMO_LOCAL_ENV_PATH.exists():
        raise SystemExit(
            f"Missing {DEMO_LOCAL_ENV_PATH.name}. Run `python scripts/provision_college_demo.py db-up` first."
        )
    raw = dotenv_values(DEMO_LOCAL_ENV_PATH)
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
        raise SystemExit(
            f"Timed out waiting for {CONTAINER_NAME} PostgreSQL readiness."
        )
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

    app_insert_users = conn.scalar(
        text("SELECT has_table_privilege(:r, 'public.users', 'INSERT')"),
        {"r": APP_ROLE},
    )
    app_exec_finalize = conn.scalar(
        text(
            "SELECT has_function_privilege(:r, 'public.finalize_managed_invitation_activation(uuid, text, text, text, text)', 'EXECUTE')"
        ),
        {"r": APP_ROLE},
    )
    verifier_select_provisions = conn.scalar(
        text(
            "SELECT has_table_privilege(:r, 'public.managed_invitation_provisions', 'SELECT')"
        ),
        {"r": VERIFIER_ROLE},
    )
    verifier_exec_finalize = conn.scalar(
        text(
            "SELECT has_function_privilege(:r, 'public.finalize_managed_invitation_activation(uuid, text, text, text, text)', 'EXECUTE')"
        ),
        {"r": VERIFIER_ROLE},
    )
    assert app_insert_users
    assert not app_exec_finalize
    assert verifier_select_provisions
    assert verifier_exec_finalize


def _run_migrations(migration_url: str) -> None:
    os.environ["MIGRATION_DATABASE_URL"] = migration_url
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    command.upgrade(cfg, "head")
    command.check(cfg)


def _database_from_url(raw_url: str) -> Database:
    url = _assert_safe_url(raw_url)
    settings = Settings(database_url=SecretStr(url.render_as_string(hide_password=False)))
    return Database(settings)


def cmd_db_up(_args: argparse.Namespace) -> int:
    names = _docker_ps_names()
    if CONTAINER_NAME in names and DEMO_LOCAL_ENV_PATH.exists():
        env = _load_demo_local_env()
        migration_url = env["MIGRATION_DATABASE_URL"]
        app_url = env["DATABASE_URL"]
        verifier_url = env["AUTH_ONBOARDING_DATABASE_URL"]
        signing_key = env.get("AUTH_SIGNING_KEY") or base64.b64encode(
            secrets.token_bytes(32)
        ).decode("ascii")
        _assert_safe_url(migration_url)
        admin_pw = make_url(migration_url).password or ""
        app_pw = make_url(app_url).password or ""
        verifier_pw = make_url(verifier_url).password or ""
        subprocess.run(
            ["docker", "start", CONTAINER_NAME], capture_output=True, check=False
        )
    else:
        if CONTAINER_NAME in names:
            subprocess.run(["docker", "rm", "-f", CONTAINER_NAME], check=True)
        admin_pw = secrets.token_urlsafe(24)
        app_pw = secrets.token_urlsafe(24)
        verifier_pw = secrets.token_urlsafe(24)
        signing_key = base64.b64encode(secrets.token_bytes(32)).decode("ascii")
        subprocess.run(
            [
                "docker",
                "run",
                "-d",
                "--name",
                CONTAINER_NAME,
                "-p",
                f"{HOST_BIND}:{HOST_PORT}:5432",
                "-e",
                f"POSTGRES_DB={DB_NAME}",
                "-e",
                f"POSTGRES_USER={ADMIN_ROLE}",
                "-e",
                f"POSTGRES_PASSWORD={admin_pw}",
                POSTGRES_IMAGE,
            ],
            check=True,
            capture_output=True,
        )
        migration_url = f"postgresql+psycopg://{ADMIN_ROLE}:{admin_pw}@{HOST_BIND}:{HOST_PORT}/{DB_NAME}"
        app_url = f"postgresql+psycopg://{APP_ROLE}:{app_pw}@{HOST_BIND}:{HOST_PORT}/{DB_NAME}"
        verifier_url = f"postgresql+psycopg://{VERIFIER_ROLE}:{verifier_pw}@{HOST_BIND}:{HOST_PORT}/{DB_NAME}"
        _write_demo_local_env(
            {
                "DATABASE_URL": app_url,
                "AUTH_ONBOARDING_DATABASE_URL": verifier_url,
                "MIGRATION_DATABASE_URL": migration_url,
                "AUTH_SIGNING_KEY": signing_key,
            }
        )

    _wait_postgres_ready(migration_url)
    _run_migrations(migration_url)

    engine = create_engine(migration_url)
    try:
        with engine.begin() as conn:
            _create_or_update_restricted_role(conn, APP_ROLE, app_pw)
            _create_or_update_restricted_role(conn, VERIFIER_ROLE, verifier_pw)
            conn.execute(text("REVOKE CREATE ON SCHEMA public FROM PUBLIC"))
            grant_application_privileges(conn, APP_ROLE, "public")
            grant_onboarding_verifier_privileges(conn, VERIFIER_ROLE, "public")
            _verify_effective_privileges(conn)
            alembic_rev = conn.execute(
                text("SELECT version_num FROM alembic_version LIMIT 1")
            ).scalar()
    finally:
        engine.dispose()

    print(
        json.dumps(
            {
                "container": CONTAINER_NAME,
                "endpoint": f"{HOST_BIND}:{HOST_PORT}/{DB_NAME}",
                "alembic_revision": alembic_rev,
                "app_role": APP_ROLE,
                "verifier_role": VERIFIER_ROLE,
                "env_file": DEMO_LOCAL_ENV_PATH.name,
            },
            indent=2,
        )
    )
    return 0


def _read_existing_credentials(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"accounts": {}}
    return json.loads(path.read_text(encoding="utf-8"))


def _write_credentials(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    if os.name == "nt":
        username = os.environ.get("USERNAME")
        if username:
            subprocess.run(
                [
                    "icacls",
                    str(path),
                    "/inheritance:r",
                    "/grant:r",
                    f"{username}:F",
                ],
                capture_output=True,
                check=False,
            )
    else:
        os.chmod(path, 0o600)


def _find_user_by_email(db, email: str) -> UUID | None:
    return db.scalar(
        select(VerifiedIdentityAttribute.user_id).where(
            VerifiedIdentityAttribute.kind == IdentityAttributeKind.email.value,
            VerifiedIdentityAttribute.normalized_value == email,
        )
    )


def _ensure_staff_account(
    admin_db: Database,
    person: ManifestPerson,
    role_label: str,
    creds: dict[str, Any],
    counters: dict[str, int],
) -> UUID:
    with admin_db.sessions.begin() as db:
        existing_uid = _find_user_by_email(db, person.email)
        if existing_uid is not None:
            user = db.get(User, existing_uid)
            assert user is not None
            if user.display_name != person.display_name:
                user.display_name = person.display_name
            user.status = AccountStatus.active
            counters["accounts_existing"] += 1
            creds.setdefault("accounts", {}).setdefault(
                person.email,
                {
                    "user_id": str(existing_uid),
                    "display_name": person.display_name,
                    "role": role_label,
                },
            )
            return existing_uid

    generated_password = secrets.token_urlsafe(15)
    summary = provision_account(
        admin_db.sessions,
        email=person.email,
        display_name=person.display_name,
        password=SecretStr(generated_password),
        status=AccountStatus.active,
    )
    counters["accounts_created"] += 1
    creds.setdefault("accounts", {})[person.email] = {
        "user_id": str(summary.user_id),
        "display_name": person.display_name,
        "role": role_label,
        "password": generated_password,
    }
    return summary.user_id


def _ensure_active_membership_and_role(
    db, tenant_id: UUID, user_id: UUID, role: InstitutionRole
) -> tuple[bool, bool]:
    """Ensure active membership (with consent satisfied for pre-seeded demo staff) and role."""
    membership = db.scalar(
        select(MembershipRecord)
        .where(
            MembershipRecord.tenant_id == tenant_id,
            MembershipRecord.user_id == user_id,
        )
        .with_for_update()
    )
    created_membership = False
    if membership is None:
        db.add(
            MembershipRecord(
                tenant_id=tenant_id,
                user_id=user_id,
                status=MembershipStatus.active,
                consent_required=False,
            )
        )
        created_membership = True
    else:
        membership.status = MembershipStatus.active
        membership.consent_required = False

    grant = db.scalar(
        select(RoleGrant)
        .where(
            RoleGrant.tenant_id == tenant_id,
            RoleGrant.user_id == user_id,
            RoleGrant.role == role,
        )
        .with_for_update()
    )
    created_role = False
    if grant is None:
        db.add(RoleGrant(tenant_id=tenant_id, user_id=user_id, role=role))
        created_role = True
    elif grant.revoked_at is not None:
        grant.revoked_at = None
        created_role = True
    db.flush()
    return created_membership, created_role


def cmd_apply(args: argparse.Namespace) -> int:
    manifest_path = Path(args.manifest).resolve()
    manifest = DemoManifest.model_validate_json(manifest_path.read_text(encoding="utf-8"))
    env = _load_demo_local_env()
    admin_db = _database_from_url(env["MIGRATION_DATABASE_URL"])

    summary: dict[str, int] = {
        "institutions_created": 0,
        "institutions_existing": 0,
        "accounts_created": 0,
        "accounts_existing": 0,
        "memberships_created": 0,
        "memberships_existing": 0,
        "roles_created": 0,
        "roles_existing": 0,
        "campuses_created": 0,
        "campuses_existing": 0,
        "departments_created": 0,
        "departments_existing": 0,
        "programmes_created": 0,
        "programmes_existing": 0,
        "academic_years_created": 0,
        "academic_years_existing": 0,
        "semesters_created": 0,
        "semesters_existing": 0,
        "sections_created": 0,
        "sections_existing": 0,
        "subjects_created": 0,
        "subjects_existing": 0,
        "offerings_created": 0,
        "offerings_existing": 0,
        "department_heads_created": 0,
        "department_heads_existing": 0,
        "faculty_profiles_updated": 0,
        "teacher_assignments_created": 0,
        "teacher_assignments_existing": 0,
    }

    try:
        if args.dry_run:
            return _run_dry_run(admin_db, manifest, summary)

        creds_path = Path(args.credentials_out).resolve()
        creds = _read_existing_credentials(creds_path)

        owner_uid = _ensure_staff_account(
            admin_db, manifest.owner, InstitutionRole.institution_owner.value, creds, summary
        )

        # Ensure institution idempotently
        with admin_db.sessions() as db:
            inst = db.scalar(
                select(Institution).where(
                    func.lower(func.btrim(Institution.name)) == _norm(manifest.institution.name)
                )
            )
            tenant_id = inst.tenant_id if inst is not None else None

        if tenant_id is None:
            info = bootstrap_institution(
                admin_db.sessions,
                name=manifest.institution.name,
                owner_user_id=owner_uid,
            )
            tenant_id = info.tenant_id
            summary["institutions_created"] += 1
            summary["memberships_created"] += 1
            summary["roles_created"] += 1
        else:
            summary["institutions_existing"] += 1
            with admin_db.sessions.begin() as db:
                bind_tenant(db, tenant_id)
                cm, cr = _ensure_active_membership_and_role(
                    db, tenant_id, owner_uid, InstitutionRole.institution_owner
                )
                summary["memberships_created" if cm else "memberships_existing"] += 1
                summary["roles_created" if cr else "roles_existing"] += 1

        # Pre-create HOD and faculty user accounts outside tenant transaction
        hod_uids: dict[str, UUID] = {}
        for dept in manifest.departments:
            if dept.hod is not None:
                hod_uids[dept.hod.email] = _ensure_staff_account(
                    admin_db,
                    dept.hod,
                    f"{InstitutionRole.department_head.value}:{dept.name}",
                    creds,
                    summary,
                )

        faculty_uids: dict[str, UUID] = {}
        for member in manifest.faculty:
            faculty_uids[member.email] = _ensure_staff_account(
                admin_db, member, member.role, creds, summary
            )

        with admin_db.sessions.begin() as db:
            bind_tenant(db, tenant_id)
            repo = SqlAcademicRepository(db)

            # Optional campus
            campus_id: UUID | None = None
            if manifest.campus_name:
                existing_campus = db.scalar(
                    select(Campus).where(
                        Campus.tenant_id == tenant_id,
                        func.lower(func.btrim(Campus.name)) == _norm(manifest.campus_name),
                    )
                )
                if existing_campus is not None:
                    campus_id = existing_campus.id
                    summary["campuses_existing"] += 1
                else:
                    created_c = repo.create_campus(
                        tenant_id, uuid4(), manifest.campus_name.strip()
                    )
                    campus_id = created_c.id
                    summary["campuses_created"] += 1

            # Departments & HODs
            dept_ids: dict[str, UUID] = {}
            for dept in manifest.departments:
                existing_dept = db.scalar(
                    select(Department).where(
                        Department.tenant_id == tenant_id,
                        func.lower(func.btrim(Department.name)) == _norm(dept.name),
                    )
                )
                if existing_dept is not None:
                    dept_id = existing_dept.id
                    summary["departments_existing"] += 1
                else:
                    created_d = repo.create_department(
                        tenant_id, uuid4(), name=dept.name.strip(), campus_id=campus_id
                    )
                    dept_id = created_d.id
                    summary["departments_created"] += 1
                dept_ids[_norm(dept.name)] = dept_id

                if dept.hod is not None:
                    hod_uid = hod_uids[dept.hod.email]
                    cm, cr = _ensure_active_membership_and_role(
                        db, tenant_id, hod_uid, InstitutionRole.department_head
                    )
                    summary["memberships_created" if cm else "memberships_existing"] += 1
                    summary["roles_created" if cr else "roles_existing"] += 1
                    existing_dh = db.get(DepartmentHead, (tenant_id, hod_uid, dept_id))
                    if existing_dh is not None and existing_dh.active:
                        summary["department_heads_existing"] += 1
                    else:
                        repo.assign_department_head(tenant_id, dept_id, hod_uid)
                        summary["department_heads_created"] += 1
                    repo.update_faculty_profile(
                        tenant_id,
                        hod_uid,
                        FacultyProfileUpdate(department_id=dept_id),
                    )
                    summary["faculty_profiles_updated"] += 1

            # Programmes
            prog_ids: dict[str, UUID] = {}
            for prog in manifest.programmes:
                p_dept_id = dept_ids.get(_norm(prog.department)) if prog.department else None
                if prog.department and p_dept_id is None:
                    raise SystemExit(f"Unknown programme department: {prog.department}")
                existing_prog = db.scalar(
                    select(Programme).where(
                        Programme.tenant_id == tenant_id,
                        Programme.department_id == p_dept_id,
                        func.lower(func.btrim(Programme.name)) == _norm(prog.name),
                    )
                )
                if existing_prog is not None:
                    prog_id = existing_prog.id
                    summary["programmes_existing"] += 1
                else:
                    created_p = repo.create_programme(
                        tenant_id, uuid4(), name=prog.name.strip(), department_id=p_dept_id
                    )
                    prog_id = created_p.id
                    summary["programmes_created"] += 1
                prog_ids[_norm(prog.name)] = prog_id

            # Academic years, semesters, sections
            year_ids: dict[str, UUID] = {}
            sem_ids: dict[tuple[str, str], UUID] = {}
            sec_ids: dict[tuple[str, str, str, str | None], UUID] = {}

            for year in manifest.academic_years:
                existing_year = db.scalar(
                    select(AcademicYear).where(
                        AcademicYear.tenant_id == tenant_id,
                        func.lower(func.btrim(AcademicYear.name)) == _norm(year.name),
                    )
                )
                if existing_year is not None:
                    year_id = existing_year.id
                    summary["academic_years_existing"] += 1
                else:
                    created_y = repo.create_academic_year(
                        tenant_id, uuid4(), year.name.strip()
                    )
                    year_id = created_y.id
                    summary["academic_years_created"] += 1
                year_ids[_norm(year.name)] = year_id

                for sem in year.semesters:
                    existing_sem = db.scalar(
                        select(Semester).where(
                            Semester.tenant_id == tenant_id,
                            Semester.academic_year_id == year_id,
                            func.lower(func.btrim(Semester.name)) == _norm(sem.name),
                        )
                    )
                    if existing_sem is not None:
                        sem_id = existing_sem.id
                        summary["semesters_existing"] += 1
                    else:
                        created_sem = repo.create_semester(
                            tenant_id,
                            uuid4(),
                            name=sem.name.strip(),
                            academic_year_id=year_id,
                        )
                        sem_id = created_sem.id
                        summary["semesters_created"] += 1
                    sem_ids[(_norm(year.name), _norm(sem.name))] = sem_id

                    sem_prog_id = (
                        prog_ids.get(_norm(sem.programme)) if sem.programme else None
                    )
                    if sem.programme and sem_prog_id is None:
                        raise SystemExit(f"Unknown semester programme: {sem.programme}")

                    for sec_name in sem.sections:
                        existing_sec = db.scalar(
                            select(Section).where(
                                Section.tenant_id == tenant_id,
                                Section.semester_id == sem_id,
                                Section.programme_id == sem_prog_id,
                                func.lower(func.btrim(Section.name)) == _norm(sec_name),
                            )
                        )
                        if existing_sec is not None:
                            sec_id = existing_sec.id
                            summary["sections_existing"] += 1
                        else:
                            created_sec = repo.create_section(
                                tenant_id,
                                uuid4(),
                                name=sec_name.strip(),
                                semester_id=sem_id,
                                programme_id=sem_prog_id,
                            )
                            sec_id = created_sec.id
                            summary["sections_created"] += 1
                        key = (
                            _norm(year.name),
                            _norm(sem.name),
                            _norm(sec_name),
                            _norm(sem.programme) if sem.programme else None,
                        )
                        sec_ids[key] = sec_id

            # Subjects & configured offerings
            subject_ids: dict[str, UUID] = {}
            offering_ids: dict[tuple[str, str], UUID] = {}

            for subj in manifest.subjects:
                s_dept_id = dept_ids.get(_norm(subj.department)) if subj.department else None
                if subj.department and s_dept_id is None:
                    raise SystemExit(f"Unknown subject department: {subj.department}")
                existing_subj = db.scalar(
                    select(Subject).where(
                        Subject.tenant_id == tenant_id,
                        Subject.department_id == s_dept_id,
                        func.lower(func.btrim(Subject.name)) == _norm(subj.name),
                    )
                )
                if existing_subj is not None:
                    subj_id = existing_subj.id
                    summary["subjects_existing"] += 1
                else:
                    created_sub = repo.create_subject(
                        tenant_id, uuid4(), name=subj.name.strip(), department_id=s_dept_id
                    )
                    subj_id = created_sub.id
                    summary["subjects_created"] += 1
                subject_ids[_norm(subj.name)] = subj_id

                for plan in subj.offerings:
                    for sec_name in plan.sections:
                        sec_key = (
                            _norm(plan.academic_year),
                            _norm(plan.semester),
                            _norm(sec_name),
                            _norm(plan.programme) if plan.programme else None,
                        )
                        sec_id = sec_ids.get(sec_key)
                        if sec_id is None:
                            raise SystemExit(
                                f"Unknown section {sec_name!r} for offering {subj.name!r}"
                            )
                        existing_off = db.scalar(
                            select(SubjectOffering).where(
                                SubjectOffering.tenant_id == tenant_id,
                                SubjectOffering.subject_id == subj_id,
                                SubjectOffering.section_id == sec_id,
                            )
                        )
                        if existing_off is not None:
                            off_id = existing_off.id
                            summary["offerings_existing"] += 1
                        else:
                            off_name = f"{subj.name.strip()} - Section {sec_name.strip()}"
                            created_off = repo.create_offering(
                                tenant_id,
                                uuid4(),
                                name=off_name,
                                section_id=sec_id,
                                subject_id=subj_id,
                            )
                            off_id = created_off.id
                            summary["offerings_created"] += 1
                        offering_ids[(_norm(subj.name), _norm(sec_name))] = off_id

            # Faculty members & optional configurable teacher assignments
            for member in manifest.faculty:
                f_uid = faculty_uids[member.email]
                role_enum = InstitutionRole(member.role)
                cm, cr = _ensure_active_membership_and_role(
                    db, tenant_id, f_uid, role_enum
                )
                summary["memberships_created" if cm else "memberships_existing"] += 1
                summary["roles_created" if cr else "roles_existing"] += 1

                f_dept_id = (
                    dept_ids.get(_norm(member.department)) if member.department else None
                )
                if member.department and f_dept_id is None:
                    raise SystemExit(f"Unknown faculty department: {member.department}")
                repo.update_faculty_profile(
                    tenant_id,
                    f_uid,
                    FacultyProfileUpdate(department_id=f_dept_id),
                )
                summary["faculty_profiles_updated"] += 1

                for assign in member.section_offerings:
                    off_id = offering_ids.get(
                        (_norm(assign.subject), _norm(assign.section))
                    )
                    if off_id is None:
                        raise SystemExit(
                            f"Offering not found for assignment {assign.subject!r} / {assign.section!r}"
                        )
                    existing_ta = db.get(TeacherAssignment, (tenant_id, f_uid, off_id))
                    if existing_ta is not None and existing_ta.active:
                        summary["teacher_assignments_existing"] += 1
                    else:
                        repo.assign_offering_teacher(tenant_id, off_id, f_uid)
                        summary["teacher_assignments_created"] += 1

        creds["institution"] = {
            "tenant_id": str(tenant_id),
            "name": manifest.institution.name.strip(),
            "updated_at": datetime.now(UTC).isoformat(),
        }
        _write_credentials(creds_path, creds)

        print(
            json.dumps(
                {
                    "mode": "apply",
                    "tenant_id": str(tenant_id),
                    "institution_name": manifest.institution.name.strip(),
                    "credentials_file": creds_path.name,
                    "summary": summary,
                },
                indent=2,
            )
        )
        return 0
    finally:
        admin_db.close()


def _run_dry_run(
    admin_db: Database, manifest: DemoManifest, summary: dict[str, int]
) -> int:
    with admin_db.sessions() as db:
        inst = db.scalar(
            select(Institution).where(
                func.lower(func.btrim(Institution.name)) == _norm(manifest.institution.name)
            )
        )
        tenant_id = inst.tenant_id if inst is not None else None
        if tenant_id is None:
            summary["institutions_created"] = 1
        else:
            summary["institutions_existing"] = 1

        all_people = [manifest.owner]
        all_people.extend(d.hod for d in manifest.departments if d.hod is not None)
        all_people.extend(manifest.faculty)
        for person in all_people:
            if _find_user_by_email(db, person.email) is None:
                summary["accounts_created"] += 1
            else:
                summary["accounts_existing"] += 1

        if tenant_id is not None:
            bind_tenant(db, tenant_id)
            if manifest.campus_name:
                exists_c = db.scalar(
                    select(Campus.id).where(
                        Campus.tenant_id == tenant_id,
                        func.lower(func.btrim(Campus.name)) == _norm(manifest.campus_name),
                    )
                )
                summary["campuses_existing" if exists_c else "campuses_created"] += 1
            for d in manifest.departments:
                exists_d = db.scalar(
                    select(Department.id).where(
                        Department.tenant_id == tenant_id,
                        func.lower(func.btrim(Department.name)) == _norm(d.name),
                    )
                )
                summary["departments_existing" if exists_d else "departments_created"] += 1
            for s in manifest.subjects:
                exists_s = db.scalar(
                    select(Subject.id).where(
                        Subject.tenant_id == tenant_id,
                        func.lower(func.btrim(Subject.name)) == _norm(s.name),
                    )
                )
                summary["subjects_existing" if exists_s else "subjects_created"] += 1
                summary["offerings_created"] += sum(len(o.sections) for o in s.offerings)
        else:
            summary["campuses_created"] = 1 if manifest.campus_name else 0
            summary["departments_created"] = len(manifest.departments)
            summary["programmes_created"] = len(manifest.programmes)
            summary["academic_years_created"] = len(manifest.academic_years)
            summary["semesters_created"] = sum(
                len(y.semesters) for y in manifest.academic_years
            )
            summary["sections_created"] = sum(
                len(sem.sections)
                for y in manifest.academic_years
                for sem in y.semesters
            )
            summary["subjects_created"] = len(manifest.subjects)
            summary["offerings_created"] = sum(
                len(o.sections) for s in manifest.subjects for o in s.offerings
            )

    print(json.dumps({"mode": "dry-run", "summary": summary}, indent=2))
    return 0


def cmd_verify_db(_args: argparse.Namespace) -> int:
    env = _load_demo_local_env()
    admin_db = _database_from_url(env["MIGRATION_DATABASE_URL"])
    try:
        with admin_db.sessions() as db:
            inst = db.scalar(select(Institution).limit(1))
            if inst is None:
                raise SystemExit("No institution provisioned in viora_demo.")
            tid = inst.tenant_id
            bind_tenant(db, tid)
            report = {
                "tenant_id": str(tid),
                "institution_name": inst.name,
                "users": db.scalar(select(func.count(User.user_id))),
                "student_roles": db.scalar(
                    select(func.count(RoleGrant.user_id)).where(
                        RoleGrant.tenant_id == tid,
                        RoleGrant.role == InstitutionRole.student,
                        RoleGrant.revoked_at.is_(None),
                    )
                ),
                "department_heads": db.scalar(
                    select(func.count(DepartmentHead.user_id)).where(
                        DepartmentHead.tenant_id == tid, DepartmentHead.active.is_(True)
                    )
                ),
                "class_coordinators": db.scalar(
                    select(func.count(ClassCoordinator.user_id)).where(
                        ClassCoordinator.tenant_id == tid,
                        ClassCoordinator.active.is_(True),
                    )
                ),
                "teacher_assignments": db.scalar(
                    select(func.count(TeacherAssignment.user_id)).where(
                        TeacherAssignment.tenant_id == tid,
                        TeacherAssignment.active.is_(True),
                    )
                ),
                "campuses": db.scalar(
                    select(func.count(Campus.id)).where(Campus.tenant_id == tid)
                ),
                "departments": db.scalar(
                    select(func.count(Department.id)).where(Department.tenant_id == tid)
                ),
                "programmes": db.scalar(
                    select(func.count(Programme.id)).where(Programme.tenant_id == tid)
                ),
                "academic_years": db.scalar(
                    select(func.count(AcademicYear.id)).where(
                        AcademicYear.tenant_id == tid
                    )
                ),
                "semesters": db.scalar(
                    select(func.count(Semester.id)).where(Semester.tenant_id == tid)
                ),
                "sections": db.scalar(
                    select(func.count(Section.id)).where(Section.tenant_id == tid)
                ),
                "subjects": db.scalar(
                    select(func.count(Subject.id)).where(Subject.tenant_id == tid)
                ),
                "offerings": db.scalar(
                    select(func.count(SubjectOffering.id)).where(
                        SubjectOffering.tenant_id == tid
                    )
                ),
                "offerings_list": [
                    row.name
                    for row in db.scalars(
                        select(SubjectOffering)
                        .where(SubjectOffering.tenant_id == tid)
                        .order_by(SubjectOffering.name)
                    ).all()
                ],
            }
            assert report["student_roles"] == 0, "Expected zero students in viora_demo"
            assert (
                report["class_coordinators"] == 0
            ), "Expected zero unassigned homeroom coordinators"
            assert not any(
                "Data Structures" in name for name in report["offerings_list"]
            ), "Data Structures Through C Language must have no Semester III offering"
            print(json.dumps(report, indent=2))
            return 0
    finally:
        admin_db.close()


def cmd_verify_student_invite(args: argparse.Namespace) -> int:
    """Attest a local demo student invitation email so /accept-invite can set password."""
    env = _load_demo_local_env()
    admin_db = _database_from_url(env["MIGRATION_DATABASE_URL"])
    target_email = _norm(args.email)
    try:
        with admin_db.sessions() as db:
            inst = db.scalar(select(Institution).limit(1))
            if inst is None:
                raise SystemExit("No institution provisioned in viora_demo.")
            tid = inst.tenant_id
            bind_tenant(db, tid)
            from viora.identity.models import AccountInvitation

            uid = db.scalar(
                select(AccountInvitation.user_id).where(
                    AccountInvitation.invited_tenant_id == tid,
                    AccountInvitation.invited_email == target_email,
                    AccountInvitation.accepted_at.is_(None),
                )
            )
            if uid is None:
                raise SystemExit(
                    f"No pending invitation found in viora_demo for {target_email}"
                )

        token = verify_invited_email(
            admin_db.sessions,
            tenant_id=tid,
            user_id=uid,
            email=target_email,
        ).get_secret_value()
        print(
            json.dumps(
                {
                    "email": target_email,
                    "user_id": str(uid),
                    "tenant_id": str(tid),
                    "verified_activation_token": token,
                    "activation_url": f"http://localhost:5174/login?invite={token}",
                },
                indent=2,
            )
        )
        return 0
    finally:
        admin_db.close()


def apply_demo_password_updates(
    admin_db: Database,
    password_updates: dict[str, SecretStr],
    *,
    credentials_path: Path,
) -> dict[str, Any]:
    """Update PostgreSQL Argon2id hashes, revoke active sessions, and sync credentials file."""
    pw_helper = Passwords()
    creds = _read_existing_credentials(credentials_path)
    accounts_map = creds.setdefault("accounts", {})
    results: list[dict[str, Any]] = []
    now = datetime.now(UTC)

    with admin_db.sessions.begin() as db:
        for raw_email, secret_pw in password_updates.items():
            email = _norm(raw_email)
            # Enforce exact VIORA password policy & Argon2id hashing before modifying DB.
            encoded_hash = pw_helper.hash(secret_pw)
            uid = _find_user_by_email(db, email)
            if uid is None:
                raise SystemExit(
                    f"Existing demonstration user not found for {email}; refusing to create new user."
                )
            user = db.scalar(select(User).where(User.user_id == uid).with_for_update())
            if user is None or user.status != AccountStatus.active:
                raise SystemExit(
                    f"Demonstration account {email} is missing or inactive (status={user.status if user else None})."
                )
            cred = db.scalar(
                select(PasswordCredential)
                .where(PasswordCredential.user_id == uid)
                .with_for_update()
            )
            already_matches = cred is not None and pw_helper.verify(
                secret_pw, cred.password_hash
            )
            revoked_sessions = 0
            if not already_matches:
                if cred is None:
                    db.add(PasswordCredential(user_id=uid, password_hash=encoded_hash))
                else:
                    cred.password_hash = encoded_hash
                revoked_result = db.execute(
                    update(AuthSession)
                    .where(
                        AuthSession.user_id == uid,
                        AuthSession.revoked_at.is_(None),
                    )
                    .values(revoked_at=now)
                )
                revoked_sessions = int(revoked_result.rowcount or 0)
            entry = accounts_map.setdefault(
                email,
                {
                    "user_id": str(uid),
                    "display_name": user.display_name,
                },
            )
            entry["user_id"] = str(uid)
            entry["display_name"] = user.display_name
            entry["password"] = secret_pw.get_secret_value()
            results.append(
                {
                    "email": email,
                    "user_id": str(uid),
                    "updated": not already_matches,
                    "revoked_sessions": revoked_sessions,
                }
            )

    _write_credentials(credentials_path, creds)
    return {"credentials_file": credentials_path.name, "accounts": results}


def _prompt_policy_password(email: str, display_name: str | None) -> SecretStr | None:
    label = f"{display_name} <{email}>" if display_name else email
    while True:
        first = getpass.getpass(
            f"New password for {label} ({MIN_PASSWORD_LENGTH}-{MAX_PASSWORD_LENGTH} chars, Enter to keep unchanged): "
        )
        if first == "":
            return None
        if not (MIN_PASSWORD_LENGTH <= len(first) <= MAX_PASSWORD_LENGTH):
            print(
                f"  Rejected: password must contain {MIN_PASSWORD_LENGTH} to {MAX_PASSWORD_LENGTH} characters.",
                file=sys.stderr,
            )
            continue
        second = getpass.getpass(f"Confirm password for {label}: ")
        if first != second:
            print("  Rejected: passwords did not match. Try again.", file=sys.stderr)
            continue
        return SecretStr(first)


def _prompt_common_student_password() -> SecretStr:
    while True:
        first = getpass.getpass(
            f"Common demo password for mock students ({MIN_PASSWORD_LENGTH}-{MAX_PASSWORD_LENGTH} chars): "
        )
        if not (MIN_PASSWORD_LENGTH <= len(first) <= MAX_PASSWORD_LENGTH):
            print(
                f"  Rejected: password must contain {MIN_PASSWORD_LENGTH} to {MAX_PASSWORD_LENGTH} characters.",
                file=sys.stderr,
            )
            continue
        second = getpass.getpass("Confirm common student demo password: ")
        if first != second:
            print("  Rejected: passwords did not match. Try again.", file=sys.stderr)
            continue
        return SecretStr(first)


DEFAULT_DEMO_INSTITUTION_NAME = "AVANTHI INSTITUE OF ENGINEERING AND TECHNOLOGY"
DEFAULT_DEMO_DEPARTMENT_NAME = "CSE - AI&ML"
DEFAULT_DEMO_PROGRAMME_NAME = "B.Tech"
DEFAULT_DEMO_ACADEMIC_YEAR_NAME = "2026-2027"
DEFAULT_DEMO_SEMESTER_NAME = "Second Year - Semester III"
DEFAULT_SEMESTER_III_SUBJECTS: tuple[str, ...] = (
    "Computer Networks",
    "Fundamentals of Artificial Intelligence and Machine Learning",
    "Object-Oriented Programming Through Java",
    "Power BI",
)
EXCLUDED_SEMESTER_III_SUBJECTS: tuple[str, ...] = (
    "Data Structures Through C Language",
)

_CURATED_STUDENT_NAMES: dict[str, tuple[str, ...]] = {
    "A": (
        "Aarav Reddy",
        "Ananya Sharma",
        "Sai Charan Goud",
        "Divya Teja",
        "Karthikeya Varma",
        "Meghana Rao",
        "Pranav Kulkarni",
        "Harika Naidu",
        "Vikramaditya Desai",
        "Keerthi Suresh",
    ),
    "B": (
        "Rohan Chowdary",
        "Sravani Patri",
        "Nikhil Kashyap",
        "Vaishnavi Menon",
        "Siddharth Nair",
        "Poojitha Yadav",
        "Aditya Bansal",
        "Nandini Iyer",
        "Tejaswi Bhargav",
        "Lakshmi Narayana",
    ),
    "C": (
        "Harshavardhan Raju",
        "Sneha Deshpande",
        "Varun Muppala",
        "Aishwarya Pilli",
        "Rishabh Agarwal",
        "Kavya Krishnan",
        "Gautam Siddiqui",
        "Bhavana Kotha",
        "Chaitanya Malladi",
        "Swathi Venkatesh",
    ),
    "D": (
        "Tarun Korrapati",
        "Deepika Chintala",
        "Abhinav Joshi",
        "Sahithi Meka",
        "Manoj Kumar Vemuri",
        "Lavanya Sastry",
        "Yashwanth Tummala",
        "Roshni Verma",
        "Surya Prakash Boppana",
        "Niharika Pothineni",
    ),
}


def build_mock_student_roster(
    per_section: int = 10,
    sections: tuple[str, ...] = ("A", "B", "C", "D"),
    *,
    roll_prefix: str = "25BTAI",
    email_domain: str = "avanthi-demo.viora.local",
) -> list[dict[str, str]]:
    """Generate deterministic mock student specs grouped cleanly by section."""
    if per_section < 1 or per_section > 99:
        raise ValueError("per_section must be between 1 and 99.")
    roster: list[dict[str, str]] = []
    for raw_sec in sections:
        sec = raw_sec.strip().upper()
        curated = _CURATED_STUDENT_NAMES.get(sec, ())
        for idx in range(1, per_section + 1):
            if idx <= len(curated):
                display_name = curated[idx - 1]
            else:
                display_name = f"Demo Student {sec}{idx:02d}"
            roster.append(
                {
                    "section": sec,
                    "index": f"{idx:02d}",
                    "display_name": display_name,
                    "email": f"student.{sec.lower()}{idx:02d}@{email_domain}",
                    "roll_number": f"{roll_prefix}{sec}{idx:02d}",
                }
            )
    return roster


def _resolve_student_demo_password(
    *,
    password_env: str | None,
    generate_password: bool,
) -> SecretStr:
    pw_helper = Passwords()
    if password_env:
        raw = os.environ.get(password_env, "")
        if not raw:
            raise SystemExit(
                f"Environment variable {password_env} is unset or empty."
            )
        secret = SecretStr(raw)
        try:
            pw_helper.hash(secret)
        except ValueError as exc:
            raise SystemExit(
                f"Password in {password_env} violates VIORA password policy: {exc}"
            ) from exc
        return secret
    if generate_password:
        secret = SecretStr(f"AvanthiDemo-{secrets.token_hex(4)}")
        pw_helper.hash(secret)
        return secret
    secret = _prompt_common_student_password()
    pw_helper.hash(secret)
    return secret


def seed_mock_students(
    admin_db: Database,
    *,
    per_section: int = 10,
    common_password: SecretStr | None = None,
    credentials_path: Path = DEFAULT_CREDENTIALS_PATH,
    institution_name: str = DEFAULT_DEMO_INSTITUTION_NAME,
    department_name: str = DEFAULT_DEMO_DEPARTMENT_NAME,
    programme_name: str = DEFAULT_DEMO_PROGRAMME_NAME,
    academic_year_name: str = DEFAULT_DEMO_ACADEMIC_YEAR_NAME,
    semester_name: str = DEFAULT_DEMO_SEMESTER_NAME,
    sync_passwords: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Idempotently provision active mock students and Semester III enrolments into viora_demo."""
    pw_helper = Passwords()
    if common_password is not None:
        pw_helper.hash(common_password)

    roster = build_mock_student_roster(per_section=per_section)
    creds = _read_existing_credentials(credentials_path)
    accounts_map = creds.setdefault("accounts", {})
    excluded_norm = {_norm(name) for name in EXCLUDED_SEMESTER_III_SUBJECTS}
    target_subjects_norm = {_norm(name) for name in DEFAULT_SEMESTER_III_SUBJECTS}

    with admin_db.sessions.begin() as db:
        inst = db.scalar(
            select(Institution).where(
                func.lower(func.btrim(Institution.name)) == _norm(institution_name)
            )
        )
        if inst is None:
            raise SystemExit(f"Demo institution not found: {institution_name}")
        tid = inst.tenant_id
        bind_tenant(db, tid)

        dept = db.scalar(
            select(Department).where(
                Department.tenant_id == tid,
                func.lower(func.btrim(Department.name)) == _norm(department_name),
            )
        )
        if dept is None:
            raise SystemExit(f"Demo department not found: {department_name}")

        prog = db.scalar(
            select(Programme).where(
                Programme.tenant_id == tid,
                Programme.department_id == dept.id,
                func.lower(func.btrim(Programme.name)) == _norm(programme_name),
            )
        )
        if prog is None:
            raise SystemExit(f"Demo programme not found: {programme_name}")

        ay = db.scalar(
            select(AcademicYear).where(
                AcademicYear.tenant_id == tid,
                func.lower(func.btrim(AcademicYear.name)) == _norm(academic_year_name),
            )
        )
        if ay is None:
            raise SystemExit(f"Demo academic year not found: {academic_year_name}")

        sem = db.scalar(
            select(Semester).where(
                Semester.tenant_id == tid,
                Semester.academic_year_id == ay.id,
                func.lower(func.btrim(Semester.name)) == _norm(semester_name),
            )
        )
        if sem is None:
            raise SystemExit(f"Demo semester not found: {semester_name}")

        sections_by_name: dict[str, Section] = {}
        offerings_by_section: dict[str, list[tuple[UUID, str]]] = {}
        for sec_letter in ("A", "B", "C", "D"):
            sec = db.scalar(
                select(Section).where(
                    Section.tenant_id == tid,
                    Section.programme_id == prog.id,
                    Section.semester_id == sem.id,
                    func.lower(func.btrim(Section.name)) == _norm(sec_letter),
                )
            )
            if sec is None:
                raise SystemExit(f"Section {sec_letter} not found in {semester_name}")
            sections_by_name[sec_letter] = sec

            rows = db.execute(
                select(SubjectOffering.id, Subject.name)
                .join(Subject, Subject.id == SubjectOffering.subject_id)
                .where(
                    SubjectOffering.tenant_id == tid,
                    SubjectOffering.section_id == sec.id,
                    SubjectOffering.active.is_(True),
                    Subject.department_id == dept.id,
                )
                .order_by(Subject.name)
            ).all()
            selected_offerings: list[tuple[UUID, str]] = []
            for off_id, sub_name in rows:
                sub_norm = _norm(sub_name)
                if sub_norm in excluded_norm:
                    raise SystemExit(
                        f"Excluded subject '{sub_name}' has an active offering in Section {sec_letter}."
                    )
                if sub_norm in target_subjects_norm:
                    selected_offerings.append((off_id, sub_name))
            if len(selected_offerings) != len(DEFAULT_SEMESTER_III_SUBJECTS):
                raise SystemExit(
                    f"Expected 4 Semester III offerings for Section {sec_letter}, found {len(selected_offerings)}: "
                    + str([name for _, name in selected_offerings])
                )
            offerings_by_section[sec_letter] = selected_offerings

        dept_id = dept.id
        ay_id = ay.id
        sem_id = sem.id

    summary: dict[str, Any] = {
        "dry_run": dry_run,
        "institution": institution_name,
        "tenant_id": str(tid),
        "department": department_name,
        "programme": programme_name,
        "academic_year": academic_year_name,
        "semester": semester_name,
        "per_section": per_section,
        "total_students": len(roster),
        "accounts_created": 0,
        "accounts_existing": 0,
        "passwords_updated": 0,
        "memberships_created": 0,
        "memberships_existing": 0,
        "roles_created": 0,
        "roles_existing": 0,
        "profiles_created": 0,
        "profiles_updated": 0,
        "enrolments_created": 0,
        "enrolments_existing": 0,
        "section_counts": {k: 0 for k in ("A", "B", "C", "D")},
        "excluded_subjects": list(EXCLUDED_SEMESTER_III_SUBJECTS),
        "credentials_file": credentials_path.name,
    }

    if dry_run:
        with admin_db.sessions.begin() as db:
            bind_tenant(db, tid)
            for item in roster:
                email = _norm(item["email"])
                summary["section_counts"][item["section"]] += 1
                uid = _find_user_by_email(db, email)
                if uid is None:
                    summary["accounts_created"] += 1
                    summary["memberships_created"] += 1
                    summary["roles_created"] += 1
                    summary["profiles_created"] += 1
                    summary["enrolments_created"] += len(offerings_by_section[item["section"]])
                else:
                    summary["accounts_existing"] += 1
                    m = db.scalar(
                        select(MembershipRecord).where(
                            MembershipRecord.tenant_id == tid,
                            MembershipRecord.user_id == uid,
                        )
                    )
                    summary["memberships_existing" if m else "memberships_created"] += 1
                    g = db.scalar(
                        select(RoleGrant).where(
                            RoleGrant.tenant_id == tid,
                            RoleGrant.user_id == uid,
                            RoleGrant.role == InstitutionRole.student,
                            RoleGrant.revoked_at.is_(None),
                        )
                    )
                    summary["roles_existing" if g else "roles_created"] += 1
                    p = db.get(StudentProfile, (tid, uid))
                    summary["profiles_updated" if p else "profiles_created"] += 1
                    for off_id, _ in offerings_by_section[item["section"]]:
                        enr = db.get(StudentEnrolment, (tid, uid, off_id))
                        if enr is not None and enr.active:
                            summary["enrolments_existing"] += 1
                        else:
                            summary["enrolments_created"] += 1
        return summary

    if common_password is None:
        raise SystemExit("A common student demonstration password is required.")

    now = datetime.now(UTC)
    student_uids: dict[str, UUID] = {}

    for item in roster:
        email = _norm(item["email"])
        display_name = item["display_name"]
        with admin_db.sessions.begin() as db:
            uid = _find_user_by_email(db, email)
            if uid is not None:
                bind_tenant(db, tid)
                non_student = db.scalars(
                    select(RoleGrant.role).where(
                        RoleGrant.tenant_id == tid,
                        RoleGrant.user_id == uid,
                        RoleGrant.revoked_at.is_(None),
                        RoleGrant.role != InstitutionRole.student,
                    )
                ).all()
                if non_student:
                    raise SystemExit(
                        f"Refusing to modify existing non-student account {email} with roles {non_student}."
                    )
                user = db.scalar(select(User).where(User.user_id == uid).with_for_update())
                assert user is not None
                if user.display_name != display_name:
                    user.display_name = display_name
                user.status = AccountStatus.active
                attr = db.scalar(
                    select(VerifiedIdentityAttribute).where(
                        VerifiedIdentityAttribute.kind == IdentityAttributeKind.email,
                        VerifiedIdentityAttribute.normalized_value == email,
                    )
                )
                if attr is None:
                    db.add(
                        VerifiedIdentityAttribute(
                            user_id=uid,
                            kind=IdentityAttributeKind.email,
                            normalized_value=email,
                        )
                    )
                cred = db.scalar(
                    select(PasswordCredential)
                    .where(PasswordCredential.user_id == uid)
                    .with_for_update()
                )
                if cred is None or sync_passwords:
                    encoded_hash = pw_helper.hash(common_password)
                    if cred is None:
                        db.add(PasswordCredential(user_id=uid, password_hash=encoded_hash))
                    elif not pw_helper.verify(common_password, cred.password_hash):
                        cred.password_hash = encoded_hash
                        db.execute(
                            update(AuthSession)
                            .where(
                                AuthSession.user_id == uid,
                                AuthSession.revoked_at.is_(None),
                            )
                            .values(revoked_at=now)
                        )
                    summary["passwords_updated"] += 1
                    existing_pw_to_record: str | None = common_password.get_secret_value()
                else:
                    existing_pw_to_record = None
                summary["accounts_existing"] += 1
                student_uids[email] = uid
                existing_entry = accounts_map.get(email)
                entry_pw = (
                    existing_pw_to_record
                    if existing_pw_to_record is not None
                    else (
                        existing_entry.get("password")
                        if isinstance(existing_entry, dict)
                        else None
                    )
                )
                account_doc: dict[str, Any] = {
                    "user_id": str(uid),
                    "display_name": display_name,
                    "role": InstitutionRole.student.value,
                    "section": item["section"],
                    "roll_number": item["roll_number"],
                }
                if entry_pw:
                    account_doc["password"] = entry_pw
                accounts_map[email] = account_doc
                continue

        created = provision_account(
            admin_db.sessions,
            email=email,
            display_name=display_name,
            password=common_password,
            status=AccountStatus.active,
        )
        summary["accounts_created"] += 1
        student_uids[email] = created.user_id
        accounts_map[email] = {
            "user_id": str(created.user_id),
            "display_name": display_name,
            "role": InstitutionRole.student.value,
            "section": item["section"],
            "roll_number": item["roll_number"],
            "password": common_password.get_secret_value(),
        }

    with admin_db.sessions.begin() as db:
        bind_tenant(db, tid)
        repo = SqlAcademicRepository(db)
        for item in roster:
            email = _norm(item["email"])
            uid = student_uids[email]
            sec_letter = item["section"]
            sec = sections_by_name[sec_letter]
            summary["section_counts"][sec_letter] += 1

            cm, cr = _ensure_active_membership_and_role(
                db, tid, uid, InstitutionRole.student
            )
            summary["memberships_created" if cm else "memberships_existing"] += 1
            summary["roles_created" if cr else "roles_existing"] += 1

            had_profile = db.get(StudentProfile, (tid, uid)) is not None
            repo.update_student_profile(
                tid,
                uid,
                StudentProfileUpdate(
                    display_name=item["display_name"],
                    roll_number=item["roll_number"],
                    department_id=dept_id,
                    section_id=sec.id,
                    academic_year_id=ay_id,
                    semester_id=sem_id,
                    contact_email=email,
                ),
            )
            summary["profiles_updated" if had_profile else "profiles_created"] += 1

            for off_id, _ in offerings_by_section[sec_letter]:
                existing_enr = db.get(StudentEnrolment, (tid, uid, off_id))
                if existing_enr is not None and existing_enr.active:
                    summary["enrolments_existing"] += 1
                else:
                    repo.enrol_student(tid, off_id, uid)
                    summary["enrolments_created"] += 1

    _write_credentials(credentials_path, creds)
    return summary


def cmd_seed_students(args: argparse.Namespace) -> int:
    """Provision idempotent mock students into the isolated Avanthi viora_demo DB."""
    env = _load_demo_local_env()
    admin_db = _database_from_url(env["MIGRATION_DATABASE_URL"])
    creds_path = Path(args.credentials_out).resolve()
    try:
        common_pw: SecretStr | None = None
        if not args.dry_run:
            common_pw = _resolve_student_demo_password(
                password_env=args.password_env,
                generate_password=args.generate_password,
            )
        report = seed_mock_students(
            admin_db,
            per_section=args.per_section,
            common_password=common_pw,
            credentials_path=creds_path,
            institution_name=args.institution,
            department_name=args.department,
            programme_name=args.programme,
            academic_year_name=args.academic_year,
            semester_name=args.semester,
            sync_passwords=args.sync_passwords,
            dry_run=args.dry_run,
        )
        print(json.dumps(report, indent=2))
        return 0
    finally:
        admin_db.close()


def cmd_reset_passwords(args: argparse.Namespace) -> int:
    """Safely reset demonstration passwords against isolated viora_demo DB only."""
    env = _load_demo_local_env()
    admin_db = _database_from_url(env["MIGRATION_DATABASE_URL"])
    creds_path = Path(args.credentials_out).resolve()
    creds = _read_existing_credentials(creds_path)
    accounts_map = creds.get("accounts", {})

    if args.email:
        target_emails = [_norm(e) for e in args.email]
    else:
        target_emails = [_norm(e) for e in accounts_map]
    if not target_emails:
        raise SystemExit(
            f"No target demonstration accounts found in {creds_path.name}. Pass --email explicitly."
        )

    try:
        updates: dict[str, SecretStr] = {}
        regenerated_noncompliant: list[str] = []
        if args.sync_from_credentials:
            pw_helper = Passwords()
            noncompliant: list[dict[str, Any]] = []
            for email in target_emails:
                info = accounts_map.get(email)
                if not isinstance(info, dict) or not info.get("password"):
                    raise SystemExit(
                        f"No password entry in {creds_path.name} for {email}."
                    )
                raw_pw = str(info["password"])
                try:
                    pw_helper.hash(SecretStr(raw_pw))
                    updates[email] = SecretStr(raw_pw)
                except ValueError:
                    if args.generate_noncompliant:
                        updates[email] = SecretStr(secrets.token_urlsafe(15))
                        regenerated_noncompliant.append(email)
                    else:
                        noncompliant.append(
                            {
                                "email": email,
                                "length": len(raw_pw),
                                "min_length": MIN_PASSWORD_LENGTH,
                            }
                        )
            if noncompliant:
                raise SystemExit(
                    "Credentials file contains password(s) violating the 12-character policy: "
                    + json.dumps(noncompliant)
                )
        else:
            for email in target_emails:
                info = accounts_map.get(email, {})
                display_name = (
                    str(info.get("display_name"))
                    if isinstance(info, dict) and info.get("display_name")
                    else None
                )
                chosen = _prompt_policy_password(email, display_name)
                if chosen is not None:
                    updates[email] = chosen

        if not updates:
            print(json.dumps({"credentials_file": creds_path.name, "accounts": [], "note": "No passwords changed."}, indent=2))
            return 0

        report = apply_demo_password_updates(
            admin_db, updates, credentials_path=creds_path
        )
        if regenerated_noncompliant:
            report["regenerated_noncompliant_emails"] = regenerated_noncompliant
        print(json.dumps(report, indent=2))
        return 0
    finally:
        admin_db.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Provision and verify the isolated VIORA college demonstration environment."
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser(
        "db-up",
        help="Start viora-demo-db on 127.0.0.1:56432, migrate to head, and provision restricted roles.",
    )

    p_apply = sub.add_parser(
        "apply",
        help="Idempotently provision an institution manifest into viora_demo.",
    )
    p_apply.add_argument("--manifest", required=True, help="Path to demo manifest JSON.")
    p_apply.add_argument(
        "--dry-run", action="store_true", help="Validate and report changes without writing."
    )
    p_apply.add_argument(
        "--credentials-out",
        default=str(DEFAULT_CREDENTIALS_PATH),
        help="Gitignored file for generated local demo credentials.",
    )

    sub.add_parser(
        "verify-db",
        help="Inspect viora_demo state and verify DEMO-1 invariants (zero students, 16 offerings).",
    )

    p_verify_stu = sub.add_parser(
        "verify-student-invite",
        help="Attest local email ownership for a student invited via Principal dashboard so they can set a password at /login.",
    )
    p_verify_stu.add_argument("--email", required=True, help="Invited student email.")

    p_reset = sub.add_parser(
        "reset-passwords",
        help="Interactively set compliant memorable passwords for existing demo accounts and revoke prior sessions.",
    )
    p_reset.add_argument(
        "--email",
        action="append",
        help="Specific demo email(s) to update (defaults to all accounts in credentials file).",
    )
    p_reset.add_argument(
        "--credentials-out",
        default=str(DEFAULT_CREDENTIALS_PATH),
        help="Gitignored credentials file to synchronize.",
    )
    p_reset.add_argument(
        "--sync-from-credentials",
        action="store_true",
        help="Hash policy-compliant passwords already stored in credentials file without prompting.",
    )
    p_reset.add_argument(
        "--generate-noncompliant",
        action="store_true",
        help="When syncing, generate compliant passwords for entries shorter than 12 characters instead of failing.",
    )

    p_students = sub.add_parser(
        "seed-students",
        help="Idempotently provision mock student accounts, profiles, and Semester III enrolments in viora_demo.",
    )
    p_students.add_argument(
        "--per-section",
        type=int,
        default=10,
        help="Number of mock students per section A-D (default: 10).",
    )
    p_students.add_argument(
        "--credentials-out",
        default=str(DEFAULT_CREDENTIALS_PATH),
        help="Gitignored credentials file to update without overwriting staff entries.",
    )
    p_students.add_argument(
        "--password-env",
        default=None,
        help="Name of environment variable holding the common 12+ char student demo password.",
    )
    p_students.add_argument(
        "--generate-password",
        action="store_true",
        help="Generate a policy-compliant demonstration passphrase instead of prompting.",
    )
    p_students.add_argument(
        "--sync-passwords",
        action="store_true",
        help="Update existing seeded students' password hashes to match the supplied common password.",
    )
    p_students.add_argument(
        "--institution",
        default=DEFAULT_DEMO_INSTITUTION_NAME,
        help="Target demo institution name.",
    )
    p_students.add_argument(
        "--department",
        default=DEFAULT_DEMO_DEPARTMENT_NAME,
        help="Target demo department name.",
    )
    p_students.add_argument(
        "--programme",
        default=DEFAULT_DEMO_PROGRAMME_NAME,
        help="Target demo programme name.",
    )
    p_students.add_argument(
        "--academic-year",
        default=DEFAULT_DEMO_ACADEMIC_YEAR_NAME,
        help="Target demo academic year name.",
    )
    p_students.add_argument(
        "--semester",
        default=DEFAULT_DEMO_SEMESTER_NAME,
        help="Target demo semester name.",
    )
    p_students.add_argument(
        "--dry-run",
        action="store_true",
        help="Report planned student and enrolment changes without writing.",
    )

    args = parser.parse_args(argv)
    if args.cmd == "db-up":
        return cmd_db_up(args)
    if args.cmd == "apply":
        return cmd_apply(args)
    if args.cmd == "verify-db":
        return cmd_verify_db(args)
    if args.cmd == "verify-student-invite":
        return cmd_verify_student_invite(args)
    if args.cmd == "seed-students":
        return cmd_seed_students(args)
    if args.cmd == "reset-passwords":
        return cmd_reset_passwords(args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
