"""Live PostgreSQL integration tests for R4.2 independent faculty responsibilities, rosters, and revocation."""

import os
import secrets
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from psycopg import sql
from pydantic import SecretStr
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.schema import CreateSchema, DropSchema
from viora.config import AuthSettings, Settings
from viora.database_roles import grant_application_privileges
from viora.db import Database
from viora.identity.auth import AuthFailure
from viora.identity.public import AuthService, IdentityAttributeKind, provision_account
from viora.institution.bootstrap import bootstrap_institution
from viora.main import create_app

from backend.tests.h2_support import activate_onboarded_fixture

pytestmark = pytest.mark.postgres
PASSWORD = SecretStr("r42 integration passphrase 42")
ORIGIN = "https://app.viora.example"


@dataclass(frozen=True)
class R42Env:
    admin: Engine
    admin_db: Database
    app_db: Database
    app_url: str


@pytest.fixture(scope="module")
def env_r42() -> Iterator[R42Env]:
    raw = os.environ.get("VIORA_TEST_DATABASE_URL")
    if not raw:
        pytest.skip("Dedicated viora_test database required")
    url = make_url(raw)
    if url.database != "viora_test":
        pytest.fail("Requires dedicated viora_test database")
    schema, role = f"r42_{uuid4().hex}", f"r42_app_{uuid4().hex}"
    password = secrets.token_urlsafe(32)
    scoped = url.update_query_dict({"options": f"-csearch_path={schema}"})
    scoped_str = scoped.render_as_string(hide_password=False)
    app_url = scoped.set(username=role, password=password).render_as_string(
        hide_password=False
    )
    admin = create_engine(scoped)
    admin_db = Database(Settings(database_url=SecretStr(scoped_str)))
    app_db = Database(Settings(database_url=SecretStr(app_url)))
    with admin.begin() as conn:
        conn.execute(CreateSchema(schema))
        conn.connection.driver_connection.execute(
            sql.SQL(
                "CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOINHERIT"
            ).format(sql.Identifier(role), sql.Literal(password))
        )
    try:
        with pytest.MonkeyPatch.context() as mp:
            mp.setenv("DATABASE_URL", scoped_str)
            mp.setenv("MIGRATION_DATABASE_URL", scoped_str)
            cfg = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
            command.upgrade(cfg, "head")
            command.check(cfg)
        with admin.begin() as conn:
            conn.execute(text("REVOKE CREATE ON SCHEMA public FROM PUBLIC"))
            grant_application_privileges(conn, role, schema)
        yield R42Env(admin, admin_db, app_db, app_url)
    finally:
        app_db.close()
        admin_db.close()
        with admin.begin() as conn:
            conn.execute(DropSchema(schema, cascade=True))
            conn.connection.driver_connection.execute(
                sql.SQL("DROP ROLE {}").format(sql.Identifier(role))
            )
        admin.dispose()


def _settings(env: R42Env) -> Settings:
    return Settings(
        database_url=SecretStr(env.app_url),
        environment="test",
        cors_origins=(ORIGIN,),
        auth=AuthSettings(signing_key=SecretStr("t" * 64)),
    )


def _login_headers(auth: AuthService, email: str) -> dict[str, str]:
    try:
        pair = auth.login(IdentityAttributeKind.email, email, PASSWORD)
    except AuthFailure:
        activate_onboarded_fixture(auth, email, PASSWORD)
        pair = auth.login(IdentityAttributeKind.email, email, PASSWORD)
    return {"Authorization": f"Bearer {pair.access_token.get_secret_value()}"}


