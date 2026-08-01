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


class ParsingError(DomainError):
    """A source document cannot be converted into the canonical parse model."""


class UnsupportedFormatError(ParsingError):
    """No parser is registered for the source document format."""


class InvalidDocumentError(ParsingError):
    """A document is malformed, unsafe, or missing a required package part."""


class OcrUnavailableError(ParsingError):
    """OCR is required but the configured OCR engine is unavailable."""


class UploadTooLargeError(DomainError):
    """An upload exceeded the configured streaming byte limit."""


class UnsafeUploadError(DomainError):
    """An upload has an unsupported name, format, or file signature."""


class JobStateConflictError(DomainError):
    """A requested job transition is invalid for its current state."""


class ParseExecutionError(ParsingError):
    """The isolated parser could not run or returned an invalid result."""
