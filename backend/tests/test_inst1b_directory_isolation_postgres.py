"""Restricted-role PostgreSQL security regressions for INST-1B directory & responsibility scoping."""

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
from viora.identity.provision import verify_invited_email
from viora.identity.public import (
    AuthService,
    IdentityAttributeKind,
    provision_account,
)
from viora.institution.bootstrap import bootstrap_institution
from viora.main import create_app

pytestmark = pytest.mark.postgres
PASSWORD = SecretStr("inst1b directory security passphrase 42")
ORIGIN = "https://app.viora.example"


@dataclass(frozen=True)
class Inst1BEnv:
    admin: Engine
    admin_db: Database
    app_db: Database
    app_url: str


@pytest.fixture(scope="module")
def env_inst1b() -> Iterator[Inst1BEnv]:
    raw = os.environ.get("VIORA_TEST_DATABASE_URL")
    if not raw:
        pytest.skip("Dedicated viora_test database required")
    url = make_url(raw)
    if url.database != "viora_test":
        pytest.fail("Requires dedicated viora_test database")
    schema, role = f"inst1b_{uuid4().hex}", f"inst1b_app_{uuid4().hex}"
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
        yield Inst1BEnv(admin, admin_db, app_db, app_url)
    finally:
        app_db.close()
        admin_db.close()
        with admin.begin() as conn:
            conn.execute(DropSchema(schema, cascade=True))
            conn.connection.driver_connection.execute(
                sql.SQL("DROP ROLE {}").format(sql.Identifier(role))
            )
        admin.dispose()


def _settings(env: Inst1BEnv) -> Settings:
    return Settings(
        database_url=SecretStr(env.app_url),
        environment="test",
        cors_origins=(ORIGIN,),
        auth=AuthSettings(signing_key=SecretStr("x" * 64)),
    )


def _login_headers(auth: AuthService, email: str) -> dict[str, str]:
    pair = auth.login(IdentityAttributeKind.email, email, PASSWORD)
    return {"Authorization": f"Bearer {pair.access_token.get_secret_value()}"}


def _activate_member(
    env: Inst1BEnv,
    auth: AuthService,
    client: TestClient,
    tenant_id: UUID,
    owner_headers: dict[str, str],
    email: str,
    display_name: str,
    role: str,
    *,
    via_http: bool = False,
) -> UUID:
    res = client.post(
        f"/api/v1/tenants/{tenant_id}/memberships/onboard",
        headers=owner_headers,
        json={"email": email, "display_name": display_name, "role": role},
    )
    assert res.status_code == 201, res.text
    uid = UUID(res.json()["member"]["user_id"])
    token = verify_invited_email(
        env.admin_db.sessions, tenant_id=tenant_id, user_id=uid, email=email
    ).get_secret_value()
    if via_http:
        acc = client.post(
            "/api/v1/auth/accept-invite",
            headers={"Origin": ORIGIN, "X-Viora-CSRF": "1"},
            json={"token": token, "new_password": PASSWORD.get_secret_value()},
        )
        assert acc.status_code == 204, acc.text
    else:
        auth.accept_invite(token, PASSWORD)
    return uid


