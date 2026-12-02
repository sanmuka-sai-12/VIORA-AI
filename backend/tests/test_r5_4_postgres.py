"""PostgreSQL integration tests for R5.4 academic performance dashboards, rankings, ties, corrections, and immediate submission."""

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
class R54Env:
    admin: Engine
    admin_db: Database
    app_db: Database


def _admin_url() -> str:
    url = os.environ.get("VIORA_TEST_DATABASE_URL")
    if not url:
        pytest.skip("VIORA_TEST_DATABASE_URL is required for PostgreSQL R5.4 tests")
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
def env_r54() -> Iterator[R54Env]:
    admin_url = _admin_url()
    schema = f"r54_{uuid4().hex}"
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
        yield R54Env(admin=admin_engine, admin_db=admin_db, app_db=app_db)
    finally:
        app_db.close()
        admin_db.close()
        admin_engine.dispose()
        with root_engine.begin() as conn:
            conn.execute(DropSchema(schema, cascade=True))
            conn.execute(text(f"DROP ROLE IF EXISTS {app_role}"))
        root_engine.dispose()


def _settings(env: R54Env) -> Settings:
    return Settings(
        environment="test",
        database_url=SecretStr(
            env.app_db.engine.url.render_as_string(hide_password=False)
        ),
        auth=AuthSettings(
            signing_key=SecretStr("r54-test-signing-key-32-bytes-minimum-key!!"),
        ),
    )


def _login_headers(auth: AuthService, email: str) -> dict[str, str]:
    try:
        pair = auth.login(IdentityAttributeKind.email, email, PASSWORD)
    except AuthFailure:
        activate_onboarded_fixture(auth, email, PASSWORD)
        pair = auth.login(IdentityAttributeKind.email, email, PASSWORD)
    return {"Authorization": f"Bearer {pair.access_token.get_secret_value()}"}


