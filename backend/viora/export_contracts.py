"""Export the aggregate consumed by OpenAPI client generators."""

import json
from pathlib import Path
from typing import Any

from pydantic.json_schema import models_json_schema

from .contracts import (
    ArtifactVersionRef,
    IdempotentRequest,
    JobAcceptance,
    JobStatus,
    SourceEvidence,
    TenantContext,
)
from .main import create_app

STANDARD_422_DESCRIPTION = "Unprocessable Entity"
_DEFAULT_422_DESCRIPTIONS = frozenset({"Unprocessable Content", "Unprocessable Entity"})


def standardize_default_422_descriptions(spec: dict[str, Any]) -> dict[str, Any]:
    """Normalize environment-dependent default HTTP 422 descriptions across Python/FastAPI versions."""
    paths = spec.get("paths")
    if not isinstance(paths, dict):
        return spec
    for path_item in paths.values():
        if not isinstance(path_item, dict):
            continue
        for operation in path_item.values():
            if not isinstance(operation, dict):
                continue
            responses = operation.get("responses")
            if not isinstance(responses, dict):
                continue
            resp_422 = responses.get("422")
            if not isinstance(resp_422, dict):
                continue
            if resp_422.get("description") in _DEFAULT_422_DESCRIPTIONS:
                resp_422["description"] = STANDARD_422_DESCRIPTION
    return spec


def export(destination: Path) -> None:
    spec = standardize_default_422_descriptions(create_app().openapi())
    _, definitions = models_json_schema(
        [
            (model, "validation")
            for model in (
                ArtifactVersionRef,
                JobAcceptance,
                JobStatus,
                IdempotentRequest,
                SourceEvidence,
                TenantContext,
            )
        ],
        ref_template="#/components/schemas/{model}",
    )
    schemas = spec["components"]["schemas"]
    for name, schema in definitions.get("$defs", {}).items():
        if name in schemas and schemas[name] != schema:
            raise ValueError(f"Conflicting contract: {name}")
        schemas[name] = schema
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(
        (json.dumps(spec, indent=2, sort_keys=True) + "\n").encode("utf-8")
    )


if __name__ == "__main__":
    export(Path("contracts/http/openapi.json"))
