import hashlib
from io import BytesIO

import pytest

from kotonoha_api.domain.errors import ArtifactIntegrityError, UnsafeStorageKeyError
from kotonoha_api.storage.artifact_store import ArtifactStore


def test_put_stream_is_content_addressed_and_does_not_rewrite_duplicates(
    artifact_store: ArtifactStore,
) -> None:
    content = ("境界空間としての霧郷" * 1000).encode()

    first = artifact_store.put_stream(BytesIO(content))
    target = artifact_store.resolve(first.storage_key)
    first_modified_at = target.stat().st_mtime_ns
    second = artifact_store.put_bytes(content)

    assert first == second
    assert first.sha256 == hashlib.sha256(content).hexdigest()
    assert first.byte_size == len(content)
    assert first.storage_key == f"sha256/{first.sha256[:2]}/{first.sha256[2:4]}/{first.sha256}"
    assert target.stat().st_mtime_ns == first_modified_at
    assert artifact_store.read_bytes(first.storage_key) == content
    assert list((artifact_store.root / ".tmp").iterdir()) == []


def test_expected_hash_mismatch_leaves_no_artifact(artifact_store: ArtifactStore) -> None:
    with pytest.raises(ArtifactIntegrityError, match="mismatch"):
        artifact_store.put_bytes(b"actual bytes", expected_sha256="0" * 64)

    assert not (artifact_store.root / "sha256").exists()
    assert list((artifact_store.root / ".tmp").iterdir()) == []


@pytest.mark.parametrize(
    "unsafe_key",
    [
        "../paper.docx",
        "/etc/passwd",
        "sha256/aa/bb/not-a-hash",
        f"sha256/ff/ff/{'0' * 64}",
    ],
)
def test_resolve_rejects_unsafe_or_inconsistent_keys(
    artifact_store: ArtifactStore, unsafe_key: str
) -> None:
    with pytest.raises(UnsafeStorageKeyError):
        artifact_store.resolve(unsafe_key)


def test_existing_corruption_is_detected(artifact_store: ArtifactStore) -> None:
    content = b"immutable source bytes"
    stored = artifact_store.put_bytes(content)
    artifact_store.resolve(stored.storage_key).write_bytes(b"x" * len(content))

    with pytest.raises(ArtifactIntegrityError, match="existing artifact"):
        artifact_store.put_bytes(content)


def test_missing_artifact_raises_file_not_found(artifact_store: ArtifactStore) -> None:
    key = ArtifactStore.storage_key_for("a" * 64)

    with pytest.raises(FileNotFoundError):
        artifact_store.read_bytes(key)
