"""PostgreSQL integration tests for R5.1 official classroom assessments using restricted viora_app role."""

import os
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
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
ROOT = Path(__file__).resolve().parents[2]
PASSWORD = SecretStr("Viora-Test-Password-2026!")


@dataclass
class R51Env:
    admin: Engine
    admin_db: Database
    app_db: Database


def _admin_url() -> str:
    url = os.environ.get("VIORA_TEST_DATABASE_URL")
    if not url:
        pytest.skip("VIORA_TEST_DATABASE_URL is required for PostgreSQL R5.1 tests")
    return url


def _app_url(admin_url: str, role: str, password: str, schema: str) -> str:
    return (
        make_url(admin_url)
        .set(
            username=role,
            password=password,
            query={"options": f"-csearch_path={schema}"},
        )
        .render_as_string(hide_password=False)
    )


@pytest.fixture
def env_r51() -> Iterator[R51Env]:
    admin_url = _admin_url()
    schema = f"r51_{uuid4().hex}"
    app_role = f"viora_app_{uuid4().hex[:8]}"
    app_password = f"pw_{uuid4().hex}"

    root_engine = create_engine(admin_url)
    with root_engine.begin() as conn:
        conn.execute(CreateSchema(schema))
        conn.execute(
            text(
                f"CREATE ROLE {app_role} LOGIN PASSWORD '{app_password}' "
                "NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION NOINHERIT"
            )
        )

    schema_admin_url = (
        make_url(admin_url)
        .set(query={"options": f"-csearch_path={schema}"})
        .render_as_string(hide_password=False)
    )
    cfg = Config(str(ROOT / "alembic.ini"))
    prev_mig_url = os.environ.get("MIGRATION_DATABASE_URL")
    os.environ["MIGRATION_DATABASE_URL"] = schema_admin_url
    try:
        command.upgrade(cfg, "head")
    finally:
        if prev_mig_url is None:
            os.environ.pop("MIGRATION_DATABASE_URL", None)
        else:
            os.environ["MIGRATION_DATABASE_URL"] = prev_mig_url

    admin_engine = create_engine(schema_admin_url)
    with admin_engine.begin() as conn:
        grant_application_privileges(conn, app_role, schema)

    app_url = _app_url(admin_url, app_role, app_password, schema)
    admin_db = Database(Settings(database_url=SecretStr(schema_admin_url)))
    app_db = Database(Settings(database_url=SecretStr(app_url)))
    try:
        yield R51Env(admin=admin_engine, admin_db=admin_db, app_db=app_db)
    finally:
        app_db.close()
        admin_db.close()
        admin_engine.dispose()
        with root_engine.begin() as conn:
            conn.execute(DropSchema(schema, cascade=True))
            conn.execute(text(f"DROP ROLE IF EXISTS {app_role}"))
        root_engine.dispose()


def _settings(env: R51Env) -> Settings:
    return Settings(
        environment="test",
        database_url=SecretStr(
            env.app_db.engine.url.render_as_string(hide_password=False)
        ),
        auth=AuthSettings(
            signing_key=SecretStr("r51-test-signing-key-32-bytes-minimum-key!!"),
        ),
    )


def _login_headers(auth: AuthService, email: str) -> dict[str, str]:
    try:
        pair = auth.login(IdentityAttributeKind.email, email, PASSWORD)
    except AuthFailure:
        activate_onboarded_fixture(auth, email, PASSWORD)
        pair = auth.login(IdentityAttributeKind.email, email, PASSWORD)
    return {"Authorization": f"Bearer {pair.access_token.get_secret_value()}"}


