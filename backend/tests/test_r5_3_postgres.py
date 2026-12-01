"""PostgreSQL integration tests for R5.3 evaluation, deterministic MCQ scoring, and versioned result publication."""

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
class R53Env:
    admin: Engine
    admin_db: Database
    app_db: Database


def _admin_url() -> str:
    url = os.environ.get("VIORA_TEST_DATABASE_URL")
    if not url:
        pytest.skip("VIORA_TEST_DATABASE_URL is required for PostgreSQL R5.3 tests")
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
def env_r53() -> Iterator[R53Env]:
    admin_url = _admin_url()
    schema = f"r53_{uuid4().hex}"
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
        yield R53Env(admin=admin_engine, admin_db=admin_db, app_db=app_db)
    finally:
        app_db.close()
        admin_db.close()
        admin_engine.dispose()
        with root_engine.begin() as conn:
            conn.execute(DropSchema(schema, cascade=True))
            conn.execute(text(f"DROP ROLE IF EXISTS {app_role}"))
        root_engine.dispose()


def _settings(env: R53Env) -> Settings:
    return Settings(
        environment="test",
        database_url=SecretStr(
            env.app_db.engine.url.render_as_string(hide_password=False)
        ),
        auth=AuthSettings(
            signing_key=SecretStr("r53-test-signing-key-32-bytes-minimum-key!!"),
        ),
    )


def _login_headers(auth: AuthService, email: str) -> dict[str, str]:
    try:
        pair = auth.login(IdentityAttributeKind.email, email, PASSWORD)
    except AuthFailure:
        activate_onboarded_fixture(auth, email, PASSWORD)
        pair = auth.login(IdentityAttributeKind.email, email, PASSWORD)
    return {"Authorization": f"Bearer {pair.access_token.get_secret_value()}"}


