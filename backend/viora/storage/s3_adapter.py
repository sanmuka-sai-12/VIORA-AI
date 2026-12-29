"""S3-compatible (Backblaze B2, Cloudflare R2, MinIO, AWS S3) immutable ArtifactStore."""

from __future__ import annotations

import hashlib
import io
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from botocore.exceptions import BotoCoreError, ClientError
from pydantic import SecretStr

from ..contracts import ArtifactVersionRef, TenantContext
from .ports import ArtifactStore
from .schemas import (
    DEFAULT_CHUNK_BYTES,
    DEFAULT_MAX_ARTIFACT_BYTES,
    ArtifactCorruptedError,
    ArtifactExistsError,
    ArtifactMetadata,
    ArtifactMissingError,
    ArtifactOversizedError,
    StorageAuthorizationError,
    StorageConfigurationError,
    StorageError,
    StoredArtifact,
    format_tenant_storage_key,
    validate_artifact_kind,
    validate_content_type,
)

_MISSING_CODES = frozenset({"404", "NoSuchKey", "NotFound"})
_PRECONDITION_CODES = frozenset({"412", "PreconditionFailed"})
_AUTH_ERROR_CODES = frozenset(
    {"403", "AccessDenied", "InvalidAccessKeyId", "SignatureDoesNotMatch"}
)

_META_TENANT_ID = "viora-tenant-id"
_META_KIND = "viora-kind"
_META_RESOURCE_ID = "viora-resource-id"
_META_VERSION_ID = "viora-version-id"
_META_SHA256 = "viora-sha256"
_META_CREATED_AT = "viora-created-at"


def normalize_s3_endpoint_url(
    raw_url: str | None, *, allow_local_http: bool = False
) -> str | None:
    """Validate an explicit S3 endpoint URL (HTTPS required except local test endpoints)."""
    if raw_url is None:
        return None
    cleaned = raw_url.strip().rstrip("/")
    if not cleaned:
        return None
    parts = urlsplit(cleaned)
    local_http = (
        allow_local_http
        and parts.scheme == "http"
        and parts.hostname in {"127.0.0.1", "localhost"}
    )
    if (
        (parts.scheme != "https" and not local_http)
        or not parts.hostname
        or parts.username
        or parts.password
        or parts.query
        or parts.fragment
    ):
        raise StorageConfigurationError(
            "S3_ENDPOINT_URL must be a valid HTTPS URL (e.g. https://s3.us-west-004.backblazeb2.com)"
        )
    _ = parts.port
    return cleaned


def _error_code(exc: Exception) -> str:
    resp = getattr(exc, "response", None)
    if isinstance(resp, dict):
        err = resp.get("Error") or {}
        code = err.get("Code")
        if code is not None:
            return str(code)
        meta = resp.get("ResponseMetadata") or {}
        status = meta.get("HTTPStatusCode")
        if status is not None:
            return str(status)
    return ""


def _normalize_metadata(raw: dict[str, Any] | None) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    return {str(k).lower(): str(v) for k, v in raw.items()}


