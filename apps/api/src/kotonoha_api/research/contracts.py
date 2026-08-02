from dataclasses import dataclass, field
from typing import Any

from kotonoha_api.domain.enums import LiteratureProvider, LiteratureRecordKind


@dataclass(frozen=True, slots=True)
class NormalizedLiterature:
    provider: LiteratureProvider
    external_id: str
    kind: LiteratureRecordKind
    title: str
    abstract: str | None = None
    year: int | None = None
    publication_date: str | None = None
    language_code: str | None = None
    doi: str | None = None
    url: str | None = None
    container_title: str | None = None
    authors: list[dict[str, Any]] = field(default_factory=list)
    identifiers: dict[str, Any] = field(default_factory=dict)
    open_access: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)
    source_url: str | None = None
    source_version: int | None = None


@dataclass(frozen=True, slots=True)
class WebSearchHit:
    title: str
    url: str
    snippet: str | None = None
    source_name: str | None = None
    published_date: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ProviderSearchResult:
    literature: tuple[NormalizedLiterature, ...] = ()
    web_hits: tuple[WebSearchHit, ...] = ()


@dataclass(frozen=True, slots=True)
class ZoteroSyncBatch:
    items: tuple[NormalizedLiterature, ...]
    deleted_item_keys: tuple[str, ...]
    library_version: int
    api_version: str
    schema_version: str | None


@dataclass(frozen=True, slots=True)
class ResearchProviderStatus:
    provider: LiteratureProvider
    configured: bool
    purpose: str
    credential: str | None
    local_only: bool = False