def test_inst1b_directory_isolation_scope_composition_and_responsibilities(
    env_inst1b: Inst1BEnv,
) -> None:
    cfg = _settings(env_inst1b)
    auth = AuthService(env_inst1b.admin_db.sessions, cfg.auth)  # type: ignore[arg-type]

    owner_a = provision_account(
        env_inst1b.admin_db.sessions,
        email="owner-a@inst1b.edu",
        display_name="Principal A",
        password=PASSWORD,
    )
    owner_b = provision_account(
        env_inst1b.admin_db.sessions,
        email="owner-b@inst1b.edu",
        display_name="Principal B",
        password=PASSWORD,
    )
    tenant_a = bootstrap_institution(
        env_inst1b.admin_db.sessions,
        name="Inst A",
        owner_user_id=owner_a.user_id,
    ).tenant_id
    tenant_b = bootstrap_institution(
        env_inst1b.admin_db.sessions,
        name="Inst B",
        owner_user_id=owner_b.user_id,
    ).tenant_id

    with TestClient(create_app(settings=cfg, database=env_inst1b.app_db)) as client:
        h_owner_a = _login_headers(auth, "owner-a@inst1b.edu")
        h_owner_b = _login_headers(auth, "owner-b@inst1b.edu")

        # Inst B dept + student for cross-institution checks
        dept_peer = client.post(
            f"/api/v1/tenants/{tenant_b}/departments",
            headers=h_owner_b,
            json={"name": "Peer Dept"},
        ).json()["id"]
        stu_peer = _activate_member(
            env_inst1b, auth, client, tenant_b, h_owner_b, "stu-peer@inst1b.edu", "Peer Student", "student", via_http=True
        )
        assert (
            client.patch(
                f"/api/v1/tenants/{tenant_b}/students/{stu_peer}/profile",
                headers=h_owner_b,
                json={"department_id": dept_peer, "roll_number": "PEER-1"},
            ).status_code
            == 200
        )

        # Campus + 2 Departments in Inst A
        campus_id = client.post(
            f"/api/v1/tenants/{tenant_a}/campuses",
            headers=h_owner_a,
            json={"name": "North Campus"},
        ).json()["id"]
        dept_a = client.post(
            f"/api/v1/tenants/{tenant_a}/departments",
            headers=h_owner_a,
            json={"name": "CSE", "campus_id": campus_id},
        ).json()["id"]
        dept_b = client.post(
            f"/api/v1/tenants/{tenant_a}/departments",
            headers=h_owner_a,
            json={"name": "ECE", "campus_id": campus_id},
        ).json()["id"]

        prog_a = client.post(
            f"/api/v1/tenants/{tenant_a}/programmes",
            headers=h_owner_a,
            json={"name": "B.Tech CSE", "department_id": dept_a},
        ).json()["id"]
        prog_b = client.post(
            f"/api/v1/tenants/{tenant_a}/programmes",
            headers=h_owner_a,
            json={"name": "B.Tech ECE", "department_id": dept_b},
        ).json()["id"]

        year_id = client.post(
            f"/api/v1/tenants/{tenant_a}/academic-years",
            headers=h_owner_a,
            json={"name": "2026-2027"},
        ).json()["id"]
        sem_id = client.post(
            f"/api/v1/tenants/{tenant_a}/semesters",
            headers=h_owner_a,
            json={"name": "Sem 3", "academic_year_id": year_id},
        ).json()["id"]

        sec_a = client.post(
            f"/api/v1/tenants/{tenant_a}/sections",
            headers=h_owner_a,
            json={"name": "CSE-A", "semester_id": sem_id, "programme_id": prog_a},
        ).json()["id"]
        sec_b = client.post(
            f"/api/v1/tenants/{tenant_a}/sections",
            headers=h_owner_a,
            json={"name": "ECE-A", "semester_id": sem_id, "programme_id": prog_b},
        ).json()["id"]
        sec_deptless = client.post(
            f"/api/v1/tenants/{tenant_a}/sections",
            headers=h_owner_a,
            json={"name": "Open Section", "semester_id": sem_id},
        ).json()["id"]

        subj_a1 = client.post(
            f"/api/v1/tenants/{tenant_a}/subjects",
            headers=h_owner_a,
            json={"name": "Networks", "department_id": dept_a},
        ).json()["id"]
        subj_a2 = client.post(
            f"/api/v1/tenants/{tenant_a}/subjects",
            headers=h_owner_a,
            json={"name": "Databases", "department_id": dept_a},
        ).json()["id"]
        subj_b1 = client.post(
            f"/api/v1/tenants/{tenant_a}/subjects",
            headers=h_owner_a,
            json={"name": "Signals", "department_id": dept_b},
        ).json()["id"]

        off_a1 = client.post(
            f"/api/v1/tenants/{tenant_a}/offerings",
            headers=h_owner_a,
            json={"name": "Networks - A", "section_id": sec_a, "subject_id": subj_a1},
        ).json()["id"]
        off_a2 = client.post(
            f"/api/v1/tenants/{tenant_a}/offerings",
            headers=h_owner_a,
            json={"name": "Databases - A", "section_id": sec_a, "subject_id": subj_a2},
        ).json()["id"]
        off_b1 = client.post(
            f"/api/v1/tenants/{tenant_a}/offerings",
            headers=h_owner_a,
            json={"name": "Signals - B", "section_id": sec_b, "subject_id": subj_b1},
        ).json()["id"]

        # Actors in Inst A
        _activate_member(
            env_inst1b, auth, client, tenant_a, h_owner_a, "admin-a@inst1b.edu", "Inst Admin", "institution_admin"
        )
        hod_a = _activate_member(
            env_inst1b, auth, client, tenant_a, h_owner_a, "hod-a@inst1b.edu", "HOD CSE", "department_head"
        )
        hod_b = _activate_member(
            env_inst1b, auth, client, tenant_a, h_owner_a, "hod-b@inst1b.edu", "HOD ECE", "department_head"
        )
        hod_ab = _activate_member(
            env_inst1b, auth, client, tenant_a, h_owner_a, "hod-ab@inst1b.edu", "HOD Both", "department_head"
        )
        coord_a = _activate_member(
            env_inst1b, auth, client, tenant_a, h_owner_a, "coord-a@inst1b.edu", "Coord CSE-A", "class_coordinator"
        )
        teacher_a = _activate_member(
            env_inst1b, auth, client, tenant_a, h_owner_a, "t-a1@inst1b.edu", "Teacher Net 1", "subject_teacher"
        )
        teacher_a2 = _activate_member(
            env_inst1b, auth, client, tenant_a, h_owner_a, "t-a2@inst1b.edu", "Teacher Net 2", "subject_teacher"
        )
        teacher_b = _activate_member(
            env_inst1b, auth, client, tenant_a, h_owner_a, "t-b@inst1b.edu", "Teacher ECE", "subject_teacher"
        )
        shared_fac = _activate_member(
            env_inst1b, auth, client, tenant_a, h_owner_a, "shared@inst1b.edu", "Shared Faculty", "subject_teacher"
        )
        deptless_fac = _activate_member(
            env_inst1b, auth, client, tenant_a, h_owner_a, "nofac@inst1b.edu", "Unscoped Faculty", "subject_teacher"
        )

        # Grant coordinator + teacher dual role on coord_a (coord of Sec A + teacher of Off B1) for multi-role test? Keep clean separate dual_actor instead!
        dual_actor = _activate_member(
            env_inst1b, auth, client, tenant_a, h_owner_a, "dual@inst1b.edu", "Dual Role Faculty", "class_coordinator"
        )
        assert (
            client.post(
                f"/api/v1/tenants/{tenant_a}/memberships/{dual_actor}/roles",
                headers=h_owner_a,
                json={"role": "subject_teacher"},
            ).status_code
            == 201
        )

        # Students: stu_a1 (in Off A1 + Dept A/Sec A), stu_a2 (in Off A1 + Dept A/Sec A),
        # stu_a3 (in Off A2 + Dept A/Sec A, NOT Off A1), stu_b1 (Dept B/Sec B/Off B1), stu_unscoped (no dept/section)
        stu_a1 = _activate_member(
            env_inst1b, auth, client, tenant_a, h_owner_a, "sa1@inst1b.edu", "Student A1", "student", via_http=True
        )
        stu_a2 = _activate_member(
            env_inst1b, auth, client, tenant_a, h_owner_a, "sa2@inst1b.edu", "Student A2", "student"
        )
        stu_a3 = _activate_member(
            env_inst1b, auth, client, tenant_a, h_owner_a, "sa3@inst1b.edu", "Student A3", "student"
        )
        stu_b1 = _activate_member(
            env_inst1b, auth, client, tenant_a, h_owner_a, "sb1@inst1b.edu", "Student B1", "student"
        )
        stu_unscoped = _activate_member(
            env_inst1b, auth, client, tenant_a, h_owner_a, "snone@inst1b.edu", "Student Unscoped", "student"
        )
        # Pending invited student in Dept A (must NOT appear to non-admins)
        stu_invited = UUID(
            client.post(
                f"/api/v1/tenants/{tenant_a}/memberships/onboard",
                headers=h_owner_a,
                json={"email": "sinv@inst1b.edu", "display_name": "Invited Student", "role": "student"},
            ).json()["member"]["user_id"]
        )
        client.patch(
            f"/api/v1/tenants/{tenant_a}/students/{stu_invited}/profile",
            headers=h_owner_a,
            json={"department_id": dept_a, "section_id": sec_a},
        )

        # Assign HODs, Coordinators, Teachers, Profiles & Enrolments
        for d_id, uid in ((dept_a, hod_a), (dept_b, hod_b), (dept_a, hod_ab), (dept_b, hod_ab)):
            assert (
                client.post(
                    f"/api/v1/tenants/{tenant_a}/departments/{d_id}/heads",
                    headers=h_owner_a,
                    json={"user_id": str(uid)},
                ).status_code
                == 201
            )
        client.patch(f"/api/v1/tenants/{tenant_a}/faculty/{hod_a}/profile", headers=h_owner_a, json={"department_id": dept_a})
        client.patch(f"/api/v1/tenants/{tenant_a}/faculty/{hod_b}/profile", headers=h_owner_a, json={"department_id": dept_b})
        client.patch(f"/api/v1/tenants/{tenant_a}/faculty/{coord_a}/profile", headers=h_owner_a, json={"department_id": dept_a})
        client.patch(f"/api/v1/tenants/{tenant_a}/faculty/{teacher_a}/profile", headers=h_owner_a, json={"department_id": dept_a})
        client.patch(f"/api/v1/tenants/{tenant_a}/faculty/{teacher_a2}/profile", headers=h_owner_a, json={"department_id": dept_a})
        client.patch(f"/api/v1/tenants/{tenant_a}/faculty/{teacher_b}/profile", headers=h_owner_a, json={"department_id": dept_b})
        client.patch(f"/api/v1/tenants/{tenant_a}/faculty/{shared_fac}/profile", headers=h_owner_a, json={"department_id": dept_b, "employee_code": "ECE-SHARED"})

        client.post(f"/api/v1/tenants/{tenant_a}/sections/{sec_a}/coordinators", headers=h_owner_a, json={"user_id": str(coord_a)})
        client.post(f"/api/v1/tenants/{tenant_a}/sections/{sec_a}/coordinators", headers=h_owner_a, json={"user_id": str(dual_actor)})
        client.post(f"/api/v1/tenants/{tenant_a}/offerings/{off_a1}/teachers", headers=h_owner_a, json={"user_id": str(teacher_a)})
        client.post(f"/api/v1/tenants/{tenant_a}/offerings/{off_a1}/teachers", headers=h_owner_a, json={"user_id": str(teacher_a2)})
        client.post(f"/api/v1/tenants/{tenant_a}/offerings/{off_a2}/teachers", headers=h_owner_a, json={"user_id": str(shared_fac)})
        client.post(f"/api/v1/tenants/{tenant_a}/offerings/{off_b1}/teachers", headers=h_owner_a, json={"user_id": str(teacher_b)})
        client.post(f"/api/v1/tenants/{tenant_a}/offerings/{off_b1}/teachers", headers=h_owner_a, json={"user_id": str(dual_actor)})

        for uid, dept, sec, roll in (
            (stu_a1, dept_a, sec_a, "CSE-01"),
            (stu_a2, dept_a, sec_a, "CSE-02"),
            (stu_a3, dept_a, sec_a, "CSE-03"),
            (stu_b1, dept_b, sec_b, "ECE-01"),
        ):
            client.patch(
                f"/api/v1/tenants/{tenant_a}/students/{uid}/profile",
                headers=h_owner_a,
                json={"department_id": dept, "section_id": sec, "roll_number": roll},
            )
        client.patch(
            f"/api/v1/tenants/{tenant_a}/students/{stu_unscoped}/profile",
            headers=h_owner_a,
            json={"section_id": sec_deptless, "roll_number": "UNSCOPED-1"},
        )
        client.post(f"/api/v1/tenants/{tenant_a}/offerings/{off_a1}/enrolments", headers=h_owner_a, json={"user_id": str(stu_a1)})
        client.post(f"/api/v1/tenants/{tenant_a}/offerings/{off_a1}/enrolments", headers=h_owner_a, json={"user_id": str(stu_a2)})
        client.post(f"/api/v1/tenants/{tenant_a}/offerings/{off_a2}/enrolments", headers=h_owner_a, json={"user_id": str(stu_a3)})
        client.post(f"/api/v1/tenants/{tenant_a}/offerings/{off_b1}/enrolments", headers=h_owner_a, json={"user_id": str(stu_b1)})

        h_admin = _login_headers(auth, "admin-a@inst1b.edu")
        h_hod_a = _login_headers(auth, "hod-a@inst1b.edu")
        h_hod_ab = _login_headers(auth, "hod-ab@inst1b.edu")
        h_coord_a = _login_headers(auth, "coord-a@inst1b.edu")
        h_teacher_a = _login_headers(auth, "t-a1@inst1b.edu")
        h_dual = _login_headers(auth, "dual@inst1b.edu")
        h_stu_a1 = _login_headers(auth, "sa1@inst1b.edu")

        # 1. Principal & Admin see all 6 students (including unscoped & invited) + resolved campus_name
        assert len(client.get(f"/api/v1/tenants/{tenant_a}/students", headers=h_owner_a).json()["items"]) == 6
        assert len(client.get(f"/api/v1/tenants/{tenant_a}/students", headers=h_admin).json()["items"]) == 6
        depts_hod_a = client.get(f"/api/v1/tenants/{tenant_a}/departments", headers=h_hod_a).json()["items"]
        assert len(depts_hod_a) == 1 and depts_hod_a[0]["campus_name"] == "North Campus"

        # 2. HOD(A) sees Dept A students (active + Dept A invited); Dept B, unscoped, disabled/revoked excluded + 403 IDOR
        hod_a_stu_ids = {
            UUID(r["user_id"])
            for r in client.get(f"/api/v1/tenants/{tenant_a}/students", headers=h_hod_a).json()["items"]
        }
        assert hod_a_stu_ids == {stu_a1, stu_a2, stu_a3, stu_invited}
        assert client.get(f"/api/v1/tenants/{tenant_a}/students", headers=h_hod_a, params={"q": "ECE-01"}).json()["items"] == []
        assert client.get(f"/api/v1/tenants/{tenant_a}/students", headers=h_hod_a, params={"status": "disabled"}).json()["items"] == []
        assert [
            UUID(r["user_id"])
            for r in client.get(f"/api/v1/tenants/{tenant_a}/students", headers=h_hod_a, params={"status": "invited"}).json()["items"]
        ] == [stu_invited]
        # Scoped pagination & cursor integrity (page size 1 iterates all 4 Dept A students without leaking Dept B)
        seen_paged: set[UUID] = set()
        cursor = None
        for _ in range(6):
            params = {"limit": 1, **({"cursor": cursor} if cursor else {})}
            page = client.get(f"/api/v1/tenants/{tenant_a}/students", headers=h_hod_a, params=params).json()
            for it in page["items"]:
                seen_paged.add(UUID(it["user_id"]))
            cursor = page["next_cursor"]
            if not cursor:
                break
        assert seen_paged == {stu_a1, stu_a2, stu_a3, stu_invited}
        assert client.get(f"/api/v1/tenants/{tenant_a}/students/{stu_a1}", headers=h_hod_a).status_code == 200
        assert client.get(f"/api/v1/tenants/{tenant_a}/students/{stu_invited}", headers=h_hod_a).status_code == 200
        assert client.get(f"/api/v1/tenants/{tenant_a}/students/{stu_b1}", headers=h_hod_a).status_code == 403
        assert client.get(f"/api/v1/tenants/{tenant_a}/students/{stu_unscoped}", headers=h_hod_a).status_code == 403

        # 3. HOD(A) faculty visibility includes Dept A faculty + shared_fac (assigned to off_a2), NOT hod_b / teacher_b / deptless_fac
        hod_a_fac_ids = {
            UUID(r["user_id"])
            for r in client.get(f"/api/v1/tenants/{tenant_a}/faculty", headers=h_hod_a).json()["items"]
        }
        assert hod_a_fac_ids == {hod_a, hod_ab, coord_a, dual_actor, teacher_a, teacher_a2, shared_fac}
        assert teacher_b not in hod_a_fac_ids
        assert deptless_fac not in hod_a_fac_ids
        assert client.get(f"/api/v1/tenants/{tenant_a}/faculty/{shared_fac}", headers=h_hod_a).status_code == 200
        assert client.get(f"/api/v1/tenants/{tenant_a}/faculty/{teacher_b}", headers=h_hod_a).status_code == 403
        assert client.get(f"/api/v1/tenants/{tenant_a}/faculty/{hod_b}", headers=h_hod_a).status_code == 403
        assert client.get(f"/api/v1/tenants/{tenant_a}/faculty/{deptless_fac}", headers=h_hod_a).status_code == 403
        # HOD cannot mutate shared_fac primary profile or grant roles or access personal learning
        assert (
            client.patch(
                f"/api/v1/tenants/{tenant_a}/faculty/{shared_fac}/profile",
                headers=h_hod_a,
                json={"designation": "Modified"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/v1/tenants/{tenant_a}/memberships/{teacher_a}/roles",
                headers=h_hod_a,
                json={"role": "institution_admin"},
            ).status_code
            == 403
        )
        assert client.get(f"/api/v1/tenants/{tenant_a}/learning/sessions", headers=h_hod_a).status_code == 403
        assert client.get(f"/api/v1/tenants/{tenant_a}/learning/sessions", headers=h_owner_a).status_code == 403

        # 4. Multi-department HOD(A+B) sees union of Dept A and Dept B, never unscoped
        hod_ab_stu_ids = {
            UUID(r["user_id"])
            for r in client.get(f"/api/v1/tenants/{tenant_a}/students", headers=h_hod_ab).json()["items"]
        }
        assert hod_ab_stu_ids == {stu_a1, stu_a2, stu_a3, stu_b1, stu_invited}

        # 5. Subject Teacher visibility restricted strictly to assigned offering (off_a1 -> sa1, sa2; NOT sa3, sb1) + co-teachers/section coord
        ta_stu_ids = {
            UUID(r["user_id"])
            for r in client.get(f"/api/v1/tenants/{tenant_a}/students", headers=h_teacher_a).json()["items"]
        }
        assert ta_stu_ids == {stu_a1, stu_a2}
        assert client.get(f"/api/v1/tenants/{tenant_a}/students/{stu_a3}", headers=h_teacher_a).status_code == 403
        ta_fac_ids = {
            UUID(r["user_id"])
            for r in client.get(f"/api/v1/tenants/{tenant_a}/faculty", headers=h_teacher_a).json()["items"]
        }
        assert ta_fac_ids == {teacher_a, teacher_a2, coord_a, dual_actor}
        assert client.get(f"/api/v1/tenants/{tenant_a}/faculty/{teacher_b}", headers=h_teacher_a).status_code == 403
        assert client.get(f"/api/v1/tenants/{tenant_a}/faculty/{hod_b}", headers=h_teacher_a).status_code == 403

        # 6. Class Coordinator visibility restricted to assigned section (Sec A -> sa1, sa2, sa3; faculty teaching/coordinating Sec A)
        ca_stu_ids = {
            UUID(r["user_id"])
            for r in client.get(f"/api/v1/tenants/{tenant_a}/students", headers=h_coord_a).json()["items"]
        }
        assert ca_stu_ids == {stu_a1, stu_a2, stu_a3}
        assert client.get(f"/api/v1/tenants/{tenant_a}/students/{stu_b1}", headers=h_coord_a).status_code == 403
        ca_fac_ids = {
            UUID(r["user_id"])
            for r in client.get(f"/api/v1/tenants/{tenant_a}/faculty", headers=h_coord_a).json()["items"]
        }
        assert ca_fac_ids == {coord_a, dual_actor, teacher_a, teacher_a2, shared_fac}
        assert client.get(f"/api/v1/tenants/{tenant_a}/faculty/{teacher_b}", headers=h_coord_a).status_code == 403

        # 7. Dual-role (coord Sec A + teacher Off B1) composes union: {sa1, sa2, sa3, sb1}
        dual_stu_ids = {
            UUID(r["user_id"])
            for r in client.get(f"/api/v1/tenants/{tenant_a}/students", headers=h_dual).json()["items"]
        }
        assert dual_stu_ids == {stu_a1, stu_a2, stu_a3, stu_b1}

        # 8. Cross-institution denial (Inst B owner vs Inst A resources & Peer student UUID in Inst A)
        assert client.get(f"/api/v1/tenants/{tenant_a}/students/{stu_a1}", headers=h_owner_b).status_code == 403
        assert client.get(f"/api/v1/tenants/{tenant_a}/students/{stu_peer}", headers=h_owner_a).status_code == 404
        assert client.get(f"/api/v1/tenants/{tenant_b}/students/{stu_peer}", headers=h_hod_a).status_code == 403
        assert client.get(f"/api/v1/tenants/{tenant_a}/students", headers=h_stu_a1).status_code == 403

        # 9. /my-responsibilities returns headed_departments with campus_name & clears upon revocation
        resp_hod = client.get(f"/api/v1/tenants/{tenant_a}/my-responsibilities", headers=h_hod_a).json()
        assert len(resp_hod["headed_departments"]) == 1
        assert resp_hod["headed_departments"][0]["id"] == dept_a
        assert resp_hod["headed_departments"][0]["campus_name"] == "North Campus"

        assert (
            client.post(
                f"/api/v1/tenants/{tenant_a}/departments/{dept_a}/heads/{hod_a}/revoke",
                headers=h_owner_a,
            ).status_code
            == 200
        )
        resp_after_revoke = client.get(f"/api/v1/tenants/{tenant_a}/my-responsibilities", headers=h_hod_a).json()
        assert resp_after_revoke["headed_departments"] == []
        assert client.get(f"/api/v1/tenants/{tenant_a}/students", headers=h_hod_a).json()["items"] == []
        assert client.get(f"/api/v1/tenants/{tenant_a}/students/{stu_a1}", headers=h_hod_a).status_code == 403
        assert client.get(f"/api/v1/tenants/{tenant_a}/faculty/{teacher_a}", headers=h_hod_a).status_code == 403

        # 10. Revoking shared faculty assignment removes visibility from remaining Dept A holder (hod_ab check via teacher_a revocation)
        assert (
            client.post(
                f"/api/v1/tenants/{tenant_a}/offerings/{off_a1}/teachers/{teacher_a}/revoke",
                headers=h_owner_a,
            ).status_code
            == 200
        )
        assert client.get(f"/api/v1/tenants/{tenant_a}/students", headers=h_teacher_a).json()["items"] == []
        assert client.get(f"/api/v1/tenants/{tenant_a}/students/{stu_a1}", headers=h_teacher_a).status_code == 403

        # 11. Inactive membership immediately revokes directory access
        assert (
            client.post(
                f"/api/v1/tenants/{tenant_a}/memberships/{coord_a}/lifecycle",
                headers=h_owner_a,
                json={"status": "disabled"},
            ).status_code
            == 200
        )
        assert client.get(f"/api/v1/tenants/{tenant_a}/students", headers=h_coord_a).status_code == 403
        assert client.get(f"/api/v1/tenants/{tenant_a}/students/{stu_a1}", headers=h_coord_a).status_code == 403