def test_r54_performance_rankings_ties_absent_corrections_and_scoping(
    env_r54: R54Env,
) -> None:
    cfg = _settings(env_r54)
    auth = AuthService(env_r54.admin_db.sessions, cfg.auth)  # type: ignore[arg-type]

    owner = provision_account(
        env_r54.admin_db.sessions,
        email="owner@r54.edu",
        display_name="College Head",
        password=PASSWORD,
    )
    tenant = bootstrap_institution(
        env_r54.admin_db.sessions, name="R54 Institute", owner_user_id=owner.user_id
    ).tenant_id

    with TestClient(create_app(settings=cfg, database=env_r54.app_db)) as client:
        hdr = _login_headers(auth, "owner@r54.edu")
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
            json={"name": "Networks", "department_id": dept_id},
        ).json()["id"]
        off1 = client.post(
            f"/api/v1/tenants/{tenant}/offerings",
            headers=hdr,
            json={
                "name": "Networks — CSE-A",
                "section_id": sec_id,
                "subject_id": subj1,
            },
        ).json()["id"]

        coord_id = client.post(
            f"/api/v1/tenants/{tenant}/memberships/onboard",
            headers=hdr,
            json={
                "email": "coord@r54.edu",
                "display_name": "Prof. Homeroom",
                "role": "class_coordinator",
                "initial_password": PASSWORD.get_secret_value(),
            },
        ).json()["member"]["user_id"]
        teacher_id = client.post(
            f"/api/v1/tenants/{tenant}/memberships/onboard",
            headers=hdr,
            json={
                "email": "teacher@r54.edu",
                "display_name": "Prof. Tanenbaum",
                "role": "subject_teacher",
                "initial_password": PASSWORD.get_secret_value(),
            },
        ).json()["member"]["user_id"]
        activate_onboarded_fixture(auth, "coord@r54.edu", PASSWORD)
        activate_onboarded_fixture(auth, "teacher@r54.edu", PASSWORD)

        students: list[str] = []
        for idx in range(1, 5):
            sid = client.post(
                f"/api/v1/tenants/{tenant}/memberships/onboard",
                headers=hdr,
                json={
                    "email": f"s{idx}@r54.edu",
                    "display_name": f"Student {idx}",
                    "role": "student",
                    "initial_password": PASSWORD.get_secret_value(),
                },
            ).json()["member"]["user_id"]
            activate_onboarded_fixture(auth, f"s{idx}@r54.edu", PASSWORD)
            students.append(sid)
            assert (
                client.post(
                    f"/api/v1/tenants/{tenant}/offerings/{off1}/enrolments",
                    headers=hdr,
                    json={"user_id": sid},
                ).status_code
                == 201
            )

        assert (
            client.post(
                f"/api/v1/tenants/{tenant}/sections/{sec_id}/coordinators",
                headers=hdr,
                json={"user_id": coord_id},
            ).status_code
            == 201
        )
        assert (
            client.post(
                f"/api/v1/tenants/{tenant}/offerings/{off1}/teachers",
                headers=hdr,
                json={"user_id": teacher_id},
            ).status_code
            == 201
        )

        coord_hdr = _login_headers(auth, "coord@r54.edu")
        t_hdr = _login_headers(auth, "teacher@r54.edu")
        s_hdrs = [_login_headers(auth, f"s{i}@r54.edu") for i in range(1, 5)]

        # Create & publish quiz (10 marks total)
        avail_from = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
        avail_until = (datetime.now(UTC) + timedelta(minutes=30)).isoformat()
        a_res = client.post(
            f"/api/v1/tenants/{tenant}/offerings/{off1}/assessments",
            headers=t_hdr,
            json={
                "kind": "quiz",
                "title": "Routing Quiz",
                "duration_minutes": 30,
                "available_from": avail_from,
                "available_until": avail_until,
                "questions": [
                    {
                        "question_id": "q1",
                        "order_index": 0,
                        "question_type": "mcq",
                        "prompt": "Protocol for inter-AS routing?",
                        "marks": 4,
                        "options": [
                            {"option_id": "a", "text": "OSPF"},
                            {"option_id": "b", "text": "BGP"},
                        ],
                        "correct_option_id": "b",
                    },
                    {
                        "question_id": "q2",
                        "order_index": 1,
                        "question_type": "short_answer",
                        "prompt": "Explain split horizon.",
                        "marks": 6,
                        "answer_key": "Never advertise a route back on the interface it was learned from.",
                    },
                ],
            },
        )
        assert a_res.status_code == 201
        aid = a_res.json()["id"]
        assert (
            client.post(
                f"/api/v1/tenants/{tenant}/assessments/{aid}/publish",
                headers=t_hdr,
            ).status_code
            == 200
        )

        # Students 1, 2, 3 submit immediately (no prior PATCH autosave) -> verifies immediate submission preserves responses!
        # Student 4 is absent (never starts an attempt).
        att_ids: list[str] = []
        for idx, opt in enumerate(["b", "b", "a"]):
            att_id = client.post(
                f"/api/v1/tenants/{tenant}/assessments/{aid}/attempts/start",
                headers=s_hdrs[idx],
            ).json()["attempt_id"]
            att_ids.append(att_id)
            sub_res = client.post(
                f"/api/v1/tenants/{tenant}/assessment-attempts/{att_id}/submit",
                headers=s_hdrs[idx],
                json={
                    "responses": {
                        "q1": {"selected_option_id": opt},
                        "q2": {
                            "text_response": f"Immediate answer from student {idx + 1}"
                        },
                    },
                    "marked_for_review": [],
                },
            )
            assert sub_res.status_code == 200
            assert sub_res.json()["responses"]["q2"]["text_response"] == (
                f"Immediate answer from student {idx + 1}"
            )

        # Grade: s1=4+4=8 (80%), s2=4+4=8 (80% - tied #1!), s3=0+5=5 (50% - rank #3!)
        for att_id, q2_marks in zip(att_ids, [4.0, 4.0, 5.0], strict=True):
            assert (
                client.put(
                    f"/api/v1/tenants/{tenant}/assessment-attempts/{att_id}/evaluation",
                    headers=t_hdr,
                    json={"question_marks": {"q2": {"awarded_marks": q2_marks}}},
                ).status_code
                == 200
            )

        assert (
            client.post(
                f"/api/v1/tenants/{tenant}/assessments/{aid}/withdraw",
                headers=t_hdr,
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/v1/tenants/{tenant}/assessments/{aid}/results/publish",
                headers=t_hdr,
                json={},
            ).status_code
            == 200
        )

        # 1. Subject teacher dashboard: ties (1, 1, 3), absent student transparent, average = (80+80+50)/3 = 70%
        subj_perf = client.get(
            f"/api/v1/tenants/{tenant}/offerings/{off1}/performance",
            headers=t_hdr,
        )
        assert subj_perf.status_code == 200, subj_perf.text
        sp = subj_perf.json()
        assert sp["enrolled_count"] == 4
        assert sp["published_assessments_count"] == 1
        assert sp["average_percentage"] == 70.0
        assert sp["assessments"][0]["present_count"] == 3
        assert sp["assessments"][0]["absent_count"] == 1
        by_stu = {r["student_user_id"]: r for r in sp["rankings"]}
        assert by_stu[students[0]]["rank"] == 1
        assert by_stu[students[0]]["tied"] is True
        assert by_stu[students[1]]["rank"] == 1
        assert by_stu[students[1]]["tied"] is True
        assert by_stu[students[2]]["rank"] == 3
        assert by_stu[students[2]]["tied"] is False
        assert by_stu[students[3]]["rank"] is None
        assert by_stu[students[3]]["absent_count"] == 1

        # 2. Post-publication correction for s3 (5 -> 6, 60%) & republish v2 -> no double counting!
        assert (
            client.put(
                f"/api/v1/tenants/{tenant}/assessment-attempts/{att_ids[2]}/evaluation",
                headers=t_hdr,
                json={
                    "question_marks": {"q2": {"awarded_marks": 6.0}},
                    "correction_reason": "Full credit on q2",
                },
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/v1/tenants/{tenant}/assessments/{aid}/results/publish",
                headers=t_hdr,
                json={"correction_reason": "Published v2 correction"},
            ).status_code
            == 200
        )
        sp2 = client.get(
            f"/api/v1/tenants/{tenant}/offerings/{off1}/performance",
            headers=t_hdr,
        ).json()
        assert sp2["published_assessments_count"] == 1
        assert sp2["assessments"][0]["result_version"] == 2
        assert sp2["average_percentage"] == 73.33

        # 3. Homeroom teacher class performance across subjects
        cls_perf = client.get(
            f"/api/v1/tenants/{tenant}/sections/{sec_id}/performance",
            headers=coord_hdr,
        )
        assert cls_perf.status_code == 200, cls_perf.text
        assert cls_perf.json()["class_average_percentage"] == 73.33
        assert len(cls_perf.json()["rankings"]) == 4

        # 4. Student personal performance (own rank & trends only, no peer records)
        my_perf = client.get(
            f"/api/v1/tenants/{tenant}/my-performance",
            headers=s_hdrs[2],
        )
        assert my_perf.status_code == 200, my_perf.text
        mp = my_perf.json()
        assert mp["overall_percentage"] == 60.0
        assert mp["subjects"][0]["rank"] == 3
        assert mp["subjects"][0]["cohort_size"] == 3
        assert len(mp["trends"]) == 1
        assert mp["trends"][0]["result_version"] == 2

        # 5. College head institution performance & authorization boundaries
        inst_perf = client.get(
            f"/api/v1/tenants/{tenant}/institution-performance",
            headers=hdr,
        )
        assert inst_perf.status_code == 200, inst_perf.text
        assert inst_perf.json()["institution_average_percentage"] == 73.33

        assert (
            client.get(
                f"/api/v1/tenants/{tenant}/institution-performance",
                headers=s_hdrs[0],
            ).status_code
            == 403
        )
        assert (
            client.get(
                f"/api/v1/tenants/{tenant}/sections/{sec_id}/performance",
                headers=s_hdrs[0],
            ).status_code
            == 403
        )
        assert (
            client.get(
                f"/api/v1/tenants/{tenant}/offerings/{off1}/performance",
                headers=s_hdrs[0],
            ).status_code
            == 403
        )
