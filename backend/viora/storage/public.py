from pathlib import Path
from typing import TYPE_CHECKING

from .local_adapter import LocalFilesystemArtifactStore, resolve_safe_subpath
from .ports import ArtifactStore
from .s3_adapter import S3ArtifactStore, normalize_s3_endpoint_url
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
    StorageSecurityError,
    StoredArtifact,
    format_tenant_storage_key,
)

if TYPE_CHECKING:
    from ..config import Settings


def local_artifact_store(
    root_dir: str | Path,
    *,
    max_artifact_bytes: int = DEFAULT_MAX_ARTIFACT_BYTES,
) -> ArtifactStore:
    return LocalFilesystemArtifactStore(root_dir, max_artifact_bytes=max_artifact_bytes)


def s3_artifact_store(
    *,
    bucket_name: str,
    endpoint_url: str | None = None,
    region_name: str | None = None,
    access_key_id: object | None = None,
    secret_access_key: object | None = None,
    key_prefix: str = "",
    max_artifact_bytes: int = DEFAULT_MAX_ARTIFACT_BYTES,
    allow_local_http: bool = False,
) -> ArtifactStore:
    return S3ArtifactStore(
        bucket_name=bucket_name,
        endpoint_url=endpoint_url,
        region_name=region_name,
        access_key_id=access_key_id,  # type: ignore[arg-type]
        secret_access_key=secret_access_key,  # type: ignore[arg-type]
        key_prefix=key_prefix,
        max_artifact_bytes=max_artifact_bytes,
        allow_local_http=allow_local_http,
    )


def build_artifact_store_from_settings(
    settings: "Settings | None",
    *,
    max_artifact_bytes: int = DEFAULT_MAX_ARTIFACT_BYTES,
) -> ArtifactStore:
    """Construct the configured ArtifactStore backend (defaults to local filesystem)."""
    if settings is None or settings.storage_provider == "local":
        root_dir = settings.media_storage_dir if settings is not None else "./storage"
        return local_artifact_store(root_dir, max_artifact_bytes=max_artifact_bytes)
    if settings.storage_provider == "s3":
        if not settings.s3_bucket_name:
            raise StorageConfigurationError(
                "S3_BUCKET_NAME is required when STORAGE_PROVIDER=s3"
            )
        return S3ArtifactStore(
            bucket_name=settings.s3_bucket_name,
            endpoint_url=settings.s3_endpoint_url,
            region_name=settings.s3_region,
            access_key_id=settings.s3_access_key_id,
            secret_access_key=settings.s3_secret_access_key,
            key_prefix=settings.s3_key_prefix,
            max_artifact_bytes=max_artifact_bytes,
            allow_local_http=settings.environment != "production",
        )
    raise StorageConfigurationError(
        f"Unsupported STORAGE_PROVIDER: {settings.storage_provider!r}"
    )


__all__ = [
    "DEFAULT_CHUNK_BYTES",
    "DEFAULT_MAX_ARTIFACT_BYTES",
    "ArtifactCorruptedError",
    "ArtifactExistsError",
    "ArtifactMetadata",
    "ArtifactMissingError",
    "ArtifactOversizedError",
    "ArtifactStore",
    "LocalFilesystemArtifactStore",
    "S3ArtifactStore",
    "StorageAuthorizationError",
    "StorageConfigurationError",
    "StorageError",
    "StorageSecurityError",
    "StoredArtifact",
    "build_artifact_store_from_settings",
    "format_tenant_storage_key",
    "local_artifact_store",
    "normalize_s3_endpoint_url",
    "resolve_safe_subpath",
    "s3_artifact_store",
]
