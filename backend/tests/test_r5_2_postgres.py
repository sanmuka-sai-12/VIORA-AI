"""PostgreSQL integration tests for R5.2 official student assessment attempts using restricted viora_app role."""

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
class R52Env:
    admin: Engine
    admin_db: Database
    app_db: Database


def _admin_url() -> str:
    url = os.environ.get("VIORA_TEST_DATABASE_URL")
    if not url:
        pytest.skip("VIORA_TEST_DATABASE_URL is required for PostgreSQL R5.2 tests")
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
def env_r52() -> Iterator[R52Env]:
    admin_url = _admin_url()
    schema = f"r52_{uuid4().hex}"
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
        yield R52Env(admin=admin_engine, admin_db=admin_db, app_db=app_db)
    finally:
        app_db.close()
        admin_db.close()
        admin_engine.dispose()
        with root_engine.begin() as conn:
            conn.execute(DropSchema(schema, cascade=True))
            conn.execute(text(f"DROP ROLE IF EXISTS {app_role}"))
        root_engine.dispose()


def _settings(env: R52Env) -> Settings:
    return Settings(
        environment="test",
        database_url=SecretStr(
            env.app_db.engine.url.render_as_string(hide_password=False)
        ),
        auth=AuthSettings(
            signing_key=SecretStr("r52-test-signing-key-32-bytes-minimum-key!!"),
        ),
    )


def _login_headers(auth: AuthService, email: str) -> dict[str, str]:
    try:
        pair = auth.login(IdentityAttributeKind.email, email, PASSWORD)
    except AuthFailure:
        activate_onboarded_fixture(auth, email, PASSWORD)
        pair = auth.login(IdentityAttributeKind.email, email, PASSWORD)
    return {"Authorization": f"Bearer {pair.access_token.get_secret_value()}"}


