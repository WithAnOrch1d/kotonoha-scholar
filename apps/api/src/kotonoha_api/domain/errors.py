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


class ModelTaskConflictError(DomainError):
    """A model task transition or immutable payload check failed."""


class ConsentRequiredError(ModelTaskConflictError):
    """A cloud call lacks an active grant for its exact payload."""


class ModelBudgetExceededError(DomainError):
    """A request exceeds its token, byte, or estimated cost budget."""


class ProviderUnavailableError(DomainError):
    """The selected model provider has no usable in-memory configuration."""


class ResearchProviderError(DomainError):
    """A Zotero or external research provider returned an unusable response."""


class InvalidResearchRequestError(DomainError):
    """A research request violates a known provider or resource limit."""


class ExternalActionConflictError(DomainError):
    """An external search or download failed its state or exact-payload check."""


class UnsafeExternalResourceError(DomainError):
    """An external URL, license, redirect, or downloaded payload is unsafe."""


class WorkflowConflictError(DomainError):
    """A workflow transition is invalid for its current state."""


class WorkflowIntegrityError(WorkflowConflictError):
    """A workflow checkpoint, approval, or replay payload failed integrity checks."""


class ToolPermissionError(DomainError):
    """A workflow attempted to execute a tool outside its allowlist."""
