from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from kotonoha_api.config import Settings
from kotonoha_api.domain.enums import LiteratureProvider, LiteratureRecordKind
from kotonoha_api.domain.errors import InvalidResearchRequestError, ResearchProviderError
from kotonoha_api.research.clients import ResearchClientRegistry


def _settings(tmp_path: Path, **updates: Any) -> Settings:
    base = Settings(
        environment="test",
        database_url=f"sqlite+pysqlite:///{tmp_path / 'clients.db'}",
        artifact_root=tmp_path / "artifacts",
        job_worker_enabled=False,
    )
    return base.model_copy(update=updates)


def test_zotero_local_client_uses_read_only_loopback_api_and_tracks_versions(
    tmp_path: Path,
) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        headers = {
            "Last-Modified-Version": "12",
            "Total-Results": "1",
            "Zotero-API-Version": "3",
            "Zotero-Schema-Version": "32",
        }
        if request.url.path.endswith("/deleted"):
            return httpx.Response(200, headers=headers, json={"items": ["OLDKEY"]})
        return httpx.Response(
            200,
            headers=headers,
            json=[
                {
                    "key": "ABCD1234",
                    "version": 12,
                    "data": {
                        "key": "ABCD1234",
                        "itemType": "journalArticle",
                        "title": "日本文学における境界",
                        "date": "2025-04",
                        "DOI": "https://doi.org/10.5555/example.1",
                        "publicationTitle": "国文学研究",
                        "language": "ja",
                        "creators": [
                            {
                                "creatorType": "author",
                                "firstName": "花子",
                                "lastName": "山田",
                            }
                        ],
                    },
                }
            ],
        )

    registry = ResearchClientRegistry(_settings(tmp_path), transport=httpx.MockTransport(handler))
    try:
        batch = registry.sync_zotero(since=7, max_items=100)
    finally:
        registry.close()

    assert batch.library_version == 12
    assert batch.deleted_item_keys == ("OLDKEY",)
    assert batch.items[0].kind is LiteratureRecordKind.ARTICLE
    assert batch.items[0].doi == "10.5555/example.1"
    assert batch.items[0].authors[0]["name"] == "花子 山田"
    assert [request.method for request in requests] == ["GET", "GET"]
    assert {request.url.host for request in requests} == {"127.0.0.1"}
    assert {request.url.port for request in requests} == {23119}
    assert requests[0].url.params["since"] == "7"
    assert requests[0].headers["Zotero-API-Version"] == "3"


def test_external_clients_normalize_official_provider_responses_without_exposing_secrets(
    tmp_path: Path,
) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.host == "api.openalex.org":
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "id": "https://openalex.org/W1",
                            "display_name": "OpenAlex 文献",
                            "type": "article",
                            "doi": "https://doi.org/10.1000/openalex",
                            "publication_year": 2025,
                            "publication_date": "2025-01-01",
                            "language": "ja",
                            "authorships": [
                                {
                                    "author": {
                                        "id": "https://openalex.org/A1",
                                        "display_name": "佐藤一郎",
                                    }
                                }
                            ],
                            "primary_location": {
                                "landing_page_url": "https://doi.org/10.1000/openalex",
                                "source": {"display_name": "文学研究"},
                            },
                            "open_access": {"is_oa": True, "oa_status": "gold"},
                            "best_oa_location": {
                                "pdf_url": "https://files.example.org/openalex.pdf",
                                "license": "cc-by",
                            },
                            "abstract_inverted_index": {
                                "研究": [0],
                                "方法": [1],
                            },
                        }
                    ]
                },
            )
        if request.url.host == "api.crossref.org":
            return httpx.Response(
                200,
                json={
                    "message": {
                        "items": [
                            {
                                "DOI": "10.1000/crossref",
                                "title": ["Crossref 文献"],
                                "type": "journal-article",
                                "URL": "https://doi.org/10.1000/crossref",
                                "container-title": ["比較文学"],
                                "published-online": {"date-parts": [[2024, 6, 2]]},
                                "author": [{"given": "李", "family": "明"}],
                            }
                        ]
                    }
                },
            )
        if request.url.host == "api.search.brave.com":
            return httpx.Response(
                200,
                json={
                    "web": {
                        "results": [
                            {
                                "title": "研究机构网页",
                                "url": "https://institute.example.edu/research",
                                "description": "项目介绍",
                                "profile": {"long_name": "Example Institute"},
                            }
                        ]
                    }
                },
            )
        if request.url.host == "api.unpaywall.org":
            return httpx.Response(
                200,
                json={
                    "doi": "10.1000/unpaywall",
                    "doi_url": "https://doi.org/10.1000/unpaywall",
                    "title": "Unpaywall 文献",
                    "genre": "journal-article",
                    "year": 2023,
                    "journal_name": "开放研究",
                    "is_oa": True,
                    "oa_status": "gold",
                    "best_oa_location": {
                        "url_for_pdf": "https://repository.example.edu/paper.pdf",
                        "license": "cc-by-4.0",
                        "version": "publishedVersion",
                    },
                    "z_authors": [{"given": "王", "family": "芳"}],
                },
            )
        raise AssertionError(f"unexpected request: {request.url}")

    registry = ResearchClientRegistry(
        _settings(
            tmp_path,
            openalex_api_key=SecretStr("openalex-secret"),
            crossref_mailto="researcher@example.edu",
            brave_search_api_key=SecretStr("brave-secret"),
            unpaywall_email="researcher@example.edu",
        ),
        transport=httpx.MockTransport(handler),
    )
    try:
        openalex = registry.search(provider=LiteratureProvider.OPENALEX, query="日本文学", limit=5)
        crossref = registry.search(provider=LiteratureProvider.CROSSREF, query="比較文学", limit=5)
        brave = registry.search(provider=LiteratureProvider.BRAVE, query="研究机构", limit=5)
        unpaywall = registry.search(
            provider=LiteratureProvider.UNPAYWALL,
            query="https://doi.org/10.1000/unpaywall",
            limit=1,
        )
        statuses = registry.statuses()
    finally:
        registry.close()

    assert openalex.literature[0].abstract == "研究 方法"
    assert openalex.literature[0].open_access["pdf_url"].endswith("openalex.pdf")
    assert crossref.literature[0].publication_date == "2024-6-2"
    assert brave.web_hits[0].source_name == "Example Institute"
    assert unpaywall.literature[0].open_access["license"] == "cc-by-4.0"
    assert all("secret" not in status.purpose for status in statuses)
    assert all(status.credential != "researcher@example.edu" for status in statuses)
    openalex_request = next(item for item in requests if item.url.host == "api.openalex.org")
    crossref_request = next(item for item in requests if item.url.host == "api.crossref.org")
    brave_request = next(item for item in requests if item.url.host == "api.search.brave.com")
    assert openalex_request.url.params["api_key"] == "openalex-secret"
    assert crossref_request.url.params["mailto"] == "researcher@example.edu"
    assert brave_request.headers["X-Subscription-Token"] == "brave-secret"