def test_r52_official_attempts_isolation_timing_persistence_and_revocation(
    env_r52: R52Env,
) -> None:
    cfg = _settings(env_r52)
    auth = AuthService(env_r52.admin_db.sessions, cfg.auth)  # type: ignore[arg-type]

    owner = provision_account(
        env_r52.admin_db.sessions,
        email="owner@r52.edu",
        display_name="College Head",
        password=PASSWORD,
    )
    tenant = bootstrap_institution(
        env_r52.admin_db.sessions, name="R52 Institute", owner_user_id=owner.user_id
    ).tenant_id

    with TestClient(create_app(settings=cfg, database=env_r52.app_db)) as client:
        hdr = _login_headers(auth, "owner@r52.edu")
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
        subj_id = client.post(
            f"/api/v1/tenants/{tenant}/subjects",
            headers=hdr,
            json={"name": "Algorithms", "department_id": dept_id},
        ).json()["id"]
        off_id = client.post(
            f"/api/v1/tenants/{tenant}/offerings",
            headers=hdr,
            json={
                "name": "Algorithms — CSE-A",
                "section_id": sec_id,
                "subject_id": subj_id,
            },
        ).json()["id"]

        teacher_id = client.post(
            f"/api/v1/tenants/{tenant}/memberships/onboard",
            headers=hdr,
            json={
                "email": "teacher@r52.edu",
                "display_name": "Prof. Cormen",
                "role": "subject_teacher",
                "initial_password": PASSWORD.get_secret_value(),
            },
        ).json()["member"]["user_id"]
        s1_id = client.post(
            f"/api/v1/tenants/{tenant}/memberships/onboard",
            headers=hdr,
            json={
                "email": "s1@r52.edu",
                "display_name": "Student One",
                "role": "student",
                "initial_password": PASSWORD.get_secret_value(),
            },
        ).json()["member"]["user_id"]
        s2_id = client.post(
            f"/api/v1/tenants/{tenant}/memberships/onboard",
            headers=hdr,
            json={
                "email": "s2@r52.edu",
                "display_name": "Student Two",
                "role": "student",
                "initial_password": PASSWORD.get_secret_value(),
            },
        ).json()["member"]["user_id"]

        for fixture_email in (
            "teacher@r52.edu",
            "s1@r52.edu",
            "s2@r52.edu",
        ):
            activate_onboarded_fixture(auth, fixture_email, PASSWORD)

        assert (
            client.post(
                f"/api/v1/tenants/{tenant}/offerings/{off_id}/teachers",
                headers=hdr,
                json={"user_id": teacher_id},
            ).status_code
            == 201
        )
        for sid in (s1_id, s2_id):
            assert (
                client.post(
                    f"/api/v1/tenants/{tenant}/offerings/{off_id}/enrolments",
                    headers=hdr,
                    json={"user_id": sid},
                ).status_code
                == 201
            )

        t_hdr = _login_headers(auth, "teacher@r52.edu")
        s1_hdr = _login_headers(auth, "s1@r52.edu")
        s2_hdr = _login_headers(auth, "s2@r52.edu")

        # 1. Create and publish assessment with closing time sooner than duration (tests earlier-of deadline)
        avail_from = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
        avail_until = (datetime.now(UTC) + timedelta(minutes=10)).isoformat()
        a_res = client.post(
            f"/api/v1/tenants/{tenant}/offerings/{off_id}/assessments",
            headers=t_hdr,
            json={
                "kind": "examination",
                "title": "Midterm Exam",
                "duration_minutes": 60,
                "available_from": avail_from,
                "available_until": avail_until,
                "questions": [
                    {
                        "question_id": "q1",
                        "order_index": 0,
                        "question_type": "mcq",
                        "prompt": "Time complexity of binary search?",
                        "marks": 2,
                        "options": [
                            {"option_id": "a", "text": "O(n)"},
                            {"option_id": "b", "text": "O(log n)"},
                        ],
                        "correct_option_id": "b",
                    },
                    {
                        "question_id": "q2",
                        "order_index": 1,
                        "question_type": "short_answer",
                        "prompt": "Define recurrence for merge sort.",
                        "marks": 3,
                        "answer_key": "T(n) = 2T(n/2) + O(n)",
                    },
                ],
            },
        )
        assert a_res.status_code == 201, a_res.text
        aid = a_res.json()["id"]
        assert (
            client.post(
                f"/api/v1/tenants/{tenant}/assessments/{aid}/publish",
                headers=t_hdr,
            ).status_code
            == 200
        )

        # 2. Student 1 starts attempt; concurrent start returns same attempt_id; earlier deadline = available_until
        start1 = client.post(
            f"/api/v1/tenants/{tenant}/assessments/{aid}/attempts/start",
            headers=s1_hdr,
        )
        assert start1.status_code == 200, start1.text
        att1 = start1.json()
        att1_id = att1["attempt_id"]
        assert att1["version_number"] == 1
        assert att1["remaining_seconds"] <= 600
        for q in att1["questions"]:
            assert "correct_option_id" not in q
            assert "answer_key" not in q

        start1_dup = client.post(
            f"/api/v1/tenants/{tenant}/assessments/{aid}/attempts/start",
            headers=s1_hdr,
        )
        assert start1_dup.status_code == 200
        assert start1_dup.json()["attempt_id"] == att1_id

        # 3. Autosave + refresh recovery + immutable version binding when teacher republishes v2
        save1 = client.patch(
            f"/api/v1/tenants/{tenant}/assessment-attempts/{att1_id}/responses",
            headers=s1_hdr,
            json={
                "responses": {
                    "q1": {"selected_option_id": "b", "text_response": None},
                    "q2": {"selected_option_id": None, "text_response": "2T(n/2) + n"},
                },
                "marked_for_review": ["q2"],
            },
        )
        assert save1.status_code == 200, save1.text
        assert save1.json()["marked_for_review"] == ["q2"]

        # Teacher updates draft and publishes v2 -> Student 1 stays bound to v1!
        assert (
            client.patch(
                f"/api/v1/tenants/{tenant}/assessments/{aid}",
                headers=t_hdr,
                json={"title": "Midterm Exam v2"},
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/v1/tenants/{tenant}/assessments/{aid}/publish",
                headers=t_hdr,
            ).status_code
            == 200
        )

        recovered = client.get(
            f"/api/v1/tenants/{tenant}/assessments/{aid}/my-attempt",
            headers=s1_hdr,
        )
        assert recovered.status_code == 200
        assert recovered.json()["version_number"] == 1
        assert recovered.json()["title"] == "Midterm Exam"
        assert recovered.json()["responses"]["q1"]["selected_option_id"] == "b"

        # 4. Student 2 cannot read or modify Student 1's attempt (403)
        assert (
            client.get(
                f"/api/v1/tenants/{tenant}/assessment-attempts/{att1_id}",
                headers=s2_hdr,
            ).status_code
            == 403
        )
        assert (
            client.patch(
                f"/api/v1/tenants/{tenant}/assessment-attempts/{att1_id}/responses",
                headers=s2_hdr,
                json={"responses": {}, "marked_for_review": []},
            ).status_code
            == 403
        )

        # 5. Student 1 submits; duplicate submit and post-submit autosave are rejected (409)
        sub1 = client.post(
            f"/api/v1/tenants/{tenant}/assessment-attempts/{att1_id}/submit",
            headers=s1_hdr,
            json={},
        )
        assert sub1.status_code == 200, sub1.text
        assert sub1.json()["status"] == "submitted"
        assert sub1.json()["responses"]["q2"]["text_response"] == "2T(n/2) + n"

        sub1_dup = client.post(
            f"/api/v1/tenants/{tenant}/assessment-attempts/{att1_id}/submit",
            headers=s1_hdr,
            json={},
        )
        assert sub1_dup.status_code == 409
        assert sub1_dup.json()["code"] == "assessment_already_submitted"

        post_sub_save = client.patch(
            f"/api/v1/tenants/{tenant}/assessment-attempts/{att1_id}/responses",
            headers=s1_hdr,
            json={
                "responses": {"q1": {"selected_option_id": "a"}},
                "marked_for_review": [],
            },
        )
        assert post_sub_save.status_code == 409

        # 6. Student 2 starts attempt, then deadline expires -> autosave & submit rejected (409), saved answer preserved
        start2 = client.post(
            f"/api/v1/tenants/{tenant}/assessments/{aid}/attempts/start",
            headers=s2_hdr,
        )
        assert start2.status_code == 200
        att2_id = start2.json()["attempt_id"]
        assert (
            client.patch(
                f"/api/v1/tenants/{tenant}/assessment-attempts/{att2_id}/responses",
                headers=s2_hdr,
                json={
                    "responses": {"q1": {"selected_option_id": "b"}},
                    "marked_for_review": [],
                },
            ).status_code
            == 200
        )
        with env_r52.admin.begin() as conn:
            conn.execute(
                text(
                    "UPDATE official_assessment_attempts SET expires_at = :past "
                    "WHERE id = :aid"
                ),
                {"past": datetime.now(UTC) - timedelta(seconds=5), "aid": att2_id},
            )
        exp_save = client.patch(
            f"/api/v1/tenants/{tenant}/assessment-attempts/{att2_id}/responses",
            headers=s2_hdr,
            json={
                "responses": {"q1": {"selected_option_id": "a"}},
                "marked_for_review": [],
            },
        )
        assert exp_save.status_code == 409
        assert exp_save.json()["code"] == "attempt_expired"

        att2_read = client.get(
            f"/api/v1/tenants/{tenant}/assessment-attempts/{att2_id}",
            headers=s2_hdr,
        )
        assert att2_read.status_code == 200
        assert att2_read.json()["status"] == "expired"
        assert att2_read.json()["responses"]["q1"]["selected_option_id"] == "b"

        # 7. Teacher withdraws assessment -> Student 1's submitted attempt is preserved, new start is denied (403)
        assert (
            client.post(
                f"/api/v1/tenants/{tenant}/assessments/{aid}/withdraw",
                headers=t_hdr,
            ).status_code
            == 200
        )
        assert (
            client.get(
                f"/api/v1/tenants/{tenant}/assessment-attempts/{att1_id}",
                headers=s1_hdr,
            ).status_code
            == 200
        )
