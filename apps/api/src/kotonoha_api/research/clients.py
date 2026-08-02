import re
from collections.abc import Mapping
from typing import Any, Protocol, cast
from urllib.parse import quote

import httpx

from kotonoha_api.config import Settings
from kotonoha_api.domain.enums import LiteratureProvider, LiteratureRecordKind
from kotonoha_api.domain.errors import (
    InvalidResearchRequestError,
    ProviderUnavailableError,
    ResearchProviderError,
)
from kotonoha_api.research.contracts import (
    NormalizedLiterature,
    ProviderSearchResult,
    ResearchProviderStatus,
    WebSearchHit,
    ZoteroSyncBatch,
)

YEAR_PATTERN = re.compile(r"(?<!\d)(1[5-9]\d{2}|20\d{2}|21\d{2})(?!\d)")
DOI_PREFIX_PATTERN = re.compile(r"^https?://(?:dx\.)?doi\.org/", re.IGNORECASE)
BRAVE_MAX_QUERY_CHARS = 400
BRAVE_MAX_QUERY_WORDS = 50
BRAVE_PAGE_SIZE = 20


class ResearchRegistry(Protocol):
    def statuses(self) -> tuple[ResearchProviderStatus, ...]: ...

    def sync_zotero(self, *, since: int, max_items: int) -> ZoteroSyncBatch: ...

    def search(
        self, *, provider: LiteratureProvider, query: str, limit: int
    ) -> ProviderSearchResult: ...

    def close(self) -> None: ...


