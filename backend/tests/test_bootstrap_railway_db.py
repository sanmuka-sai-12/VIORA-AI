"""Unit tests for Railway PostgreSQL bootstrap helpers."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_SCRIPT_PATH = Path(__file__).resolve().parents[2] / "scripts" / "bootstrap_railway_db.py"
_SPEC = importlib.util.spec_from_file_location("bootstrap_railway_db", _SCRIPT_PATH)
assert _SPEC and _SPEC.loader
_MODULE = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MODULE)


def test_normalize_psycopg_url_converts_railway_schemes() -> None:
    for raw in (
        "postgres://postgres:secret@host.rlwy.net:5432/railway",
        "postgresql://postgres:secret@host.rlwy.net:5432/railway",
        "postgresql+psycopg://postgres:secret@host.rlwy.net:5432/railway",
    ):
        parsed = _MODULE.normalize_psycopg_url(raw)
        assert parsed.drivername == "postgresql+psycopg"
        assert parsed.database == "railway"
        assert parsed.host == "host.rlwy.net"


def test_normalize_psycopg_url_rejects_invalid_schemes_and_missing_db() -> None:
    with pytest.raises(ValueError):
        _MODULE.normalize_psycopg_url("mysql://user:pw@localhost/db")
    with pytest.raises(ValueError):
        _MODULE.normalize_psycopg_url("postgresql://user:pw@localhost/")
    with pytest.raises(ValueError):
        _MODULE.normalize_psycopg_url("")


def test_validate_role_name_and_build_role_url() -> None:
    assert _MODULE.validate_role_name("viora_app") == "viora_app"
    with pytest.raises(ValueError):
        _MODULE.validate_role_name("Bad-Role; DROP TABLE users")

    admin = _MODULE.normalize_psycopg_url(
        "postgresql://postgres:adminpw@db.internal:5432/railway"
    )
    app_url = _MODULE.build_role_url(admin, "viora_app", "apppw")
    assert app_url == "postgresql+psycopg://viora_app:apppw@db.internal:5432/railway"