def test_r51_official_assessments_lifecycle_immutability_and_answer_key_protection(
    env_r51: R51Env,
) -> None:
    cfg = _settings(env_r51)
    auth = AuthService(env_r51.admin_db.sessions, cfg.auth)  # type: ignore[arg-type]

    owner = provision_account(
        env_r51.admin_db.sessions,
        email="owner@r51.edu",
        display_name="College Head",
        password=PASSWORD,
    )
    tenant = bootstrap_institution(
        env_r51.admin_db.sessions, name="R51 Institute", owner_user_id=owner.user_id
    ).tenant_id

    with TestClient(create_app(settings=cfg, database=env_r51.app_db)) as client:
        hdr = _login_headers(auth, "owner@r51.edu")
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
        sec_id = client.post(
            f"/api/v1/tenants/{tenant}/sections",
            headers=hdr,
            json={"name": "CSE-A", "semester_id": sem_id},
        ).json()["id"]
        subj1 = client.post(
            f"/api/v1/tenants/{tenant}/subjects",
            headers=hdr,
            json={"name": "Operating Systems", "department_id": dept_id},
        ).json()["id"]
        subj2 = client.post(
            f"/api/v1/tenants/{tenant}/subjects",
            headers=hdr,
            json={"name": "Databases", "department_id": dept_id},
        ).json()["id"]
        off1 = client.post(
            f"/api/v1/tenants/{tenant}/offerings",
            headers=hdr,
            json={
                "name": "OS — CSE-A",
                "section_id": sec_id,
                "subject_id": subj1,
            },
        ).json()["id"]
        off2 = client.post(
            f"/api/v1/tenants/{tenant}/offerings",
            headers=hdr,
            json={
                "name": "DB — CSE-A",
                "section_id": sec_id,
                "subject_id": subj2,
            },
        ).json()["id"]

        t1_id = client.post(
            f"/api/v1/tenants/{tenant}/memberships/onboard",
            headers=hdr,
            json={
                "email": "t1@r51.edu",
                "display_name": "Prof. Silberschatz",
                "role": "subject_teacher",
                "initial_password": PASSWORD.get_secret_value(),
            },
        ).json()["member"]["user_id"]
        t2_id = client.post(
            f"/api/v1/tenants/{tenant}/memberships/onboard",
            headers=hdr,
            json={
                "email": "t2@r51.edu",
                "display_name": "Prof. Codd",
                "role": "subject_teacher",
                "initial_password": PASSWORD.get_secret_value(),
            },
        ).json()["member"]["user_id"]
        student_id = client.post(
            f"/api/v1/tenants/{tenant}/memberships/onboard",
            headers=hdr,
            json={
                "email": "student@r51.edu",
                "display_name": "Aarav Sharma",
                "role": "student",
                "initial_password": PASSWORD.get_secret_value(),
            },
        ).json()["member"]["user_id"]

        for fixture_email in ("t1@r51.edu", "t2@r51.edu", "student@r51.edu"):
            activate_onboarded_fixture(auth, fixture_email, PASSWORD)

        assert (
            client.post(
                f"/api/v1/tenants/{tenant}/offerings/{off1}/teachers",
                headers=hdr,
                json={"user_id": t1_id},
            ).status_code
            == 201
        )
        assert (
            client.post(
                f"/api/v1/tenants/{tenant}/offerings/{off2}/teachers",
                headers=hdr,
                json={"user_id": t2_id},
            ).status_code
            == 201
        )
        assert (
            client.post(
                f"/api/v1/tenants/{tenant}/offerings/{off1}/enrolments",
                headers=hdr,
                json={"user_id": student_id},
            ).status_code
            == 201
        )

        t1_hdr = _login_headers(auth, "t1@r51.edu")
        t2_hdr = _login_headers(auth, "t2@r51.edu")
        stu_hdr = _login_headers(auth, "student@r51.edu")

        avail_from = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
        avail_until = (datetime.now(UTC) + timedelta(hours=3)).isoformat()

        # 1. Assigned teacher creates draft assessment with MCQ, short-answer, and descriptive questions
        create_res = client.post(
            f"/api/v1/tenants/{tenant}/offerings/{off1}/assessments",
            headers=t1_hdr,
            json={
                "kind": "quiz",
                "title": "Midterm Quiz 1: Process Synchronization",
                "instructions": "Answer all questions concisely.",
                "duration_minutes": 45,
                "available_from": avail_from,
                "available_until": avail_until,
                "questions": [
                    {
                        "question_id": "q1",
                        "order_index": 0,
                        "question_type": "mcq",
                        "prompt": "Which primitive prevents busy waiting using a sleep/wakeup queue?",
                        "marks": 2,
                        "options": [
                            {"option_id": "a", "text": "Spinlock"},
                            {"option_id": "b", "text": "Semaphore"},
                            {"option_id": "c", "text": "Test-and-Set"},
                        ],
                        "correct_option_id": "b",
                        "explanation": "Semaphores block waiting processes instead of spinning.",
                    },
                    {
                        "question_id": "q2",
                        "order_index": 1,
                        "question_type": "short_answer",
                        "prompt": "Name the four Coffman conditions for deadlock.",
                        "marks": 4,
                        "answer_key": "Mutual exclusion, hold and wait, no preemption, circular wait.",
                    },
                    {
                        "question_id": "q3",
                        "order_index": 2,
                        "question_type": "descriptive",
                        "prompt": "Explain how priority inheritance mitigates priority inversion.",
                        "marks": 10,
                        "answer_key": "Low-priority lock holder temporarily inherits highest waiting priority.",
                    },
                ],
            },
        )
        assert create_res.status_code == 201, create_res.text
        created = create_res.json()
        aid = created["id"]
        assert created["status"] == "draft"
        assert created["total_marks"] == 16.0
        assert len(created["draft_questions"]) == 3
        assert created["draft_questions"][0]["correct_option_id"] == "b"

        # Unassigned teacher (t2) and student CANNOT see draft assessment
        assert (
            client.post(
                f"/api/v1/tenants/{tenant}/offerings/{off1}/assessments",
                headers=t2_hdr,
                json={"kind": "quiz", "title": "Unauthorized"},
            ).status_code
            == 403
        )
        assert (
            client.get(
                f"/api/v1/tenants/{tenant}/assessments/{aid}", headers=t2_hdr
            ).status_code
            == 403
        )
        assert (
            client.get(
                f"/api/v1/tenants/{tenant}/assessments/{aid}", headers=stu_hdr
            ).status_code
            == 403
        )
        stu_list_draft = client.get(
            f"/api/v1/tenants/{tenant}/offerings/{off1}/assessments", headers=stu_hdr
        )
        assert stu_list_draft.status_code == 200
        assert stu_list_draft.json()["items"] == []

        # 2. Publish assessment -> creates immutable version 1
        pub_res = client.post(
            f"/api/v1/tenants/{tenant}/assessments/{aid}/publish",
            headers=t1_hdr,
        )
        assert pub_res.status_code == 200, pub_res.text
        pub = pub_res.json()
        assert pub["status"] == "published"
        assert pub["latest_published_version"] == 1
        assert len(pub["versions"]) == 1

        # Enrolled student sees published assessment WITHOUT answer keys or draft questions
        stu_list_pub = client.get(
            f"/api/v1/tenants/{tenant}/offerings/{off1}/assessments", headers=stu_hdr
        )
        assert stu_list_pub.status_code == 200
        assert len(stu_list_pub.json()["items"]) == 1

        stu_detail = client.get(
            f"/api/v1/tenants/{tenant}/assessments/{aid}", headers=stu_hdr
        )
        assert stu_detail.status_code == 200, stu_detail.text
        sdata = stu_detail.json()
        assert sdata["draft_questions"] == []
        assert sdata["versions"] == []
        assert len(sdata["published_questions"]) == 3
        for q in sdata["published_questions"]:
            assert "correct_option_id" not in q
            assert "answer_key" not in q
            assert "explanation" not in q

        # 3. Teacher edits draft after publication -> immutable published version 1 stays unchanged for student!
        patch_res = client.patch(
            f"/api/v1/tenants/{tenant}/assessments/{aid}",
            headers=t1_hdr,
            json={
                "title": "Midterm Quiz 1 (Draft v2)",
                "questions": [
                    {
                        "question_id": "q1",
                        "order_index": 0,
                        "question_type": "mcq",
                        "prompt": "Updated draft question?",
                        "marks": 5,
                        "options": [
                            {"option_id": "a", "text": "Yes"},
                            {"option_id": "b", "text": "No"},
                        ],
                        "correct_option_id": "a",
                    }
                ],
            },
        )
        assert patch_res.status_code == 200, patch_res.text
        assert patch_res.json()["total_marks"] == 5.0
        assert len(patch_res.json()["published_questions"]) == 3

        stu_still_v1 = client.get(
            f"/api/v1/tenants/{tenant}/assessments/{aid}", headers=stu_hdr
        ).json()
        assert stu_still_v1["title"] == "Midterm Quiz 1: Process Synchronization"
        assert stu_still_v1["total_marks"] == 16.0
        assert len(stu_still_v1["published_questions"]) == 3

        # 4. Withdraw assessment -> student immediately loses access (403)
        wd_res = client.post(
            f"/api/v1/tenants/{tenant}/assessments/{aid}/withdraw",
            headers=t1_hdr,
        )
        assert wd_res.status_code == 200
        assert wd_res.json()["status"] == "withdrawn"
        assert (
            client.get(
                f"/api/v1/tenants/{tenant}/assessments/{aid}", headers=stu_hdr
            ).status_code
            == 403
        )
        assert (
            client.get(
                f"/api/v1/tenants/{tenant}/offerings/{off1}/assessments",
                headers=stu_hdr,
            ).json()["items"]
            == []
        )

        # Student in un-enrolled offering off2 is denied
        assert (
            client.get(
                f"/api/v1/tenants/{tenant}/offerings/{off2}/assessments",
                headers=stu_hdr,
            ).status_code
            == 403
        )