class S3ArtifactStore(ArtifactStore):
    """Immutable, tenant-partitioned S3-compatible binary artifact store.

    Works with Backblaze B2, Cloudflare R2, MinIO, and AWS S3 using SigV4 and
    path-style addressing. Credentials are never logged or included in errors.
    """

    def __init__(
        self,
        *,
        bucket_name: str,
        endpoint_url: str | None = None,
        region_name: str | None = None,
        access_key_id: SecretStr | None = None,
        secret_access_key: SecretStr | None = None,
        key_prefix: str = "",
        max_artifact_bytes: int = DEFAULT_MAX_ARTIFACT_BYTES,
        allow_local_http: bool = False,
        use_if_none_match: bool | None = None,
        client: Any | None = None,
    ) -> None:
        cleaned_bucket = bucket_name.strip()
        if not cleaned_bucket:
            raise StorageConfigurationError("S3_BUCKET_NAME must not be empty")
        if max_artifact_bytes <= 0:
            raise StorageConfigurationError("max_artifact_bytes must be positive")
        validated_endpoint = normalize_s3_endpoint_url(
            endpoint_url, allow_local_http=allow_local_http
        )
        cleaned_region = (region_name or "").strip() or None
        cleaned_prefix = key_prefix.strip().strip("/")
        if ".." in cleaned_prefix.split("/") or "\\" in cleaned_prefix:
            raise StorageConfigurationError("Invalid S3 key prefix")

        self.bucket_name = cleaned_bucket
        self.endpoint_url = validated_endpoint
        self.region_name = cleaned_region
        self.key_prefix = cleaned_prefix
        self.max_artifact_bytes = max_artifact_bytes
        if use_if_none_match is None:
            host = (urlsplit(validated_endpoint).hostname or "").lower() if validated_endpoint else ""
            # Backblaze B2 S3 closes the connection on PutObject with If-None-Match: *.
            self.use_if_none_match = not host.endswith(".backblazeb2.com")
        else:
            self.use_if_none_match = use_if_none_match

        if client is not None:
            self._client = client
            return

        raw_key_id = access_key_id.get_secret_value().strip() if access_key_id else ""
        raw_secret = (
            secret_access_key.get_secret_value().strip() if secret_access_key else ""
        )
        if not raw_key_id or not raw_secret:
            raise StorageConfigurationError(
                "S3_ACCESS_KEY_ID and S3_SECRET_ACCESS_KEY are required when STORAGE_PROVIDER=s3"
            )

        import boto3
        from botocore.config import Config

        boto_cfg = Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
            connect_timeout=10,
            read_timeout=30,
            retries={"max_attempts": 2, "mode": "standard"},
        )
        kwargs: dict[str, Any] = {
            "service_name": "s3",
            "aws_access_key_id": raw_key_id,
            "aws_secret_access_key": raw_secret,
            "config": boto_cfg,
        }
        if validated_endpoint is not None:
            kwargs["endpoint_url"] = validated_endpoint
        if cleaned_region is not None:
            kwargs["region_name"] = cleaned_region
        self._client = boto3.client(**kwargs)

    def __repr__(self) -> str:
        safe_host = None
        if self.endpoint_url:
            parsed = urlsplit(self.endpoint_url)
            safe_host = f"{parsed.scheme}://{parsed.hostname}"
        return (
            f"<S3ArtifactStore bucket={self.bucket_name!r} "
            f"region={self.region_name!r} endpoint={safe_host!r}>"
        )

    def _effective_max_bytes(self, max_bytes: int | None) -> int:
        if max_bytes is None:
            return self.max_artifact_bytes
        if max_bytes <= 0:
            raise StorageConfigurationError("max_bytes limit must be positive")
        return min(max_bytes, self.max_artifact_bytes)

    def _require_tenant_match(
        self, context: TenantContext, artifact: ArtifactVersionRef
    ) -> None:
        if context.tenant_id != artifact.tenant_id:
            raise StorageAuthorizationError(
                "Tenant context does not match target artifact"
            )

    def _object_key(self, tenant_id: UUID, resource_id: UUID, version_id: UUID) -> str:
        base = format_tenant_storage_key(tenant_id, resource_id, version_id)
        if self.key_prefix:
            return f"{self.key_prefix}/{base}"
        return base

    def _head_or_none(self, key: str) -> dict[str, Any] | None:
        try:
            return self._client.head_object(Bucket=self.bucket_name, Key=key)
        except (ClientError, BotoCoreError) as exc:
            code = _error_code(exc)
            if code in _MISSING_CODES:
                return None
            if code in _AUTH_ERROR_CODES:
                raise StorageConfigurationError(
                    "S3 storage credentials or bucket permissions rejected"
                ) from None
            raise StorageError(
                "storage_backend_error", "Failed to inspect object in S3 storage"
            ) from None

    def put_bytes(
        self,
        context: TenantContext,
        data: bytes,
        *,
        kind: str,
        resource_id: UUID,
        content_type: str = "application/octet-stream",
        artifact_id: UUID | None = None,
        version_id: UUID | None = None,
        max_bytes: int | None = None,
    ) -> StoredArtifact:
        if not isinstance(data, (bytes, bytearray)):
            raise TypeError("data must be bytes-like")
        raw = bytes(data)
        limit = self._effective_max_bytes(max_bytes)
        if len(raw) > limit:
            raise ArtifactOversizedError(
                f"Artifact size {len(raw)} exceeds maximum permitted limit {limit}"
            )
        return self.put_stream(
            context,
            (
                (
                    raw[i : i + DEFAULT_CHUNK_BYTES]
                    for i in range(0, len(raw), DEFAULT_CHUNK_BYTES)
                )
                if raw
                else (b"",)
            ),
            kind=kind,
            resource_id=resource_id,
            content_type=content_type,
            artifact_id=artifact_id,
            version_id=version_id,
            max_bytes=limit,
        )

    def put_stream(
        self,
        context: TenantContext,
        chunks: Iterable[bytes],
        *,
        kind: str,
        resource_id: UUID,
        content_type: str = "application/octet-stream",
        artifact_id: UUID | None = None,
        version_id: UUID | None = None,
        max_bytes: int | None = None,
    ) -> StoredArtifact:
        validated_kind = validate_artifact_kind(kind)
        validated_ct = validate_content_type(content_type)
        limit = self._effective_max_bytes(max_bytes)
        target_resource = artifact_id or resource_id
        target_version = version_id or uuid4()
        storage_key = self._object_key(
            context.tenant_id, target_resource, target_version
        )

        # Read and verify bounds + digest before touching remote storage.
        buf = io.BytesIO()
        digest = hashlib.sha256()
        total_bytes = 0
        for chunk in chunks:
            if not isinstance(chunk, (bytes, bytearray)):
                raise ArtifactCorruptedError("Storage stream yielded non-bytes chunk")
            chunk_bytes = bytes(chunk)
            total_bytes += len(chunk_bytes)
            if total_bytes > limit:
                raise ArtifactOversizedError(
                    f"Artifact stream exceeded maximum permitted limit {limit}"
                )
            if chunk_bytes:
                digest.update(chunk_bytes)
                buf.write(chunk_bytes)

        if self._head_or_none(storage_key) is not None:
            raise ArtifactExistsError()

        sha_hex = digest.hexdigest()
        created_at = datetime.now(UTC)
        buf.seek(0)
        put_kwargs: dict[str, Any] = {
            "Bucket": self.bucket_name,
            "Key": storage_key,
            "Body": buf,
            "ContentLength": total_bytes,
            "ContentType": validated_ct,
            "Metadata": {
                _META_TENANT_ID: str(context.tenant_id),
                _META_KIND: validated_kind,
                _META_RESOURCE_ID: str(target_resource),
                _META_VERSION_ID: str(target_version),
                _META_SHA256: sha_hex,
                _META_CREATED_AT: created_at.isoformat(),
            },
        }
        if self.use_if_none_match:
            put_kwargs["IfNoneMatch"] = "*"
        try:
            self._client.put_object(**put_kwargs)
        except (ClientError, BotoCoreError) as exc:
            code = _error_code(exc)
            if code in _PRECONDITION_CODES:
                raise ArtifactExistsError() from None
            if code in _AUTH_ERROR_CODES:
                raise StorageConfigurationError(
                    "S3 storage credentials or bucket permissions rejected"
                ) from None
            raise StorageError(
                "storage_backend_error", "Failed to write object to S3 storage"
            ) from None

        ref = ArtifactVersionRef(
            tenant_id=context.tenant_id,
            kind=validated_kind,
            resource_id=target_resource,
            version_id=target_version,
            sha256=sha_hex,
        )
        metadata = ArtifactMetadata(
            ref=ref,
            content_type=validated_ct,
            byte_size=total_bytes,
            created_at=created_at,
        )
        return StoredArtifact(metadata=metadata, storage_key=storage_key)

    def stream(
        self,
        context: TenantContext,
        artifact: ArtifactVersionRef,
        *,
        chunk_size: int = DEFAULT_CHUNK_BYTES,
        max_bytes: int | None = None,
    ) -> Iterator[bytes]:
        if chunk_size <= 0:
            raise StorageConfigurationError("chunk_size must be positive")
        self._require_tenant_match(context, artifact)
        limit = self._effective_max_bytes(max_bytes)
        storage_key = self._object_key(
            artifact.tenant_id, artifact.resource_id, artifact.version_id
        )
        try:
            resp = self._client.get_object(Bucket=self.bucket_name, Key=storage_key)
        except (ClientError, BotoCoreError) as exc:
            code = _error_code(exc)
            if code in _MISSING_CODES:
                raise ArtifactMissingError() from None
            if code in _AUTH_ERROR_CODES:
                raise StorageConfigurationError(
                    "S3 storage credentials or bucket permissions rejected"
                ) from None
            raise StorageError(
                "storage_backend_error", "Failed to read object from S3 storage"
            ) from None

        content_length = resp.get("ContentLength")
        body = resp["Body"]
        if isinstance(content_length, int) and content_length > limit:
            body.close()
            raise ArtifactOversizedError(
                f"Stored artifact size {content_length} exceeds read limit {limit}"
            )

        def _generator() -> Iterator[bytes]:
            digest = hashlib.sha256()
            read_total = 0
            try:
                for chunk in body.iter_chunks(chunk_size=chunk_size):
                    if not chunk:
                        continue
                    read_total += len(chunk)
                    if read_total > limit:
                        raise ArtifactOversizedError(
                            "Artifact exceeded bounded read size"
                        )
                    digest.update(chunk)
                    yield chunk
                if digest.hexdigest() != artifact.sha256:
                    raise ArtifactCorruptedError()
            finally:
                body.close()

        return _generator()

    def read(self, context: TenantContext, artifact: ArtifactVersionRef) -> bytes:
        return b"".join(self.stream(context, artifact))

    def inspect(
        self, context: TenantContext, artifact: ArtifactVersionRef
    ) -> ArtifactMetadata:
        self._require_tenant_match(context, artifact)
        storage_key = self._object_key(
            artifact.tenant_id, artifact.resource_id, artifact.version_id
        )
        head = self._head_or_none(storage_key)
        if head is None:
            raise ArtifactMissingError()
        meta = _normalize_metadata(head.get("Metadata"))
        stored_sha = meta.get(_META_SHA256)
        if stored_sha is not None and stored_sha != artifact.sha256:
            raise ArtifactCorruptedError("Metadata digest mismatch")
        raw_created = meta.get(_META_CREATED_AT)
        if raw_created:
            created_at = datetime.fromisoformat(raw_created)
        else:
            last_mod = head.get("LastModified")
            created_at = (
                last_mod.astimezone(UTC)
                if isinstance(last_mod, datetime)
                else datetime.now(UTC)
            )
        content_type = str(head.get("ContentType") or "application/octet-stream").split(
            ";", 1
        )[0].strip().lower()
        byte_size = int(head.get("ContentLength") or 0)
        return ArtifactMetadata(
            ref=artifact,
            content_type=content_type,
            byte_size=byte_size,
            created_at=created_at,
        )

    def exists(self, context: TenantContext, artifact: ArtifactVersionRef) -> bool:
        self._require_tenant_match(context, artifact)
        storage_key = self._object_key(
            artifact.tenant_id, artifact.resource_id, artifact.version_id
        )
        return self._head_or_none(storage_key) is not None

    def delete_uncommitted(
        self, context: TenantContext, artifact: ArtifactVersionRef
    ) -> bool:
        self._require_tenant_match(context, artifact)
        storage_key = self._object_key(
            artifact.tenant_id, artifact.resource_id, artifact.version_id
        )
        head = self._head_or_none(storage_key)
        if head is None:
            return False
        meta = _normalize_metadata(head.get("Metadata"))
        stored_sha = meta.get(_META_SHA256)
        if stored_sha is not None and stored_sha != artifact.sha256:
            raise ArtifactCorruptedError(
                "Refusing compensating delete for mismatched artifact digest"
            )
        try:
            self._client.delete_object(Bucket=self.bucket_name, Key=storage_key)
        except (ClientError, BotoCoreError) as exc:
            code = _error_code(exc)
            if code in _AUTH_ERROR_CODES:
                raise StorageConfigurationError(
                    "S3 storage credentials or bucket permissions rejected"
                ) from None
            raise StorageError(
                "storage_backend_error", "Failed to delete object from S3 storage"
            ) from None
        return True