def test_r53_evaluation_mcq_scoring_incomplete_guard_and_versioned_results(
    env_r53: R53Env,
) -> None:
    cfg = _settings(env_r53)
    auth = AuthService(env_r53.admin_db.sessions, cfg.auth)  # type: ignore[arg-type]

    owner = provision_account(
        env_r53.admin_db.sessions,
        email="owner@r53.edu",
        display_name="College Head",
        password=PASSWORD,
    )
    tenant = bootstrap_institution(
        env_r53.admin_db.sessions, name="R53 Institute", owner_user_id=owner.user_id
    ).tenant_id

    with TestClient(create_app(settings=cfg, database=env_r53.app_db)) as client:
        hdr = _login_headers(auth, "owner@r53.edu")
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
            json={"name": "Compilers", "department_id": dept_id},
        ).json()["id"]
        off_id = client.post(
            f"/api/v1/tenants/{tenant}/offerings",
            headers=hdr,
            json={
                "name": "Compilers — CSE-A",
                "section_id": sec_id,
                "subject_id": subj_id,
            },
        ).json()["id"]

        teacher_id = client.post(
            f"/api/v1/tenants/{tenant}/memberships/onboard",
            headers=hdr,
            json={
                "email": "teacher@r53.edu",
                "display_name": "Prof. Aho",
                "role": "subject_teacher",
                "initial_password": PASSWORD.get_secret_value(),
            },
        ).json()["member"]["user_id"]
        s1_id = client.post(
            f"/api/v1/tenants/{tenant}/memberships/onboard",
            headers=hdr,
            json={
                "email": "s1@r53.edu",
                "display_name": "Student One",
                "role": "student",
                "initial_password": PASSWORD.get_secret_value(),
            },
        ).json()["member"]["user_id"]
        s2_id = client.post(
            f"/api/v1/tenants/{tenant}/memberships/onboard",
            headers=hdr,
            json={
                "email": "s2@r53.edu",
                "display_name": "Student Two",
                "role": "student",
                "initial_password": PASSWORD.get_secret_value(),
            },
        ).json()["member"]["user_id"]

        for fixture_email in (
            "teacher@r53.edu",
            "s1@r53.edu",
            "s2@r53.edu",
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

        t_hdr = _login_headers(auth, "teacher@r53.edu")
        s1_hdr = _login_headers(auth, "s1@r53.edu")
        s2_hdr = _login_headers(auth, "s2@r53.edu")

        avail_from = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
        avail_until = (datetime.now(UTC) + timedelta(minutes=20)).isoformat()
        a_res = client.post(
            f"/api/v1/tenants/{tenant}/offerings/{off_id}/assessments",
            headers=t_hdr,
            json={
                "kind": "examination",
                "title": "Compiler Design Exam",
                "duration_minutes": 60,
                "available_from": avail_from,
                "available_until": avail_until,
                "questions": [
                    {
                        "question_id": "q1",
                        "order_index": 0,
                        "question_type": "mcq",
                        "prompt": "Which phase builds the syntax tree?",
                        "marks": 2,
                        "options": [
                            {"option_id": "a", "text": "Lexer"},
                            {"option_id": "b", "text": "Parser"},
                        ],
                        "correct_option_id": "b",
                    },
                    {
                        "question_id": "q2",
                        "order_index": 1,
                        "question_type": "short_answer",
                        "prompt": "Explain LL(1) conflict.",
                        "marks": 5,
                        "answer_key": "FIRST/FOLLOW ambiguity in predictive parsing table.",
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

        # Student 1 answers both and submits; Student 2 starts, saves MCQ, and expires
        att1_id = client.post(
            f"/api/v1/tenants/{tenant}/assessments/{aid}/attempts/start",
            headers=s1_hdr,
        ).json()["attempt_id"]
        assert (
            client.post(
                f"/api/v1/tenants/{tenant}/assessment-attempts/{att1_id}/submit",
                headers=s1_hdr,
                json={
                    "responses": {
                        "q1": {"selected_option_id": "b"},
                        "q2": {"text_response": "Ambiguity in FIRST sets."},
                    },
                    "marked_for_review": [],
                },
            ).status_code
            == 200
        )

        att2_id = client.post(
            f"/api/v1/tenants/{tenant}/assessments/{aid}/attempts/start",
            headers=s2_hdr,
        ).json()["attempt_id"]
        assert (
            client.patch(
                f"/api/v1/tenants/{tenant}/assessment-attempts/{att2_id}/responses",
                headers=s2_hdr,
                json={
                    "responses": {"q1": {"selected_option_id": "a"}},
                    "marked_for_review": [],
                },
            ).status_code
            == 200
        )
        # Expire att2 in DB -> dashboard automatically finalizes it to expired
        with env_r53.admin.begin() as conn:
            conn.execute(
                text(
                    "UPDATE official_assessment_attempts SET expires_at = :past "
                    "WHERE id = :aid"
                ),
                {"past": datetime.now(UTC) - timedelta(seconds=10), "aid": att2_id},
            )

        # 1. Dashboard auto-finalizes att2, shows deterministic MCQ scores (2 for s1, 0 for s2)
        dash1 = client.get(
            f"/api/v1/tenants/{tenant}/assessments/{aid}/evaluations",
            headers=t_hdr,
        )
        assert dash1.status_code == 200, dash1.text
        d1 = dash1.json()
        assert d1["total_attempts"] == 2
        assert d1["in_progress_attempts"] == 0
        assert d1["completed_evaluations"] == 0
        assert d1["can_publish_results"] is False
        by_att = {a["attempt_id"]: a for a in d1["attempts"]}
        assert by_att[att1_id]["awarded_total_marks"] == 2.0
        assert by_att[att2_id]["attempt_status"] == "expired"
        assert by_att[att2_id]["awarded_total_marks"] == 0.0

        # Student cannot access evaluation endpoints (403) or unpublished results (404)
        assert (
            client.get(
                f"/api/v1/tenants/{tenant}/assessments/{aid}/evaluations",
                headers=s1_hdr,
            ).status_code
            == 403
        )
        assert (
            client.get(
                f"/api/v1/tenants/{tenant}/assessments/{aid}/my-result",
                headers=s1_hdr,
            ).status_code
            == 404
        )

        # 2. Server-side marks validation (> max_marks rejected 422)
        bad_grade = client.put(
            f"/api/v1/tenants/{tenant}/assessment-attempts/{att1_id}/evaluation",
            headers=t_hdr,
            json={
                "question_marks": {
                    "q2": {"awarded_marks": 6.0, "feedback": "Too high"}
                },
            },
        )
        assert bad_grade.status_code == 422
        assert bad_grade.json()["code"] == "marks_exceed_maximum"

        # Grade Student 1 (partial marks 3.5) -> Student 2 still ungraded
        g1 = client.put(
            f"/api/v1/tenants/{tenant}/assessment-attempts/{att1_id}/evaluation",
            headers=t_hdr,
            json={
                "question_marks": {
                    "q2": {"awarded_marks": 3.5, "feedback": "Mention FOLLOW sets too."}
                },
                "overall_feedback": "Good start.",
            },
        )
        assert g1.status_code == 200, g1.text
        assert g1.json()["awarded_total_marks"] == 5.5
        assert g1.json()["evaluation_status"] == "completed"

        # Close assessment (withdraw) -> publishing still blocked while Student 2 is ungraded!
        assert (
            client.post(
                f"/api/v1/tenants/{tenant}/assessments/{aid}/withdraw",
                headers=t_hdr,
            ).status_code
            == 200
        )
        pub_incomplete = client.post(
            f"/api/v1/tenants/{tenant}/assessments/{aid}/results/publish",
            headers=t_hdr,
            json={},
        )
        assert pub_incomplete.status_code == 409
        assert pub_incomplete.json()["code"] == "evaluation_incomplete"

        # Grade Student 2 (0 marks for blank q2) -> now publish results v1
        assert (
            client.put(
                f"/api/v1/tenants/{tenant}/assessment-attempts/{att2_id}/evaluation",
                headers=t_hdr,
                json={
                    "question_marks": {
                        "q2": {"awarded_marks": 0, "feedback": "Not answered."}
                    }
                },
            ).status_code
            == 200
        )
        pub_v1 = client.post(
            f"/api/v1/tenants/{tenant}/assessments/{aid}/results/publish",
            headers=t_hdr,
            json={},
        )
        assert pub_v1.status_code == 200, pub_v1.text
        assert pub_v1.json()["version_number"] == 1
        assert pub_v1.json()["student_count"] == 2

        # 3. Student 1 sees only own published result without answer keys
        s1_res = client.get(
            f"/api/v1/tenants/{tenant}/assessments/{aid}/my-result",
            headers=s1_hdr,
        )
        assert s1_res.status_code == 200, s1_res.text
        s1_data = s1_res.json()
        assert s1_data["result_version"] == 1
        assert s1_data["awarded_total_marks"] == 5.5
        assert s1_data["overall_feedback"] == "Good start."
        for q in s1_data["questions"]:
            assert "correct_option_id" not in q
            assert "answer_key" not in q

        # 4. Post-publication correction requires reason (422 if missing) and creates audited v2
        no_reason = client.put(
            f"/api/v1/tenants/{tenant}/assessment-attempts/{att1_id}/evaluation",
            headers=t_hdr,
            json={"question_marks": {"q2": {"awarded_marks": 4.5}}},
        )
        assert no_reason.status_code == 422
        assert no_reason.json()["code"] == "correction_reason_required"

        with_reason = client.put(
            f"/api/v1/tenants/{tenant}/assessment-attempts/{att1_id}/evaluation",
            headers=t_hdr,
            json={
                "question_marks": {"q2": {"awarded_marks": 4.5}},
                "correction_reason": "Re-evaluated partial credit.",
            },
        )
        assert with_reason.status_code == 200
        assert with_reason.json()["awarded_total_marks"] == 6.5

        pub_v2 = client.post(
            f"/api/v1/tenants/{tenant}/assessments/{aid}/results/publish",
            headers=t_hdr,
            json={"correction_reason": "Published re-evaluation for Student One."},
        )
        assert pub_v2.status_code == 200
        assert pub_v2.json()["version_number"] == 2

        s1_v2 = client.get(
            f"/api/v1/tenants/{tenant}/assessments/{aid}/my-result",
            headers=s1_hdr,
        ).json()
        assert s1_v2["result_version"] == 2
        assert s1_v2["awarded_total_marks"] == 6.5