def test_zotero_sync_rejects_truncation_before_advancing_library_version(
    tmp_path: Path,
) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            headers={
                "Last-Modified-Version": "99",
                "Total-Results": "2",
                "Zotero-API-Version": "3",
            },
            json=[{"key": "ONE", "data": {"key": "ONE", "title": "第一条"}}],
        )

    registry = ResearchClientRegistry(_settings(tmp_path), transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(InvalidResearchRequestError, match="safety limit"):
            registry.sync_zotero(since=7, max_items=1)
    finally:
        registry.close()

    assert len(requests) == 1
    assert requests[0].url.params["since"] == "7"


def test_brave_search_paginates_within_official_page_limit(tmp_path: Path) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        count = int(request.url.params["count"])
        offset = int(request.url.params["offset"])
        return httpx.Response(
            200,
            json={
                "query": {"more_results_available": offset < 1},
                "web": {
                    "results": [
                        {
                            "title": f"结果 {offset}-{index}",
                            "url": f"https://example.org/{offset}/{index}",
                        }
                        for index in range(count)
                    ]
                },
            },
        )

    registry = ResearchClientRegistry(
        _settings(tmp_path, brave_search_api_key=SecretStr("brave-secret")),
        transport=httpx.MockTransport(handler),
    )
    try:
        result = registry.search(
            provider=LiteratureProvider.BRAVE,
            query="日本文学 受容史",
            limit=35,
        )
    finally:
        registry.close()

    assert len(result.web_hits) == 35
    assert [request.url.params["count"] for request in requests] == ["20", "15"]
    assert [request.url.params["offset"] for request in requests] == ["0", "1"]


def test_provider_http_errors_do_not_expose_query_credentials(tmp_path: Path) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "unauthorized"})

    registry = ResearchClientRegistry(
        _settings(tmp_path, openalex_api_key=SecretStr("top-secret-openalex-key")),
        transport=httpx.MockTransport(handler),
    )
    try:
        with pytest.raises(ResearchProviderError) as captured:
            registry.search(
                provider=LiteratureProvider.OPENALEX,
                query="private research question",
                limit=5,
            )
    finally:
        registry.close()

    message = str(captured.value)
    assert message == "research provider returned HTTP 401"
    assert "top-secret" not in message
    assert "private research question" not in message


@pytest.mark.parametrize(
    "value",
    [
        "http://example.com/api",
        "http://127.0.0.1:8000/api",
        "https://127.0.0.1:23119/api",
        "http://127.0.0.1:23119/other",
    ],
)
def test_zotero_base_url_cannot_escape_the_local_api(tmp_path: Path, value: str) -> None:
    with pytest.raises(ValueError, match="Zotero local API"):
        ResearchClientRegistry(_settings(tmp_path, zotero_local_base_url=value))