def test_r4_2_independent_responsibilities_rosters_and_revocation(
    env_r42: R42Env,
) -> None:
    cfg = _settings(env_r42)
    auth = AuthService(env_r42.admin_db.sessions, cfg.auth)  # type: ignore[arg-type]

    owner = provision_account(
        env_r42.admin_db.sessions,
        email="owner@r42.edu",
        display_name="College Head",
        password=PASSWORD,
    )
    tenant = bootstrap_institution(
        env_r42.admin_db.sessions, name="R42 Institute", owner_user_id=owner.user_id
    ).tenant_id

    with TestClient(create_app(settings=cfg, database=env_r42.app_db)) as client:
        hdr = _login_headers(auth, "owner@r42.edu")

        dept_id = client.post(
            f"/api/v1/tenants/{tenant}/departments",
            headers=hdr,
            json={"name": "Computer Science"},
        ).json()["id"]
        year_id = client.post(
            f"/api/v1/tenants/{tenant}/academic-years",
            headers=hdr,
            json={"name": "2026-2027"},
        ).json()["id"]
        sem_id = client.post(
            f"/api/v1/tenants/{tenant}/semesters",
            headers=hdr,
            json={"name": "Semester 1", "academic_year_id": year_id},
        ).json()["id"]
        sec_a_id = client.post(
            f"/api/v1/tenants/{tenant}/sections",
            headers=hdr,
            json={"name": "CSE-A", "semester_id": sem_id},
        ).json()["id"]
        sec_b_id = client.post(
            f"/api/v1/tenants/{tenant}/sections",
            headers=hdr,
            json={"name": "CSE-B", "semester_id": sem_id},
        ).json()["id"]
        subj_id = client.post(
            f"/api/v1/tenants/{tenant}/subjects",
            headers=hdr,
            json={"name": "Algorithms", "department_id": dept_id},
        ).json()["id"]
        off_b_id = client.post(
            f"/api/v1/tenants/{tenant}/offerings",
            headers=hdr,
            json={
                "name": "Algorithms — CSE-B",
                "section_id": sec_b_id,
                "subject_id": subj_id,
            },
        ).json()["id"]

        # Onboard one faculty member and 3 students (2 in CSE-A, 1 in CSE-B)
        fac_id = client.post(
            f"/api/v1/tenants/{tenant}/memberships/onboard",
            headers=hdr,
            json={
                "email": "faculty@r42.edu",
                "display_name": "Prof. Alan Turing",
                "role": "subject_teacher",
                "initial_password": PASSWORD.get_secret_value(),
            },
        ).json()["member"]["user_id"]

        stu_a2 = client.post(
            f"/api/v1/tenants/{tenant}/memberships/onboard",
            headers=hdr,
            json={
                "email": "a2@r42.edu",
                "display_name": "Zara Khan",
                "role": "student",
                "initial_password": PASSWORD.get_secret_value(),
            },
        ).json()["member"]["user_id"]
        stu_a1 = client.post(
            f"/api/v1/tenants/{tenant}/memberships/onboard",
            headers=hdr,
            json={
                "email": "a1@r42.edu",
                "display_name": "Aarav Rao",
                "role": "student",
                "initial_password": PASSWORD.get_secret_value(),
            },
        ).json()["member"]["user_id"]
        stu_b1 = client.post(
            f"/api/v1/tenants/{tenant}/memberships/onboard",
            headers=hdr,
            json={
                "email": "b1@r42.edu",
                "display_name": "Meera Iyer",
                "role": "student",
                "initial_password": PASSWORD.get_secret_value(),
            },
        ).json()["member"]["user_id"]

        for fixture_email in (
            "faculty@r42.edu",
            "a2@r42.edu",
            "a1@r42.edu",
            "b1@r42.edu",
        ):
            activate_onboarded_fixture(auth, fixture_email, PASSWORD)

        assert (
            client.patch(
                f"/api/v1/tenants/{tenant}/students/{stu_a2}/profile",
                headers=hdr,
                json={"roll_number": "CS-002", "section_id": sec_a_id},
            ).status_code
            == 200
        )
        assert (
            client.patch(
                f"/api/v1/tenants/{tenant}/students/{stu_a1}/profile",
                headers=hdr,
                json={"roll_number": "CS-001", "section_id": sec_a_id},
            ).status_code
            == 200
        )
        assert (
            client.patch(
                f"/api/v1/tenants/{tenant}/students/{stu_b1}/profile",
                headers=hdr,
                json={"roll_number": "CS-101", "section_id": sec_b_id},
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/v1/tenants/{tenant}/offerings/{off_b_id}/enrolments",
                headers=hdr,
                json={"user_id": stu_b1},
            ).status_code
            == 201
        )

        # Grant class_coordinator to same faculty account & assign homeroom CSE-A + teaching offering CSE-B
        assert (
            client.post(
                f"/api/v1/tenants/{tenant}/memberships/{fac_id}/roles",
                headers=hdr,
                json={"role": "class_coordinator"},
            ).status_code
            == 201
        )
        assert (
            client.post(
                f"/api/v1/tenants/{tenant}/sections/{sec_a_id}/coordinators",
                headers=hdr,
                json={"user_id": fac_id},
            ).status_code
            == 201
        )
        assert (
            client.post(
                f"/api/v1/tenants/{tenant}/offerings/{off_b_id}/teachers",
                headers=hdr,
                json={"user_id": fac_id},
            ).status_code
            == 201
        )

        fac_hdr = _login_headers(auth, "faculty@r42.edu")

        # 1. Responsibilities reflect both independent assignments
        resp = client.get(
            f"/api/v1/tenants/{tenant}/my-responsibilities", headers=fac_hdr
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert [s["section_id"] for s in body["homeroom_sections"]] == [sec_a_id]
        assert [o["offering_id"] for o in body["teaching_offerings"]] == [off_b_id]

        # 2. My Class roster is ordered by roll number (CS-001 before CS-002)
        roster_a = client.get(
            f"/api/v1/tenants/{tenant}/sections/{sec_a_id}/roster", headers=fac_hdr
        )
        assert roster_a.status_code == 200, roster_a.text
        assert [s["roll_number"] for s in roster_a.json()["items"]] == [
            "CS-001",
            "CS-002",
        ]

        # Unassigned section roster is denied
        assert (
            client.get(
                f"/api/v1/tenants/{tenant}/sections/{sec_b_id}/roster", headers=fac_hdr
            ).status_code
            == 403
        )

        # 3. My Teaching Subjects roster returns enrolled student
        roster_off = client.get(
            f"/api/v1/tenants/{tenant}/offerings/{off_b_id}/roster", headers=fac_hdr
        )
        assert roster_off.status_code == 200, roster_off.text
        assert [s["display_name"] for s in roster_off.json()["items"]] == ["Meera Iyer"]

        # 4. Assignment-scoped student profile access:
        # Allowed for homeroom student (stu_a1) and taught student (stu_b1)
        assert (
            client.get(
                f"/api/v1/tenants/{tenant}/students/{stu_a1}", headers=fac_hdr
            ).status_code
            == 200
        )
        assert (
            client.get(
                f"/api/v1/tenants/{tenant}/students/{stu_b1}", headers=fac_hdr
            ).status_code
            == 200
        )

        # 5. Revoke homeroom CSE-A ONLY -> immediate 403 on CSE-A roster & stu_a1 profile,
        # while teaching offering CSE-B & stu_b1 remain intact!
        assert (
            client.post(
                f"/api/v1/tenants/{tenant}/sections/{sec_a_id}/coordinators/{fac_id}/revoke",
                headers=hdr,
            ).status_code
            == 200
        )
        resp_after = client.get(
            f"/api/v1/tenants/{tenant}/my-responsibilities", headers=fac_hdr
        ).json()
        assert resp_after["homeroom_sections"] == []
        assert [o["offering_id"] for o in resp_after["teaching_offerings"]] == [
            off_b_id
        ]
        assert (
            client.get(
                f"/api/v1/tenants/{tenant}/sections/{sec_a_id}/roster", headers=fac_hdr
            ).status_code
            == 403
        )
        assert (
            client.get(
                f"/api/v1/tenants/{tenant}/students/{stu_a1}", headers=fac_hdr
            ).status_code
            == 403
        )
        assert (
            client.get(
                f"/api/v1/tenants/{tenant}/students/{stu_b1}", headers=fac_hdr
            ).status_code
            == 200
        )