class ResearchClientRegistry:
    def __init__(self, settings: Settings, *, transport: httpx.BaseTransport | None = None) -> None:
        self.settings = settings
        self._client = httpx.Client(
            transport=transport,
            timeout=httpx.Timeout(
                settings.research_request_timeout_seconds,
                connect=settings.research_connect_timeout_seconds,
            ),
            follow_redirects=False,
            headers={"User-Agent": "Kotonoha-Scholar/0.1 (research assistant)"},
        )
        self._zotero_base = self._validated_zotero_base(settings.zotero_local_base_url)

    def statuses(self) -> tuple[ResearchProviderStatus, ...]:
        return (
            ResearchProviderStatus(
                LiteratureProvider.ZOTERO_LOCAL,
                True,
                "Zotero desktop read-only library synchronization",
                "Enable Zotero local API",
                local_only=True,
            ),
            ResearchProviderStatus(
                LiteratureProvider.OPENALEX,
                self.settings.openalex_api_key is not None,
                "Primary academic works search",
                "KOTONOHA_OPENALEX_API_KEY",
            ),
            ResearchProviderStatus(
                LiteratureProvider.CROSSREF,
                True,
                "DOI and publication metadata search",
                "KOTONOHA_CROSSREF_MAILTO (optional polite pool)",
            ),
            ResearchProviderStatus(
                LiteratureProvider.BRAVE,
                self.settings.brave_search_api_key is not None,
                "General web search",
                "KOTONOHA_BRAVE_SEARCH_API_KEY",
            ),
            ResearchProviderStatus(
                LiteratureProvider.UNPAYWALL,
                bool(self.settings.unpaywall_email),
                "Open-access location lookup by DOI",
                "KOTONOHA_UNPAYWALL_EMAIL",
            ),
        )

    def sync_zotero(self, *, since: int, max_items: int) -> ZoteroSyncBatch:
        headers = {"Zotero-API-Version": "3"}
        items: list[NormalizedLiterature] = []
        start = 0
        batch_size = min(100, max_items)
        library_version = since
        api_version = "3"
        schema_version: str | None = None
        while start < max_items:
            requested_limit = min(batch_size, max_items - start)
            response = self._request(
                "GET",
                f"{self._zotero_base}/users/0/items",
                headers=headers,
                params={
                    "format": "json",
                    "include": "data",
                    "since": since,
                    "start": start,
                    "limit": requested_limit,
                },
            )
            payload = self._json(response)
            if not isinstance(payload, list):
                raise ResearchProviderError("Zotero local API returned a non-list item payload")
            total_results = self._optional_integer_header(response.headers, "Total-Results")
            if total_results is not None and total_results > max_items:
                raise InvalidResearchRequestError(
                    "Zotero sync contains more changed items than the configured safety limit"
                )
            library_version = max(
                library_version,
                self._integer_header(response.headers, "Last-Modified-Version", since),
            )
            api_version = response.headers.get("Zotero-API-Version", api_version)
            schema_version = response.headers.get("Zotero-Schema-Version", schema_version)
            parsed = [self._parse_zotero_item(item) for item in payload]
            items.extend(item for item in parsed if item is not None)
            start += len(payload)
            if len(payload) < requested_limit or not payload:
                break
            if start >= max_items and total_results is None:
                self._ensure_zotero_sync_is_complete(
                    since=since,
                    start=start,
                    headers=headers,
                )

        deleted_response = self._request(
            "GET",
            f"{self._zotero_base}/users/0/deleted",
            headers=headers,
            params={"since": since},
        )
        deleted_payload = self._json(deleted_response)
        if not isinstance(deleted_payload, dict):
            raise ResearchProviderError("Zotero local API returned malformed deletion metadata")
        deleted = deleted_payload.get("items", [])
        if not isinstance(deleted, list):
            raise ResearchProviderError("Zotero deleted item list is malformed")
        library_version = max(
            library_version,
            self._integer_header(deleted_response.headers, "Last-Modified-Version", since),
        )
        return ZoteroSyncBatch(
            items=tuple(items),
            deleted_item_keys=tuple(str(item) for item in deleted),
            library_version=library_version,
            api_version=api_version,
            schema_version=schema_version,
        )

    def search(
        self, *, provider: LiteratureProvider, query: str, limit: int
    ) -> ProviderSearchResult:
        if provider is LiteratureProvider.OPENALEX:
            return self._search_openalex(query, limit)
        if provider is LiteratureProvider.CROSSREF:
            return self._search_crossref(query, limit)
        if provider is LiteratureProvider.BRAVE:
            return self._search_brave(query, limit)
        if provider is LiteratureProvider.UNPAYWALL:
            return self._search_unpaywall(query)
        raise InvalidResearchRequestError(f"{provider.value} is not an external search provider")

    def close(self) -> None:
        self._client.close()

    def _search_openalex(self, query: str, limit: int) -> ProviderSearchResult:
        key = self.settings.openalex_api_key
        if key is None:
            raise ProviderUnavailableError("OpenAlex API key is not configured")
        response = self._request(
            "GET",
            "https://api.openalex.org/works",
            params={
                "search": query,
                "per_page": limit,
                "api_key": key.get_secret_value(),
            },
        )
        payload = self._json_mapping(response, "OpenAlex")
        raw_results = payload.get("results", [])
        if not isinstance(raw_results, list):
            raise ResearchProviderError("OpenAlex results are malformed")
        items = tuple(
            parsed
            for raw in raw_results[:limit]
            if isinstance(raw, dict) and (parsed := self._parse_openalex(raw)) is not None
        )
        return ProviderSearchResult(literature=items)

    def _search_crossref(self, query: str, limit: int) -> ProviderSearchResult:
        params: dict[str, str | int] = {"query.bibliographic": query, "rows": limit}
        if self.settings.crossref_mailto:
            params["mailto"] = self.settings.crossref_mailto
        response = self._request(
            "GET",
            "https://api.crossref.org/works",
            params=params,
        )
        payload = self._json_mapping(response, "Crossref")
        message = payload.get("message", {})
        raw_items = message.get("items", []) if isinstance(message, dict) else []
        if not isinstance(raw_items, list):
            raise ResearchProviderError("Crossref results are malformed")
        items = tuple(
            parsed
            for raw in raw_items[:limit]
            if isinstance(raw, dict) and (parsed := self._parse_crossref(raw)) is not None
        )
        return ProviderSearchResult(literature=items)

    def _search_brave(self, query: str, limit: int) -> ProviderSearchResult:
        key = self.settings.brave_search_api_key
        if key is None:
            raise ProviderUnavailableError("Brave Search API key is not configured")
        validate_brave_query(query)
        hits: list[WebSearchHit] = []
        offset = 0
        while len(hits) < limit:
            count = min(BRAVE_PAGE_SIZE, limit - len(hits))
            response = self._request(
                "GET",
                "https://api.search.brave.com/res/v1/web/search",
                headers={
                    "X-Subscription-Token": key.get_secret_value(),
                    "Accept": "application/json",
                },
                params={"q": query, "count": count, "offset": offset},
            )
            payload = self._json_mapping(response, "Brave Search")
            web = payload.get("web", {})
            raw_results = web.get("results", []) if isinstance(web, dict) else []
            if not isinstance(raw_results, list):
                raise ResearchProviderError("Brave Search results are malformed")
            for raw in raw_results:
                if not isinstance(raw, dict):
                    continue
                title, url = _text(raw.get("title")), _text(raw.get("url"))
                if not title or not url:
                    continue
                profile = raw.get("profile", {})
                hits.append(
                    WebSearchHit(
                        title=title,
                        url=url,
                        snippet=_text(raw.get("description")),
                        source_name=(
                            _text(profile.get("long_name")) if isinstance(profile, dict) else None
                        ),
                        published_date=_text(raw.get("page_age")),
                        metadata={"language": raw.get("language")},
                    )
                )
                if len(hits) >= limit:
                    break
            query_metadata = payload.get("query", {})
            more_results = (
                query_metadata.get("more_results_available")
                if isinstance(query_metadata, dict)
                else None
            )
            if not raw_results or len(raw_results) < count or more_results is False or offset >= 9:
                break
            offset += 1
        return ProviderSearchResult(web_hits=tuple(hits))

    def _search_unpaywall(self, query: str) -> ProviderSearchResult:
        email = self.settings.unpaywall_email
        if not email:
            raise ProviderUnavailableError("Unpaywall email is not configured")
        doi = _normalize_doi(query)
        if not doi:
            raise InvalidResearchRequestError("Unpaywall lookup requires a DOI")
        response = self._request(
            "GET",
            f"https://api.unpaywall.org/v2/{quote(doi, safe='')}",
            params={"email": email},
        )
        raw = self._json_mapping(response, "Unpaywall")
        title = _text(raw.get("title"))
        if not title:
            raise ResearchProviderError("Unpaywall response has no title")
        best = raw.get("best_oa_location", {})
        open_access = _oa_location(best if isinstance(best, dict) else {})
        open_access.update(
            {
                "is_oa": bool(raw.get("is_oa")),
                "oa_status": raw.get("oa_status"),
            }
        )
        item = NormalizedLiterature(
            provider=LiteratureProvider.UNPAYWALL,
            external_id=doi,
            kind=_kind_from_crossref_type(_text(raw.get("genre"))),
            title=title,
            year=_integer(raw.get("year")),
            doi=doi,
            url=_text(raw.get("doi_url")),
            container_title=_text(raw.get("journal_name")),
            authors=_authors_from_unpaywall(raw.get("z_authors")),
            identifiers={"doi": doi},
            open_access=open_access,
            metadata={"updated": raw.get("updated")},
            source_url=f"https://api.unpaywall.org/v2/{quote(doi, safe='')}",
        )
        return ProviderSearchResult(literature=(item,))

    def _parse_zotero_item(self, raw: object) -> NormalizedLiterature | None:
        if not isinstance(raw, dict):
            return None
        data = raw.get("data", raw)
        if not isinstance(data, dict):
            return None
        key = _text(data.get("key")) or _text(raw.get("key"))
        title = _text(data.get("title")) or _text(data.get("filename"))
        if not key or not title:
            return None
        item_type = _text(data.get("itemType"))
        creators = data.get("creators", [])
        authors = _authors_from_zotero(creators)
        doi = _normalize_doi(_text(data.get("DOI")))
        date = _text(data.get("date"))
        container = (
            _text(data.get("publicationTitle"))
            or _text(data.get("bookTitle"))
            or _text(data.get("proceedingsTitle"))
        )
        return NormalizedLiterature(
            provider=LiteratureProvider.ZOTERO_LOCAL,
            external_id=key,
            kind=_kind_from_zotero_type(item_type),
            title=title,
            abstract=_text(data.get("abstractNote")),
            year=_year_from_text(date),
            publication_date=date,
            language_code=_text(data.get("language")),
            doi=doi,
            url=_text(data.get("url")),
            container_title=container,
            authors=authors,
            identifiers={
                key_name: value
                for key_name, value in {
                    "doi": doi,
                    "isbn": _text(data.get("ISBN")),
                    "issn": _text(data.get("ISSN")),
                    "zotero_key": key,
                }.items()
                if value
            },
            metadata={
                "item_type": item_type,
                "parent_item": data.get("parentItem"),
                "content_type": data.get("contentType"),
                "filename": data.get("filename"),
                "date_modified": data.get("dateModified"),
            },
            source_url=f"{self._zotero_base}/users/0/items/{key}",
            source_version=_integer(raw.get("version")) or _integer(data.get("version")),
        )

    @staticmethod
    def _parse_openalex(raw: Mapping[str, Any]) -> NormalizedLiterature | None:
        external_id = _text(raw.get("id"))
        title = _text(raw.get("display_name")) or _text(raw.get("title"))
        if not external_id or not title:
            return None
        doi = _normalize_doi(_text(raw.get("doi")))
        primary = raw.get("primary_location", {})
        primary = primary if isinstance(primary, dict) else {}
        source = primary.get("source", {})
        source = source if isinstance(source, dict) else {}
        best = raw.get("best_oa_location", {})
        best = best if isinstance(best, dict) else {}
        oa = raw.get("open_access", {})
        open_access = dict(oa) if isinstance(oa, dict) else {}
        open_access.update(_oa_location(best))
        return NormalizedLiterature(
            provider=LiteratureProvider.OPENALEX,
            external_id=external_id.rsplit("/", 1)[-1],
            kind=_kind_from_openalex_type(_text(raw.get("type"))),
            title=title,
            abstract=_abstract_from_inverted_index(raw.get("abstract_inverted_index")),
            year=_integer(raw.get("publication_year")),
            publication_date=_text(raw.get("publication_date")),
            language_code=_text(raw.get("language")),
            doi=doi,
            url=_text(primary.get("landing_page_url")) or doi,
            container_title=_text(source.get("display_name")),
            authors=_authors_from_openalex(raw.get("authorships")),
            identifiers={
                key: value for key, value in {"doi": doi, "openalex": external_id}.items() if value
            },
            open_access=open_access,
            metadata={
                "cited_by_count": raw.get("cited_by_count"),
                "type_crossref": raw.get("type_crossref"),
            },
            source_url=external_id,
        )

    @staticmethod
    def _parse_crossref(raw: Mapping[str, Any]) -> NormalizedLiterature | None:
        doi = _normalize_doi(_text(raw.get("DOI")))
        titles = raw.get("title", [])
        title = _first_text(titles)
        external_id = doi or _text(raw.get("URL"))
        if not external_id or not title:
            return None
        date = _crossref_date(raw)
        containers = raw.get("container-title", [])
        return NormalizedLiterature(
            provider=LiteratureProvider.CROSSREF,
            external_id=external_id,
            kind=_kind_from_crossref_type(_text(raw.get("type"))),
            title=title,
            abstract=_text(raw.get("abstract")),
            year=_year_from_text(date),
            publication_date=date,
            language_code=_text(raw.get("language")),
            doi=doi,
            url=_text(raw.get("URL")),
            container_title=_first_text(containers),
            authors=_authors_from_crossref(raw.get("author")),
            identifiers={"doi": doi} if doi else {},
            metadata={"publisher": raw.get("publisher"), "subtype": raw.get("subtype")},
            source_url=_text(raw.get("URL")),
        )

    def _request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        try:
            response = self._client.request(method, url, **kwargs)
            response.raise_for_status()
            return response
        except httpx.HTTPStatusError as error:
            raise ResearchProviderError(
                f"research provider returned HTTP {error.response.status_code}"
            ) from None
        except httpx.TimeoutException:
            raise ResearchProviderError("research provider request timed out") from None
        except httpx.RequestError:
            raise ResearchProviderError("research provider request failed") from None

    @staticmethod
    def _json(response: httpx.Response) -> object:
        try:
            return response.json()
        except ValueError as error:
            raise ResearchProviderError("research provider returned invalid JSON") from error

    def _json_mapping(self, response: httpx.Response, provider: str) -> dict[str, Any]:
        value = self._json(response)
        if not isinstance(value, dict):
            raise ResearchProviderError(f"{provider} returned a non-object response")
        return cast(dict[str, Any], value)

    @staticmethod
    def _integer_header(headers: httpx.Headers, name: str, default: int) -> int:
        try:
            return int(headers.get(name, str(default)))
        except ValueError as error:
            raise ResearchProviderError(f"provider returned an invalid {name} header") from error

    @staticmethod
    def _optional_integer_header(headers: httpx.Headers, name: str) -> int | None:
        value = headers.get(name)
        if value is None:
            return None
        try:
            parsed = int(value)
        except ValueError as error:
            raise ResearchProviderError(f"provider returned an invalid {name} header") from error
        if parsed < 0:
            raise ResearchProviderError(f"provider returned an invalid {name} header")
        return parsed

    def _ensure_zotero_sync_is_complete(
        self,
        *,
        since: int,
        start: int,
        headers: dict[str, str],
    ) -> None:
        response = self._request(
            "GET",
            f"{self._zotero_base}/users/0/items",
            headers=headers,
            params={
                "format": "json",
                "include": "data",
                "since": since,
                "start": start,
                "limit": 1,
            },
        )
        payload = self._json(response)
        if not isinstance(payload, list):
            raise ResearchProviderError("Zotero local API returned a non-list item payload")
        if payload:
            raise InvalidResearchRequestError(
                "Zotero sync contains more changed items than the configured safety limit"
            )

    @staticmethod
    def _validated_zotero_base(value: str) -> str:
        try:
            url = httpx.URL(value)
        except Exception as error:
            raise ValueError("invalid Zotero local API URL") from error
        if (
            url.scheme != "http"
            or url.host not in {"127.0.0.1", "localhost"}
            or url.port != 23119
            or url.path.rstrip("/") != "/api"
            or url.query
            or url.fragment
        ):
            raise ValueError("Zotero local API must be http://127.0.0.1:23119/api")
        return str(url).rstrip("/")


