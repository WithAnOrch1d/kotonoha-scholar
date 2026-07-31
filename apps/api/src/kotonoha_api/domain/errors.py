class DomainError(Exception):
    """Base class for expected domain failures."""


class ResourceNotFoundError(DomainError):
    """The resource is absent or outside the caller's ownership scope."""


class ImmutableRecordError(DomainError):
    """An immutable file or version was changed after creation."""


class ArtifactIntegrityError(DomainError):
    """Stored bytes do not match their declared identity."""


class UnsafeStorageKeyError(DomainError):
    """A storage key is malformed or escapes the artifact root."""
