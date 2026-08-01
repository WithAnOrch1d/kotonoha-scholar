import hashlib
import os
import re
import tempfile
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import BinaryIO

from kotonoha_api.domain.errors import (
    ArtifactIntegrityError,
    UnsafeStorageKeyError,
    UploadTooLargeError,
)

SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
STORAGE_KEY_PATTERN = re.compile(
    r"^sha256/(?P<first>[0-9a-f]{2})/(?P<second>[0-9a-f]{2})/(?P<digest>[0-9a-f]{64})$"
)


@dataclass(frozen=True, slots=True)
class StoredArtifact:
    sha256: str
    storage_key: str
    byte_size: int


class ArtifactStore:
    """Content-addressed local storage with atomic, immutable writes."""

    chunk_size = 1024 * 1024

    def __init__(self, root: Path) -> None:
        self.root = root.expanduser().resolve()

    @staticmethod
    def storage_key_for(sha256: str) -> str:
        if not SHA256_PATTERN.fullmatch(sha256):
            raise ArtifactIntegrityError("expected a lowercase SHA-256 hex digest")
        return f"sha256/{sha256[:2]}/{sha256[2:4]}/{sha256}"

    def put_bytes(self, data: bytes, *, expected_sha256: str | None = None) -> StoredArtifact:
        return self.put_stream(BytesIO(data), expected_sha256=expected_sha256)

    def put_stream(
        self,
        stream: BinaryIO,
        *,
        expected_sha256: str | None = None,
        max_bytes: int | None = None,
    ) -> StoredArtifact:
        if expected_sha256 is not None and not SHA256_PATTERN.fullmatch(expected_sha256):
            raise ArtifactIntegrityError("expected a lowercase SHA-256 hex digest")
        if max_bytes is not None and max_bytes < 1:
            raise ValueError("maximum artifact size must be positive")

        temporary_root = self.root / ".tmp"
        temporary_root.mkdir(parents=True, exist_ok=True)
        temporary_path: Path | None = None

        try:
            digest = hashlib.sha256()
            byte_size = 0
            with tempfile.NamedTemporaryFile(dir=temporary_root, delete=False) as temporary:
                temporary_path = Path(temporary.name)
                while chunk := stream.read(self.chunk_size):
                    digest.update(chunk)
                    byte_size += len(chunk)
                    if max_bytes is not None and byte_size > max_bytes:
                        raise UploadTooLargeError(
                            f"upload exceeds the configured {max_bytes}-byte limit"
                        )
                    temporary.write(chunk)
                temporary.flush()
                os.fsync(temporary.fileno())

            sha256 = digest.hexdigest()
            if expected_sha256 is not None and sha256 != expected_sha256:
                raise ArtifactIntegrityError(
                    f"artifact SHA-256 mismatch: expected {expected_sha256}, received {sha256}"
                )

            storage_key = self.storage_key_for(sha256)
            target = self.resolve(storage_key)
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.link(temporary_path, target)
            except FileExistsError:
                self._validate_existing(target, sha256=sha256, byte_size=byte_size)

            return StoredArtifact(sha256=sha256, storage_key=storage_key, byte_size=byte_size)
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

    def resolve(self, storage_key: str) -> Path:
        match = STORAGE_KEY_PATTERN.fullmatch(storage_key)
        if match is None:
            raise UnsafeStorageKeyError("invalid artifact storage key")
        digest = match.group("digest")
        if match.group("first") != digest[:2] or match.group("second") != digest[2:4]:
            raise UnsafeStorageKeyError("artifact storage key does not match its digest")

        target = (self.root / storage_key).resolve(strict=False)
        if not target.is_relative_to(self.root):
            raise UnsafeStorageKeyError("artifact storage key escapes the configured root")
        return target

    def open(self, storage_key: str) -> BinaryIO:
        target = self.resolve(storage_key)
        if not target.is_file():
            raise FileNotFoundError(storage_key)
        return target.open("rb")

    def read_bytes(self, storage_key: str) -> bytes:
        with self.open(storage_key) as artifact:
            return artifact.read()

    def verify(self, storage_key: str) -> StoredArtifact:
        target = self.resolve(storage_key)
        if not target.is_file():
            raise FileNotFoundError(storage_key)
        expected_sha256 = target.name
        digest = hashlib.sha256()
        byte_size = 0
        with target.open("rb") as artifact:
            while chunk := artifact.read(self.chunk_size):
                digest.update(chunk)
                byte_size += len(chunk)
        if digest.hexdigest() != expected_sha256:
            raise ArtifactIntegrityError("stored artifact bytes do not match their storage key")
        return StoredArtifact(
            sha256=expected_sha256,
            storage_key=storage_key,
            byte_size=byte_size,
        )

    def _validate_existing(self, target: Path, *, sha256: str, byte_size: int) -> None:
        if target.stat().st_size != byte_size:
            raise ArtifactIntegrityError("existing artifact size does not match its storage key")

        digest = hashlib.sha256()
        with target.open("rb") as artifact:
            while chunk := artifact.read(self.chunk_size):
                digest.update(chunk)
        if digest.hexdigest() != sha256:
            raise ArtifactIntegrityError("existing artifact bytes do not match their storage key")
