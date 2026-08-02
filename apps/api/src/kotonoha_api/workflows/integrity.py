import hashlib
import hmac
import json
import os
import secrets
import stat
from pathlib import Path

from kotonoha_api.domain.errors import WorkflowIntegrityError


def canonical_bytes(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def sha256_json(value: object) -> str:
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


class IntegritySigner:
    def __init__(self, key: bytes) -> None:
        if len(key) < 32:
            raise WorkflowIntegrityError("workflow signing key must contain at least 32 bytes")
        self._key = key

    @classmethod
    def from_file(cls, path: Path) -> "IntegritySigner":
        return cls(_load_or_create_key(path))

    def sign(self, value: object) -> str:
        return hmac.new(self._key, canonical_bytes(value), hashlib.sha256).hexdigest()

    def verify(self, value: object, signature: str) -> bool:
        return hmac.compare_digest(self.sign(value), signature)


def _load_or_create_key(path: Path) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    no_follow = getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(
            path,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | no_follow,
            0o600,
        )
    except FileExistsError:
        descriptor = os.open(path, os.O_RDONLY | no_follow)
        try:
            metadata = os.fstat(descriptor)
            if not stat.S_ISREG(metadata.st_mode):
                raise WorkflowIntegrityError("workflow signing key is not a regular file")
            if stat.S_IMODE(metadata.st_mode) & 0o077:
                raise WorkflowIntegrityError("workflow signing key permissions must be 600")
            value = os.read(descriptor, 4096)
        finally:
            os.close(descriptor)
        if len(value) != 32:
            raise WorkflowIntegrityError("workflow signing key file is malformed") from None
        return value
    else:
        value = secrets.token_bytes(32)
        try:
            os.write(descriptor, value)
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        return value
