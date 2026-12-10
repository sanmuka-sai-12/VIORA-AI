"""Restricted-role PostgreSQL integration tests for full HOD departmental administration."""

import os
import secrets
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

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
from viora.identity.public import AuthService, IdentityAttributeKind, provision_account
from viora.institution.bootstrap import bootstrap_institution
from viora.main import create_app

from backend.tests.h2_support import activate_onboarded_fixture

pytestmark = pytest.mark.postgres
PASSWORD = SecretStr("hod workspace passphrase 42")
ORIGIN = "https://app.viora.example"


@dataclass(frozen=True)
class HodEnv:
    admin: Engine
    admin_db: Database
    app_db: Database
    app_url: str


@pytest.fixture(scope="module")
def env_hod() -> Iterator[HodEnv]:
    raw = os.environ.get("VIORA_TEST_DATABASE_URL")
    if not raw:
        pytest.skip("Dedicated viora_test database required")
    url = make_url(raw)
    if url.database != "viora_test":
        pytest.fail("Requires dedicated viora_test database")
    schema, role = f"hod_{uuid4().hex}", f"hod_app_{uuid4().hex}"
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
        yield HodEnv(admin, admin_db, app_db, app_url)
    finally:
        app_db.close()
        admin_db.close()
        with admin.begin() as conn:
            conn.execute(DropSchema(schema, cascade=True))
            conn.connection.driver_connection.execute(
                sql.SQL("DROP ROLE {}").format(sql.Identifier(role))
            )
        admin.dispose()


def _settings(env: HodEnv) -> Settings:
    return Settings(
        database_url=SecretStr(env.app_url),
        environment="test",
        cors_origins=(ORIGIN,),
        auth=AuthSettings(signing_key=SecretStr("h" * 64)),
    )


def _login_headers(auth: AuthService, email: str) -> dict[str, str]:
    pair = auth.login(IdentityAttributeKind.email, email, PASSWORD)
    return {"Authorization": f"Bearer {pair.access_token.get_secret_value()}"}


def _onboard_active(
    client: TestClient,
    auth: AuthService,
    *,
    tenant_id: UUID,
    headers: dict[str, str],
    email: str,
    display_name: str,
    role: str,
    department_id: str | None = None,
) -> UUID:
    payload: dict[str, object] = {
        "email": email,
        "display_name": display_name,
        "role": role,
    }
    if department_id is not None:
        payload["department_id"] = department_id
    res = client.post(
        f"/api/v1/tenants/{tenant_id}/memberships/onboard",
        headers=headers,
        json=payload,
    )
    assert res.status_code == 201, res.text
    uid = UUID(res.json()["member"]["user_id"])
    activate_onboarded_fixture(auth, email, PASSWORD)
    return uid


