"""Unit tests for generic S3-compatible ArtifactStore adapter and config wiring."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
from botocore.exceptions import ClientError
from pydantic import SecretStr
from viora.config import Settings
from viora.contracts import ArtifactVersionRef, TenantContext
from viora.ports import Storage
from viora.storage.public import (
    ArtifactCorruptedError,
    ArtifactExistsError,
    ArtifactMissingError,
    ArtifactOversizedError,
    LocalFilesystemArtifactStore,
    S3ArtifactStore,
    StorageAuthorizationError,
    StorageConfigurationError,
    build_artifact_store_from_settings,
    normalize_s3_endpoint_url,
)


class _FakeS3Error(ClientError):
    def __init__(self, code: str, status: int) -> None:
        super().__init__(
            {
                "Error": {"Code": code, "Message": code},
                "ResponseMetadata": {"HTTPStatusCode": status},
            },
            "S3Operation",
        )


class _FakeBody:
    def __init__(self, data: bytes) -> None:
        self._data = data
        self.closed = False

    def iter_chunks(self, chunk_size: int = 65536):
        for i in range(0, len(self._data), chunk_size):
            yield self._data[i : i + chunk_size]

    def close(self) -> None:
        self.closed = True


class _FakeS3Client:
    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], dict[str, Any]] = {}
        self.raise_on_head: Exception | None = None
        self.raise_on_put: Exception | None = None

    def head_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        if self.raise_on_head is not None:
            raise self.raise_on_head
        obj = self.objects.get((Bucket, Key))
        if obj is None:
            raise _FakeS3Error("404", 404)
        return {
            "ContentType": obj["ContentType"],
            "ContentLength": len(obj["Body"]),
            "LastModified": obj["LastModified"],
            "Metadata": dict(obj["Metadata"]),
        }

    def put_object(
        self,
        *,
        Bucket: str,
        Key: str,
        Body: Any,
        ContentLength: int,
        ContentType: str,
        IfNoneMatch: str | None = None,
        Metadata: dict[str, str],
    ) -> dict[str, Any]:
        if self.raise_on_put is not None:
            raise self.raise_on_put
        if IfNoneMatch == "*" and (Bucket, Key) in self.objects:
            raise _FakeS3Error("PreconditionFailed", 412)
        raw = Body.read()
        assert len(raw) == ContentLength
        self.objects[(Bucket, Key)] = {
            "Body": raw,
            "ContentType": ContentType,
            "Metadata": dict(Metadata),
            "LastModified": datetime.now(UTC),
        }
        return {}

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        obj = self.objects.get((Bucket, Key))
        if obj is None:
            raise _FakeS3Error("NoSuchKey", 404)
        return {
            "Body": _FakeBody(obj["Body"]),
            "ContentLength": len(obj["Body"]),
            "ContentType": obj["ContentType"],
            "Metadata": dict(obj["Metadata"]),
        }

    def delete_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        self.objects.pop((Bucket, Key), None)
        return {}


def _ctx() -> TenantContext:
    return TenantContext(
        actor_id=uuid4(),
        tenant_id=uuid4(),
        roles=frozenset({"institution_admin"}),
    )


def test_s3_store_roundtrip_immutability_and_tenant_isolation() -> None:
    fake = _FakeS3Client()
    store = S3ArtifactStore(
        bucket_name="viora-test-bucket",
        endpoint_url="https://s3.us-west-004.backblazeb2.com",
        region_name="us-west-004",
        access_key_id=SecretStr("SENSITIVE-KEY-ID"),
        secret_access_key=SecretStr("SENSITIVE-SECRET"),
        client=fake,
    )
    assert "SENSITIVE-KEY-ID" not in repr(store)
    assert "SENSITIVE-SECRET" not in repr(store)
    assert store.use_if_none_match is False

    r2_store = S3ArtifactStore(
        bucket_name="viora-r2-bucket",
        endpoint_url="https://acct.r2.cloudflarestorage.com",
        client=fake,
    )
    assert r2_store.use_if_none_match is True

    ctx = _ctx()
    other_ctx = _ctx()
    doc_id = uuid4()
    payload = b"%PDF-1.4\nBackblaze B2 compatible roundtrip\n"

    stored = store.put_bytes(
        ctx,
        payload,
        kind="source_document",
        resource_id=doc_id,
        content_type="application/pdf",
    )
    ref = stored.metadata.ref
    assert stored.storage_key == f"tenants/{ctx.tenant_id}/{doc_id}/{ref.version_id}"
    assert store.exists(ctx, ref) is True

    legacy: Storage = store
    assert legacy.read(ctx, ref) == payload
    assert store.inspect(ctx, ref).content_type == "application/pdf"
    assert store.inspect(ctx, ref).byte_size == len(payload)

    # Duplicate immutable write rejected
    with pytest.raises(ArtifactExistsError):
        store.put_bytes(
            ctx,
            payload,
            kind="source_document",
            resource_id=doc_id,
            version_id=ref.version_id,
            content_type="application/pdf",
        )

    # Tenant isolation enforced on every method
    with pytest.raises(StorageAuthorizationError):
        store.read(other_ctx, ref)
    with pytest.raises(StorageAuthorizationError):
        list(store.stream(other_ctx, ref))
    with pytest.raises(StorageAuthorizationError):
        store.inspect(other_ctx, ref)
    with pytest.raises(StorageAuthorizationError):
        store.exists(other_ctx, ref)
    with pytest.raises(StorageAuthorizationError):
        store.delete_uncommitted(other_ctx, ref)

    # Delete succeeds once, returns False on repeat
    assert store.delete_uncommitted(ctx, ref) is True
    assert store.delete_uncommitted(ctx, ref) is False
    assert store.exists(ctx, ref) is False
    with pytest.raises(ArtifactMissingError):
        store.read(ctx, ref)


def test_s3_store_oversize_precondition_corruption_and_auth_errors() -> None:
    fake = _FakeS3Client()
    store = S3ArtifactStore(
        bucket_name="viora-test-bucket",
        max_artifact_bytes=100,
        client=fake,
    )
    ctx = _ctx()
    res_id = uuid4()

    with pytest.raises(ArtifactOversizedError):
        store.put_stream(
            ctx,
            [b"a" * 60, b"b" * 60],
            kind="source_document",
            resource_id=res_id,
        )
    assert fake.objects == {}

    stored = store.put_bytes(
        ctx,
        b"good-data",
        kind="source_document",
        resource_id=res_id,
    )
    ref = stored.metadata.ref
    bad_ref = ArtifactVersionRef(
        tenant_id=ref.tenant_id,
        kind=ref.kind,
        resource_id=ref.resource_id,
        version_id=ref.version_id,
        sha256="0" * 64,
    )
    with pytest.raises(ArtifactCorruptedError):
        store.read(ctx, bad_ref)
    with pytest.raises(ArtifactCorruptedError):
        store.inspect(ctx, bad_ref)
    with pytest.raises(ArtifactCorruptedError):
        store.delete_uncommitted(ctx, bad_ref)

    fake.raise_on_put = _FakeS3Error("PreconditionFailed", 412)
    with pytest.raises(ArtifactExistsError):
        store.put_bytes(ctx, b"race", kind="source_document", resource_id=uuid4())

    fake.raise_on_put = None
    fake.raise_on_head = _FakeS3Error("AccessDenied", 403)
    with pytest.raises(StorageConfigurationError):
        store.exists(ctx, ref)


def test_endpoint_validation_and_settings_factory() -> None:
    assert (
        normalize_s3_endpoint_url("https://s3.us-west-004.backblazeb2.com/")
        == "https://s3.us-west-004.backblazeb2.com"
    )
    with pytest.raises(StorageConfigurationError):
        normalize_s3_endpoint_url("http://s3.us-west-004.backblazeb2.com")
    with pytest.raises(StorageConfigurationError):
        normalize_s3_endpoint_url("https://user:pass@s3.us-west-004.backblazeb2.com")

    local_settings = Settings(
        database_url=SecretStr("postgresql+psycopg://u:p@127.0.0.1:5432/viora"),
    )
    assert isinstance(
        build_artifact_store_from_settings(local_settings),
        LocalFilesystemArtifactStore,
    )

    s3_settings = Settings(
        database_url=SecretStr("postgresql+psycopg://u:p@127.0.0.1:5432/viora"),
        environment="production",
        storage_provider="s3",
        s3_bucket_name="viora-b2-bucket",
        s3_endpoint_url="https://s3.us-west-004.backblazeb2.com",
        s3_region="us-west-004",
        s3_access_key_id=SecretStr("test-key-id"),
        s3_secret_access_key=SecretStr("test-secret"),
    )
    built = build_artifact_store_from_settings(s3_settings)
    assert isinstance(built, S3ArtifactStore)
    assert built.bucket_name == "viora-b2-bucket"

    with pytest.raises(ValueError, match="S3_BUCKET_NAME"):
        Settings(
            database_url=SecretStr("postgresql+psycopg://u:p@127.0.0.1:5432/viora"),
            storage_provider="s3",
            s3_access_key_id=SecretStr("k"),
            s3_secret_access_key=SecretStr("s"),
        )