def _text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    return normalized or None


def validate_brave_query(query: str) -> None:
    if len(query) > BRAVE_MAX_QUERY_CHARS or len(query.split()) > BRAVE_MAX_QUERY_WORDS:
        raise InvalidResearchRequestError(
            "Brave Search query exceeds the provider limit of 400 characters or 50 words"
        )


def _first_text(value: object) -> str | None:
    if isinstance(value, list):
        return next((_text(item) for item in value if _text(item)), None)
    return _text(value)


def _integer(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return None


def _normalize_doi(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = DOI_PREFIX_PATTERN.sub("", value.strip()).lower().rstrip(". ,;)")
    return normalized if normalized.startswith("10.") and "/" in normalized else None


def _year_from_text(value: str | None) -> int | None:
    match = YEAR_PATTERN.search(value or "")
    return int(match.group(1)) if match else None


def _authors_from_zotero(value: object) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    result = []
    for item in value:
        if not isinstance(item, dict):
            continue
        literal = _text(item.get("name"))
        given, family = _text(item.get("firstName")), _text(item.get("lastName"))
        display = literal or " ".join(part for part in (given, family) if part)
        if display:
            result.append(
                {
                    "name": display,
                    "given": given,
                    "family": family,
                    "role": item.get("creatorType"),
                }
            )
    return result


def _authors_from_openalex(value: object) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    result = []
    for item in value:
        if not isinstance(item, dict):
            continue
        author = item.get("author", {})
        if not isinstance(author, dict):
            continue
        name = _text(author.get("display_name"))
        if name:
            result.append(
                {"name": name, "openalex": author.get("id"), "orcid": author.get("orcid")}
            )
    return result


def _authors_from_crossref(value: object) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    result = []
    for item in value:
        if not isinstance(item, dict):
            continue
        given, family = _text(item.get("given")), _text(item.get("family"))
        name = " ".join(part for part in (given, family) if part)
        if name:
            result.append(
                {"name": name, "given": given, "family": family, "orcid": item.get("ORCID")}
            )
    return result


def _authors_from_unpaywall(value: object) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    result = []
    for item in value:
        if not isinstance(item, dict):
            continue
        given, family = _text(item.get("given")), _text(item.get("family"))
        name = " ".join(part for part in (given, family) if part)
        if name:
            result.append({"name": name, "given": given, "family": family})
    return result


def _abstract_from_inverted_index(value: object) -> str | None:
    if not isinstance(value, dict):
        return None
    positioned: list[tuple[int, str]] = []
    for word, positions in value.items():
        if not isinstance(word, str) or not isinstance(positions, list):
            continue
        positioned.extend((position, word) for position in positions if isinstance(position, int))
    return " ".join(word for _, word in sorted(positioned)) or None


def _crossref_date(raw: Mapping[str, Any]) -> str | None:
    for key in ("published-print", "published-online", "published", "issued"):
        value = raw.get(key)
        if not isinstance(value, dict):
            continue
        parts = value.get("date-parts")
        if isinstance(parts, list) and parts and isinstance(parts[0], list):
            numbers = [str(item) for item in parts[0][:3] if isinstance(item, int)]
            if numbers:
                return "-".join(numbers)
    return None


def _oa_location(value: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: item
        for key, item in {
            "pdf_url": value.get("pdf_url") or value.get("url_for_pdf"),
            "landing_page_url": value.get("landing_page_url") or value.get("url_for_landing_page"),
            "license": value.get("license"),
            "version": value.get("version"),
            "host_type": value.get("host_type"),
        }.items()
        if item is not None
    }


def _kind_from_zotero_type(value: str | None) -> LiteratureRecordKind:
    return {
        "journalArticle": LiteratureRecordKind.ARTICLE,
        "book": LiteratureRecordKind.BOOK,
        "bookSection": LiteratureRecordKind.BOOK_CHAPTER,
        "thesis": LiteratureRecordKind.THESIS,
        "conferencePaper": LiteratureRecordKind.CONFERENCE,
        "webpage": LiteratureRecordKind.WEBPAGE,
        "attachment": LiteratureRecordKind.ATTACHMENT,
    }.get(value or "", LiteratureRecordKind.OTHER)


def _kind_from_openalex_type(value: str | None) -> LiteratureRecordKind:
    return {
        "article": LiteratureRecordKind.ARTICLE,
        "book": LiteratureRecordKind.BOOK,
        "book-chapter": LiteratureRecordKind.BOOK_CHAPTER,
        "dissertation": LiteratureRecordKind.THESIS,
        "proceedings-article": LiteratureRecordKind.CONFERENCE,
    }.get(value or "", LiteratureRecordKind.OTHER)


def _kind_from_crossref_type(value: str | None) -> LiteratureRecordKind:
    return {
        "journal-article": LiteratureRecordKind.ARTICLE,
        "article": LiteratureRecordKind.ARTICLE,
        "book": LiteratureRecordKind.BOOK,
        "book-chapter": LiteratureRecordKind.BOOK_CHAPTER,
        "dissertation": LiteratureRecordKind.THESIS,
        "proceedings-article": LiteratureRecordKind.CONFERENCE,
    }.get(value or "", LiteratureRecordKind.OTHER)