def test_hod_complete_departmental_administration_and_boundaries(env_hod: HodEnv) -> None:
    cfg = _settings(env_hod)
    auth = AuthService(env_hod.admin_db.sessions, cfg.auth)  # type: ignore[arg-type]

    owner = provision_account(
        env_hod.admin_db.sessions,
        email="principal@hodtest.edu",
        display_name="Principal",
        password=PASSWORD,
    )
    inst = bootstrap_institution(
        env_hod.admin_db.sessions,
        name="HOD Test Engineering College",
        owner_user_id=owner.user_id,
    )
    tenant_id = inst.tenant_id

    app = create_app(cfg, database=env_hod.app_db, auth_service=auth)
    with TestClient(app) as client:
        h_owner = _login_headers(auth, "principal@hodtest.edu")

        # Structural scaffold (Admin/Principal)
        campus_id = client.post(
            f"/api/v1/tenants/{tenant_id}/campuses",
            headers=h_owner,
            json={"name": "Main Campus"},
        ).json()["id"]
        dept_a = client.post(
            f"/api/v1/tenants/{tenant_id}/departments",
            headers=h_owner,
            json={"name": "CSE - AI&ML", "campus_id": campus_id},
        ).json()["id"]
        dept_b = client.post(
            f"/api/v1/tenants/{tenant_id}/departments",
            headers=h_owner,
            json={"name": "ECE", "campus_id": campus_id},
        ).json()["id"]
        prog_a = client.post(
            f"/api/v1/tenants/{tenant_id}/programmes",
            headers=h_owner,
            json={"name": "B.Tech AIML", "department_id": dept_a},
        ).json()["id"]
        prog_b = client.post(
            f"/api/v1/tenants/{tenant_id}/programmes",
            headers=h_owner,
            json={"name": "B.Tech ECE", "department_id": dept_b},
        ).json()["id"]
        yr_id = client.post(
            f"/api/v1/tenants/{tenant_id}/academic-years",
            headers=h_owner,
            json={"name": "2026-2027"},
        ).json()["id"]
        sem_id = client.post(
            f"/api/v1/tenants/{tenant_id}/semesters",
            headers=h_owner,
            json={"name": "Semester III", "academic_year_id": yr_id},
        ).json()["id"]
        sec_b = client.post(
            f"/api/v1/tenants/{tenant_id}/sections",
            headers=h_owner,
            json={"name": "ECE-A", "semester_id": sem_id, "programme_id": prog_b},
        ).json()["id"]
        sub_b = client.post(
            f"/api/v1/tenants/{tenant_id}/subjects",
            headers=h_owner,
            json={"name": "Signals & Systems", "department_id": dept_b},
        ).json()["id"]
        off_b = client.post(
            f"/api/v1/tenants/{tenant_id}/offerings",
            headers=h_owner,
            json={"name": "Signals - ECE-A", "section_id": sec_b, "subject_id": sub_b},
        ).json()["id"]

        # Members & HOD setup
        hod_a = _onboard_active(
            client,
            auth,
            tenant_id=tenant_id,
            headers=h_owner,
            email="hod-a@hodtest.edu",
            display_name="Dr. Sri Lakshmi",
            role="department_head",
            department_id=dept_a,
        )
        assert (
            client.post(
                f"/api/v1/tenants/{tenant_id}/departments/{dept_a}/heads",
                headers=h_owner,
                json={"user_id": str(hod_a)},
            ).status_code
            == 201
        )
        # Multi-role HOD who also teaches one Dept A offering (NOT the supervised offering!)
        client.post(
            f"/api/v1/tenants/{tenant_id}/memberships/{hod_a}/roles",
            headers=h_owner,
            json={"role": "subject_teacher"},
        )
        teacher_b = _onboard_active(
            client,
            auth,
            tenant_id=tenant_id,
            headers=h_owner,
            email="teacher-b@hodtest.edu",
            display_name="ECE Lecturer",
            role="subject_teacher",
            department_id=dept_b,
        )
        client.post(
            f"/api/v1/tenants/{tenant_id}/offerings/{off_b}/teachers",
            headers=h_owner,
            json={"user_id": str(teacher_b)},
        )
        stu_b = _onboard_active(
            client,
            auth,
            tenant_id=tenant_id,
            headers=h_owner,
            email="stu-b@hodtest.edu",
            display_name="ECE Student",
            role="student",
            department_id=dept_b,
        )
        client.post(
            f"/api/v1/tenants/{tenant_id}/offerings/{off_b}/enrolments",
            headers=h_owner,
            json={"user_id": str(stu_b)},
        )

        h_hod = _login_headers(auth, "hod-a@hodtest.edu")
        h_teacher_b = _login_headers(auth, "teacher-b@hodtest.edu")

        # 1. HOD can read calendar/programmes cleanly, cannot mutate institution/programme/calendar
        assert len(client.get(f"/api/v1/tenants/{tenant_id}/academic-years", headers=h_hod).json()["items"]) == 1
        assert len(client.get(f"/api/v1/tenants/{tenant_id}/semesters", headers=h_hod).json()["items"]) == 1
        assert len(client.get(f"/api/v1/tenants/{tenant_id}/programmes", headers=h_hod).json()["items"]) == 1
        assert client.post(f"/api/v1/tenants/{tenant_id}/academic-years", headers=h_hod, json={"name": "Hack"}).status_code == 403
        assert client.post(f"/api/v1/tenants/{tenant_id}/programmes", headers=h_hod, json={"name": "Hack", "department_id": dept_a}).status_code == 403

        # 2. HOD creates & manages Subject, Section, Offering within Dept A; blocked cross-dept
        sub_a_res = client.post(
            f"/api/v1/tenants/{tenant_id}/subjects",
            headers=h_hod,
            json={"name": "Computer Networks", "department_id": dept_a},
        )
        assert sub_a_res.status_code == 201, sub_a_res.text
        sub_a = sub_a_res.json()["id"]
        assert client.post(
            f"/api/v1/tenants/{tenant_id}/subjects",
            headers=h_hod,
            json={"name": "Unauthorized ECE", "department_id": dept_b},
        ).status_code == 403

        sec_a_res = client.post(
            f"/api/v1/tenants/{tenant_id}/sections",
            headers=h_hod,
            json={"name": "Section A", "semester_id": sem_id, "programme_id": prog_a},
        )
        assert sec_a_res.status_code == 201, sec_a_res.text
        sec_a = sec_a_res.json()["id"]
        # Departmentless or Dept B section blocked for HOD
        assert client.post(
            f"/api/v1/tenants/{tenant_id}/sections",
            headers=h_hod,
            json={"name": "Deptless", "semester_id": sem_id},
        ).status_code == 403
        assert client.post(
            f"/api/v1/tenants/{tenant_id}/sections",
            headers=h_hod,
            json={"name": "ECE-Z", "semester_id": sem_id, "programme_id": prog_b},
        ).status_code == 403

        off_a_res = client.post(
            f"/api/v1/tenants/{tenant_id}/offerings",
            headers=h_hod,
            json={"name": "Computer Networks - Section A", "section_id": sec_a, "subject_id": sub_a},
        )
        assert off_a_res.status_code == 201, off_a_res.text
        off_a = off_a_res.json()["id"]
        # Cross-dept offering rejected
        assert client.post(
            f"/api/v1/tenants/{tenant_id}/offerings",
            headers=h_hod,
            json={"name": "Cross-Dept", "section_id": sec_a, "subject_id": sub_b},
        ).status_code == 403

        # 3. HOD department-scoped onboarding + profile edits + escalation checks
        assert client.post(
            f"/api/v1/tenants/{tenant_id}/memberships/onboard",
            headers=h_hod,
            json={"email": "bad1@hodtest.edu", "display_name": "Bad Admin", "role": "institution_admin", "department_id": dept_a},
        ).status_code == 403
        assert client.post(
            f"/api/v1/tenants/{tenant_id}/memberships/onboard",
            headers=h_hod,
            json={"email": "bad2@hodtest.edu", "display_name": "Bad Dept B", "role": "student", "department_id": dept_b},
        ).status_code == 403

        fac_onboard = client.post(
            f"/api/v1/tenants/{tenant_id}/memberships/onboard",
            headers=h_hod,
            json={"email": "jyothi@hodtest.edu", "display_name": "Jyothi", "role": "subject_teacher", "department_id": dept_a},
        )
        assert fac_onboard.status_code == 201, fac_onboard.text
        fac_a = UUID(fac_onboard.json()["member"]["user_id"])
        # Invited Dept A faculty is visible and editable by HOD A before activation
        assert any(UUID(x["user_id"]) == fac_a for x in client.get(f"/api/v1/tenants/{tenant_id}/faculty", headers=h_hod).json()["items"])
        assert client.patch(
            f"/api/v1/tenants/{tenant_id}/faculty/{fac_a}/profile",
            headers=h_hod,
            json={"designation": "Assistant Professor"},
        ).status_code == 200
        # HOD cannot clear department_id or move to Dept B
        assert client.patch(
            f"/api/v1/tenants/{tenant_id}/faculty/{fac_a}/profile",
            headers=h_hod,
            json={"department_id": None},
        ).status_code == 403

        stu_onboard = client.post(
            f"/api/v1/tenants/{tenant_id}/memberships/onboard",
            headers=h_hod,
            json={"email": "aarav@hodtest.edu", "display_name": "Aarav", "role": "student", "department_id": dept_a},
        )
        assert stu_onboard.status_code == 201, stu_onboard.text
        stu_a = UUID(stu_onboard.json()["member"]["user_id"])
        assert client.patch(
            f"/api/v1/tenants/{tenant_id}/students/{stu_a}/profile",
            headers=h_hod,
            json={"roll_number": "24AIML001", "department_id": dept_a, "academic_year_id": yr_id, "semester_id": sem_id, "section_id": sec_a},
        ).status_code == 200
        assert any(UUID(x["user_id"]) == stu_a for x in client.get(f"/api/v1/tenants/{tenant_id}/students", headers=h_hod).json()["items"])

        # Activate faculty & student via normal local invitation completion
        activate_onboarded_fixture(auth, "jyothi@hodtest.edu", PASSWORD)
        activate_onboarded_fixture(auth, "aarav@hodtest.edu", PASSWORD)

        # Grant class_coordinator to Dept A faculty (allowed) & blocked on admin/Dept B
        assert client.post(
            f"/api/v1/tenants/{tenant_id}/memberships/{fac_a}/roles",
            headers=h_hod,
            json={"role": "class_coordinator"},
        ).status_code == 201
        assert client.post(
            f"/api/v1/tenants/{tenant_id}/memberships/{fac_a}/roles",
            headers=h_hod,
            json={"role": "institution_admin"},
        ).status_code == 403
        assert client.post(
            f"/api/v1/tenants/{tenant_id}/memberships/{teacher_b}/roles",
            headers=h_hod,
            json={"role": "class_coordinator"},
        ).status_code == 403

        # HOD assigns coordinator, teacher, and enrols Dept A student (blocked on Dept B student)
        assert client.post(f"/api/v1/tenants/{tenant_id}/sections/{sec_a}/coordinators", headers=h_hod, json={"user_id": str(fac_a)}).status_code == 201
        assert client.post(f"/api/v1/tenants/{tenant_id}/offerings/{off_a}/teachers", headers=h_hod, json={"user_id": str(fac_a)}).status_code == 201
        assert client.post(f"/api/v1/tenants/{tenant_id}/offerings/{off_a}/enrolments", headers=h_hod, json={"user_id": str(stu_a)}).status_code == 201
        assert client.post(f"/api/v1/tenants/{tenant_id}/offerings/{off_a}/enrolments", headers=h_hod, json={"user_id": str(stu_b)}).status_code == 403

        # 4. Classroom supervisory read-only checks (drafts & teacher mutations blocked)
        h_fac_a = _login_headers(auth, "jyothi@hodtest.edu")
        pub_src = client.post(
            f"/api/v1/tenants/{tenant_id}/offerings/{off_a}/sources",
            headers=h_fac_a,
            json={"title": "CN Unit 1 Notes", "input_format": "typed_notes", "content": "OSI layers overview " * 6, "origin_kind": "teacher_resource", "visibility": "offering_published"},
        )
        assert pub_src.status_code == 201, pub_src.text
        draft_src = client.post(
            f"/api/v1/tenants/{tenant_id}/offerings/{off_a}/sources",
            headers=h_fac_a,
            json={"title": "Private Teacher Draft", "input_format": "typed_notes", "content": "Secret draft notes " * 6, "origin_kind": "teacher_resource", "visibility": "teacher_only"},
        )
        assert draft_src.status_code == 201
        # Dept B published material must not leak to Dept A HOD
        client.post(
            f"/api/v1/tenants/{tenant_id}/offerings/{off_b}/sources",
            headers=h_teacher_b,
            json={"title": "ECE Signals Notes", "input_format": "typed_notes", "content": "Fourier transform " * 6, "origin_kind": "teacher_resource", "visibility": "offering_published"},
        )
        client.post(
            f"/api/v1/tenants/{tenant_id}/offerings/{off_a}/announcements",
            headers=h_fac_a,
            json={"title": "Welcome to CN", "body": "Lab starts Friday.", "pinned": True},
        )
        client.post(
            f"/api/v1/tenants/{tenant_id}/offerings/{off_b}/announcements",
            headers=h_teacher_b,
            json={"title": "ECE Hidden Announcement", "body": "ECE only.", "pinned": False},
        )

        # Offering sources returns published resource only, NOT private draft
        off_sources = client.get(f"/api/v1/tenants/{tenant_id}/offerings/{off_a}/sources", headers=h_hod)
        assert off_sources.status_code == 200
        assert [s["title"] for s in off_sources.json()["items"]] == ["CN Unit 1 Notes"]

        # HOD cannot impersonate classroom teacher to post announcements/materials/assessments
        assert client.post(f"/api/v1/tenants/{tenant_id}/offerings/{off_a}/announcements", headers=h_hod, json={"title": "Spoof", "body": "Nope"}).status_code == 403
        assert client.post(
            f"/api/v1/tenants/{tenant_id}/offerings/{off_a}/sources",
            headers=h_hod,
            json={"title": "Spoof", "input_format": "typed_notes", "content": "Spoof material content " * 5, "origin_kind": "teacher_resource", "visibility": "offering_published"},
        ).status_code == 403
        assert client.get(f"/api/v1/tenants/{tenant_id}/offerings/{off_b}/roster", headers=h_hod).status_code == 403

        # 5. Department overview, materials, announcements, and performance are strictly Dept A scoped
        ov = client.get(f"/api/v1/tenants/{tenant_id}/department-overview", headers=h_hod)
        assert ov.status_code == 200, ov.text
        ov_data = ov.json()
        assert ov_data["faculty_count"] == 2  # hod_a + fac_a
        assert ov_data["student_count"] == 1
        assert ov_data["sections_count"] == 1
        assert ov_data["subjects_count"] == 1
        assert ov_data["offerings_count"] == 1
        assert ov_data["coordinator_assignments_count"] == 1
        assert ov_data["teacher_assignments_count"] == 1
        assert ov_data["published_materials_count"] == 1
        assert ov_data["announcements_count"] == 1
        assert [s["name"] for s in ov_data["subjects"]] == ["Computer Networks"]

        mats = client.get(f"/api/v1/tenants/{tenant_id}/department-materials", headers=h_hod).json()["items"]
        assert [m["title"] for m in mats] == ["CN Unit 1 Notes"]
        anns = client.get(f"/api/v1/tenants/{tenant_id}/department-announcements", headers=h_hod).json()["items"]
        assert [a["title"] for a in anns] == ["Welcome to CN"]

        perf = client.get(f"/api/v1/tenants/{tenant_id}/department-performance", headers=h_hod)
        assert perf.status_code == 200
        assert perf.json()["total_offerings"] == 1
        assert [o["offering_name"] for o in perf.json()["offerings"]] == ["Computer Networks - Section A"]
