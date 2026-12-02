"""Regression tests for deterministic OpenAPI contract export."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from viora import export_contracts


def test_standardize_default_422_descriptions_preserves_custom_and_schemas() -> None:
    schema_422 = {
        "application/json": {
            "schema": {"$ref": "#/components/schemas/ErrorResponse"},
        }
    }
    spec = {
        "paths": {
            "/items": {
                "post": {
                    "responses": {
                        "200": {"description": "Successful Response"},
                        "422": {
                            "description": "Unprocessable Content",
                            "content": schema_422,
                        },
                    }
                }
            },
            "/legacy": {
                "get": {
                    "responses": {
                        "422": {
                            "description": "Unprocessable Entity",
                            "content": schema_422,
                        }
                    }
                }
            },
            "/custom": {
                "put": {
                    "responses": {
                        "422": {
                            "description": "Custom domain validation failure",
                            "content": schema_422,
                        }
                    }
                }
            },
        },
        "components": {"schemas": {}},
    }

    normalized = export_contracts.standardize_default_422_descriptions(spec)
    assert normalized["paths"]["/items"]["post"]["responses"]["422"]["description"] == "Unprocessable Entity"
    assert normalized["paths"]["/items"]["post"]["responses"]["422"]["content"] == schema_422
    assert normalized["paths"]["/legacy"]["get"]["responses"]["422"]["description"] == "Unprocessable Entity"
    assert normalized["paths"]["/custom"]["put"]["responses"]["422"]["description"] == "Custom domain validation failure"
    assert normalized["paths"]["/custom"]["put"]["responses"]["422"]["content"] == schema_422


def test_export_writes_deterministic_422_description(monkeypatch, tmp_path: Path) -> None:
    fake_spec = {
        "paths": {
            "/ci-env": {
                "post": {
                    "responses": {
                        "422": {
                            "description": "Unprocessable Content",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/ErrorResponse"}
                                }
                            },
                        }
                    }
                }
            }
        },
        "components": {"schemas": {}},
    }
    monkeypatch.setattr(
        export_contracts,
        "create_app",
        lambda: SimpleNamespace(openapi=lambda: fake_spec),
    )

    out_file = tmp_path / "openapi.json"
    export_contracts.export(out_file)
    exported = json.loads(out_file.read_text(encoding="utf-8"))
    resp_422 = exported["paths"]["/ci-env"]["post"]["responses"]["422"]
    assert resp_422["description"] == "Unprocessable Entity"
    assert resp_422["content"]["application/json"]["schema"]["$ref"] == "#/components/schemas/ErrorResponse"
