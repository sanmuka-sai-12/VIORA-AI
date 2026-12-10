"""Unit regression checks for college demonstration provisioning safeguards."""

import importlib.util
import sys
from pathlib import Path

import pytest

_SCRIPT_PATH = (
    Path(__file__).resolve().parents[2] / "scripts" / "provision_college_demo.py"
)
_SPEC = importlib.util.spec_from_file_location("provision_college_demo", _SCRIPT_PATH)
assert _SPEC is not None and _SPEC.loader is not None
_MODULE = importlib.util.module_from_spec(_SPEC)
sys.modules["provision_college_demo"] = _MODULE
_SPEC.loader.exec_module(_MODULE)

DemoManifest = _MODULE.DemoManifest
_assert_safe_url = _MODULE._assert_safe_url
apply_demo_password_updates = _MODULE.apply_demo_password_updates
build_mock_student_roster = _MODULE.build_mock_student_roster
cmd_reset_passwords = _MODULE.cmd_reset_passwords
cmd_seed_students = _MODULE.cmd_seed_students
seed_mock_students = _MODULE.seed_mock_students


def test_reset_password_policy_rejects_short_password(tmp_path: Path) -> None:
    from unittest.mock import MagicMock

    from pydantic import SecretStr

    fake_db = MagicMock()
    creds_path = tmp_path / "creds.json"
    with pytest.raises(ValueError, match="12 to 1024"):
        apply_demo_password_updates(
            fake_db,
            {"principal@avanthi-demo.viora.local": SecretStr("short123")},
            credentials_path=creds_path,
        )
    assert not creds_path.exists()


def test_reset_passwords_command_fails_closed_on_non_demo_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import argparse

    fake_creds = tmp_path / "creds.json"
    fake_creds.write_text('{"accounts":{"a@b.c":{"password":"x"*14}}}', encoding="utf-8")
    monkeypatch.setattr(
        _MODULE,
        "_load_demo_local_env",
        lambda: {"MIGRATION_DATABASE_URL": "postgresql+psycopg://postgres:pw@127.0.0.1:5432/viora"},
    )
    args = argparse.Namespace(
        email=["a@b.c"],
        credentials_out=str(fake_creds),
        sync_from_credentials=True,
        generate_noncompliant=False,
    )
    with pytest.raises(SystemExit, match="protected database target"):
        cmd_reset_passwords(args)


def test_demo_manifest_example_is_valid_and_has_zero_students() -> None:
    example_path = _SCRIPT_PATH.with_name("demo_manifest.example.json")
    manifest = DemoManifest.model_validate_json(example_path.read_text(encoding="utf-8"))
    assert manifest.students == []
    assert manifest.institution.name == "Example Institute of Technology"
    assert len(manifest.departments) == 1
    assert len(manifest.subjects) == 2


def test_demo_manifest_rejects_persistent_students() -> None:
    example_path = _SCRIPT_PATH.with_name("demo_manifest.example.json")
    raw = example_path.read_text(encoding="utf-8")
    mutated = raw.replace('"students": []', '"students": [{"email": "s@example.edu"}]')
    with pytest.raises(ValueError, match="persistent students"):
        DemoManifest.model_validate_json(mutated)


@pytest.mark.parametrize(
    "bad_url",
    [
        "postgresql+psycopg://postgres:pw@127.0.0.1:5432/viora",
        "postgresql+psycopg://viora_hosted_admin:pw@127.0.0.1:55432/viora_test",
        "postgresql+psycopg://user:pw@db.example.com:56432/viora_demo",
        "postgresql+psycopg://user:pw@127.0.0.1:56432/viora",
    ],
)
def test_assert_safe_url_blocks_non_demo_targets(bad_url: str) -> None:
    with pytest.raises(SystemExit):
        _assert_safe_url(bad_url)


def test_assert_safe_url_accepts_dedicated_demo_target() -> None:
    url = _assert_safe_url("postgresql+psycopg://viora_demo_admin:pw@127.0.0.1:56432/viora_demo")
    assert url.port == 56432
    assert url.database == "viora_demo"


def test_build_mock_student_roster_is_deterministic_and_unique() -> None:
    roster = build_mock_student_roster(per_section=10)
    assert len(roster) == 40
    emails = [item["email"] for item in roster]
    rolls = [item["roll_number"] for item in roster]
    assert len(set(emails)) == 40
    assert len(set(rolls)) == 40
    assert emails[0] == "student.a01@avanthi-demo.viora.local"
    assert emails[10] == "student.b01@avanthi-demo.viora.local"
    assert emails[20] == "student.c01@avanthi-demo.viora.local"
    assert emails[30] == "student.d01@avanthi-demo.viora.local"

    small = build_mock_student_roster(per_section=3)
    assert len(small) == 12
    assert [item["section"] for item in small].count("A") == 3


def test_seed_mock_students_rejects_short_password(tmp_path: Path) -> None:
    from unittest.mock import MagicMock

    from pydantic import SecretStr

    fake_db = MagicMock()
    creds_path = tmp_path / "creds.json"
    with pytest.raises(ValueError, match="12 to 1024"):
        seed_mock_students(
            fake_db,
            per_section=1,
            common_password=SecretStr("short123"),
            credentials_path=creds_path,
        )
    assert not creds_path.exists()


def test_seed_students_command_fails_closed_on_non_demo_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import argparse

    fake_creds = tmp_path / "creds.json"
    monkeypatch.setattr(
        _MODULE,
        "_load_demo_local_env",
        lambda: {"MIGRATION_DATABASE_URL": "postgresql+psycopg://postgres:pw@127.0.0.1:5432/viora"},
    )
    args = argparse.Namespace(
        per_section=10,
        credentials_out=str(fake_creds),
        password_env=None,
        generate_password=True,
        sync_passwords=False,
        institution="AVANTHI INSTITUE OF ENGINEERING AND TECHNOLOGY",
        department="CSE - AI&ML",
        programme="B.Tech",
        academic_year="2026-2027",
        semester="Second Year - Semester III",
        dry_run=True,
    )
    with pytest.raises(SystemExit, match="protected database target"):
        cmd_seed_students(args)
