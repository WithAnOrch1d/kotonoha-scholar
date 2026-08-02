from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import httpcore
import httpx
import pytest
from conftest import alembic_config
from fastapi.testclient import TestClient

from alembic import command
from kotonoha_api.config import Settings
from kotonoha_api.domain.enums import LiteratureProvider, LiteratureRecordKind
from kotonoha_api.domain.errors import UnsafeExternalResourceError
from kotonoha_api.main import create_app
from kotonoha_api.research.clients import ResearchRegistry
from kotonoha_api.research.contracts import (
    NormalizedLiterature,
    ProviderSearchResult,
    ResearchProviderStatus,
    WebSearchHit,
    ZoteroSyncBatch,
)
from kotonoha_api.research.downloads import PublicAddressNetworkBackend, SafePdfDownloader


class FakeResearchRegistry(ResearchRegistry):
    def __init__(self) -> None:
        self.search_calls: list[tuple[LiteratureProvider, str, int]] = []
        self.sync_calls: list[tuple[int, int]] = []
        self.closed = False

    def statuses(self) -> tuple[ResearchProviderStatus, ...]:
        return (
            ResearchProviderStatus(
                LiteratureProvider.ZOTERO_LOCAL,
                True,
                "local test library",
                "Enable Zotero local API",
                local_only=True,
            ),
            ResearchProviderStatus(
                LiteratureProvider.OPENALEX,
                True,
                "academic test search",
                "KOTONOHA_OPENALEX_API_KEY",
            ),
        )

    def sync_zotero(self, *, since: int, max_items: int) -> ZoteroSyncBatch:
        self.sync_calls.append((since, max_items))
        return ZoteroSyncBatch(
            items=(
                _literature(
                    LiteratureProvider.ZOTERO_LOCAL,
                    "ZOTERO1",
                    source_version=4,
                ),
                _literature(
                    LiteratureProvider.ZOTERO_LOCAL,
                    "ZOTERO2",
                    source_version=5,
                ),
            ),
            deleted_item_keys=(),
            library_version=5,
            api_version="3",
            schema_version="32",
        )

    def search(
        self, *, provider: LiteratureProvider, query: str, limit: int
    ) -> ProviderSearchResult:
        self.search_calls.append((provider, query, limit))
        if provider is LiteratureProvider.BRAVE:
            return ProviderSearchResult(
                web_hits=(
                    WebSearchHit(
                        title="研究资料页面",
                        url="https://research.example.org/source",
                        snippet="公开资料摘要",
                        source_name="Example Research",
                    ),
                )
            )
        return ProviderSearchResult(literature=(_literature(provider, "W123"),))

    def close(self) -> None:
        self.closed = True


def _literature(
    provider: LiteratureProvider,
    external_id: str,
    *,
    source_version: int | None = None,
) -> NormalizedLiterature:
    return NormalizedLiterature(
        provider=provider,
        external_id=external_id,
        kind=LiteratureRecordKind.ARTICLE,
        title="『源氏物語』研究の方法",
        abstract="テクストと受容史を比較する。",
        year=2024,
        publication_date="2024-03-01",
        language_code="ja",
        doi="10.1234/kotonoha.2024.1",
        url="https://doi.org/10.1234/kotonoha.2024.1",
        container_title="日本文学研究",
        authors=[{"name": "山田花子", "family": "山田"}],
        identifiers={"doi": "10.1234/kotonoha.2024.1"},
        open_access={
            "is_oa": True,
            "pdf_url": "https://files.example.org/article.pdf",
            "license": "cc-by-4.0",
        },
        metadata={"fixture": True},
        source_url=f"https://api.example.org/works/{external_id}",
        source_version=source_version,
    )


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        environment="test",
        database_url=f"sqlite+pysqlite:///{tmp_path / 'research.db'}",
        artifact_root=tmp_path / "artifacts",
        workflow_checkpoint_path=tmp_path / "workflow-checkpoints.db",
        assistant_checkpoint_path=tmp_path / "assistant-checkpoints.db",
        workflow_signing_key_path=tmp_path / "workflow.key",
        job_worker_enabled=False,
        research_download_max_bytes=1024 * 1024,
    )


@pytest.fixture
def research_client(
    tmp_path: Path,
) -> Iterator[tuple[TestClient, FakeResearchRegistry, list[str]]]:
    settings = _settings(tmp_path)
    command.upgrade(alembic_config(settings.database_url), "head")
    registry = FakeResearchRegistry()
    requested_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_urls.append(str(request.url))
        if request.url.host == "files.example.org":
            return httpx.Response(
                302,
                headers={"Location": "https://cdn.example.org/final.pdf"},
                request=request,
            )
        return httpx.Response(
            200,
            headers={"Content-Type": "application/pdf"},
            content=b"%PDF-1.7\nsynthetic open access fixture\n%%EOF",
            request=request,
        )

    downloader = SafePdfDownloader(
        timeout_seconds=5,
        connect_timeout_seconds=1,
        max_bytes=settings.research_download_max_bytes,
        max_redirects=2,
        transport=httpx.MockTransport(handler),
        resolver=lambda host, _port: (
            "93.184.216.34" if host == "files.example.org" else "93.184.216.35",
        ),
    )
    app = create_app(
        settings,
        research_registry=registry,
        pdf_downloader=downloader,
    )
    with TestClient(app) as client:
        yield client, registry, requested_urls


def _create_project(client: TestClient, name: str = "阶段8测试") -> str:
    response = client.post(
        "/api/v1/projects",
        json={"name": name, "kind": "journal_article"},
    )
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


def _preview_and_execute_search(
    client: TestClient,
    project_id: str,
    *,
    provider: str = "openalex",
) -> dict[str, Any]:
    preview = client.post(
        f"/api/v1/projects/{project_id}/research/search/preview",
        json={"provider": provider, "query": "源氏物語 受容史", "limit": 10},
    )
    assert preview.status_code == 201, preview.text
    preview_payload: dict[str, Any] = preview.json()
    executed = client.post(
        f"/api/v1/projects/{project_id}/research/searches/{preview_payload['run']['id']}/execute",
        json={
            "confirmed": True,
            "request_sha256": preview_payload["run"]["request_sha256"],
        },
    )
    assert executed.status_code == 200, executed.text
    result: dict[str, Any] = executed.json()
    return result


def test_zotero_sync_is_incremental_and_deduplicates_by_doi(
    research_client: tuple[TestClient, FakeResearchRegistry, list[str]],
) -> None:
    client, registry, _requested_urls = research_client
    project_id = _create_project(client)

    response = client.post(
        f"/api/v1/projects/{project_id}/literature/zotero/sync",
        json={"full": False},
    )

    assert response.status_code == 200, response.text
    assert response.json()["state"]["last_library_version"] == 5
    assert response.json()["imported"] == 1
    assert response.json()["updated"] == 1
    records = client.get(f"/api/v1/projects/{project_id}/literature")
    assert records.status_code == 200
    assert len(records.json()) == 1
    assert records.json()[0]["doi"] == "10.1234/kotonoha.2024.1"

    second = client.post(
        f"/api/v1/projects/{project_id}/literature/zotero/sync",
        json={"full": False},
    )
    assert second.status_code == 200
    assert registry.sync_calls[0][0] == 0
    assert registry.sync_calls[1][0] == 5


def test_external_search_requires_exact_hash_is_idempotent_and_is_project_scoped(
    research_client: tuple[TestClient, FakeResearchRegistry, list[str]],
) -> None:
    client, registry, _requested_urls = research_client
    project_id = _create_project(client)
    other_project_id = _create_project(client, "另一个项目")
    preview = client.post(
        f"/api/v1/projects/{project_id}/research/search/preview",
        json={"provider": "openalex", "query": "源氏物語", "limit": 10},
    )
    assert preview.status_code == 201
    run = preview.json()["run"]
    assert run["status"] == "previewed"
    assert registry.search_calls == []

    wrong = client.post(
        f"/api/v1/projects/{project_id}/research/searches/{run['id']}/execute",
        json={"confirmed": True, "request_sha256": "0" * 64},
    )
    assert wrong.status_code == 409
    assert registry.search_calls == []

    cross_project = client.get(f"/api/v1/projects/{other_project_id}/research/searches/{run['id']}")
    assert cross_project.status_code == 404

    correct_body = {"confirmed": True, "request_sha256": run["request_sha256"]}
    first = client.post(
        f"/api/v1/projects/{project_id}/research/searches/{run['id']}/execute",
        json=correct_body,
    )
    duplicate = client.post(
        f"/api/v1/projects/{project_id}/research/searches/{run['id']}/execute",
        json=correct_body,
    )
    assert first.status_code == duplicate.status_code == 200
    assert first.json()["run"]["status"] == "succeeded"
    assert first.json()["hits"] == duplicate.json()["hits"]
    assert len(registry.search_calls) == 1
    assert len(client.get(f"/api/v1/projects/{project_id}/literature").json()) == 1


def test_brave_preview_rejects_provider_oversized_query_without_network(
    research_client: tuple[TestClient, FakeResearchRegistry, list[str]],
) -> None:
    client, registry, _requested_urls = research_client
    project_id = _create_project(client)

    response = client.post(
        f"/api/v1/projects/{project_id}/research/search/preview",
        json={"provider": "brave", "query": "x" * 401, "limit": 20},
    )

    assert response.status_code == 422
    assert registry.search_calls == []


def test_assistant_literature_plan_calls_external_provider_only_after_plan_approval(
    research_client: tuple[TestClient, FakeResearchRegistry, list[str]],
) -> None:
    client, registry, _requested_urls = research_client
    project_id = _create_project(client)
    thread = client.post(
        f"/api/v1/projects/{project_id}/assistant/threads",
        json={"title": "文献调查"},
    )
    assert thread.status_code == 201
    thread_id = thread.json()["id"]
    started = client.post(
        f"/api/v1/projects/{project_id}/assistant/threads/{thread_id}/turns",
        json={"content": "调查源氏物语受容史的相关文献"},
    )
    assert started.status_code == 201, started.text
    snapshot = started.json()
    assert snapshot["run"]["status"] == "waiting_for_approval"
    assert [item["capability"] for item in snapshot["tasks"]] == [
        "context.inspect",
        "literature.preview_search",
        "literature.execute_search",
    ]
    assert registry.search_calls == []

    approval = snapshot["current_approval"]
    resumed = client.post(
        f"/api/v1/projects/{project_id}/assistant/runs/{snapshot['run']['id']}/resume",
        json={
            "approval_request_id": approval["id"],
            "payload_sha256": approval["payload_sha256"],
            "decision": "approve",
            "comment": "允许本次文献查询",
        },
    )
    assert resumed.status_code == 200, resumed.text
    completed = resumed.json()
    assert completed["run"]["status"] == "succeeded"
    assert len(registry.search_calls) == 1
    assert completed["results"][-1]["output_manifest"]["hits"][0]["title"]
    messages = client.get(f"/api/v1/projects/{project_id}/assistant/threads/{thread_id}").json()[
        "messages"
    ]
    assert "找到并保存 1 条结果" in messages[-1]["content"]


def test_open_access_download_requires_preview_and_ingests_pdf_once(
    research_client: tuple[TestClient, FakeResearchRegistry, list[str]],
) -> None:
    client, _registry, requested_urls = research_client
    project_id = _create_project(client)
    search = _preview_and_execute_search(client, project_id)
    record_id = search["hits"][0]["literature_record_id"]

    preview = client.post(
        f"/api/v1/projects/{project_id}/downloads/preview",
        json={
            "literature_record_id": record_id,
            "source_url": "https://files.example.org/article.pdf",
        },
    )
    assert preview.status_code == 201, preview.text
    candidate = preview.json()
    assert candidate["license"] == "cc-by-4.0"
    assert requested_urls == []

    wrong = client.post(
        f"/api/v1/projects/{project_id}/downloads/{candidate['id']}/execute",
        json={"confirmed": True, "payload_sha256": "f" * 64},
    )
    assert wrong.status_code == 409
    assert requested_urls == []

    body = {"confirmed": True, "payload_sha256": candidate["payload_sha256"]}
    first = client.post(
        f"/api/v1/projects/{project_id}/downloads/{candidate['id']}/execute",
        json=body,
    )
    duplicate = client.post(
        f"/api/v1/projects/{project_id}/downloads/{candidate['id']}/execute",
        json=body,
    )
    assert first.status_code == duplicate.status_code == 200
    assert first.json()["candidate"]["status"] == "succeeded"
    assert first.json()["document_id"] is not None
    assert first.json()["parse_job_id"] is not None
    assert duplicate.json()["candidate"]["artifact_id"] == first.json()["candidate"]["artifact_id"]
    assert len(requested_urls) == 2
    assert len(client.get(f"/api/v1/projects/{project_id}/documents").json()) == 1
    assert len(client.get(f"/api/v1/projects/{project_id}/jobs").json()) == 1


def test_download_rejects_unlisted_or_private_locations_without_request(
    research_client: tuple[TestClient, FakeResearchRegistry, list[str]],
) -> None:
    client, _registry, requested_urls = research_client
    project_id = _create_project(client)
    search = _preview_and_execute_search(client, project_id)
    record_id = search["hits"][0]["literature_record_id"]

    unlisted = client.post(
        f"/api/v1/projects/{project_id}/downloads/preview",
        json={
            "literature_record_id": record_id,
            "source_url": "https://unlisted.example.org/article.pdf",
        },
    )
    private = client.post(
        f"/api/v1/projects/{project_id}/downloads/preview",
        json={
            "literature_record_id": record_id,
            "source_url": "https://127.0.0.1/article.pdf",
        },
    )
    assert unlisted.status_code == 422
    assert private.status_code == 422
    assert requested_urls == []


def test_safe_downloader_blocks_private_dns_before_http() -> None:
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        return httpx.Response(200, content=b"%PDF-1.7", request=request)

    def private_resolver(_host: str, _port: int) -> tuple[str, ...]:
        raise UnsafeExternalResourceError("private test address")

    downloader = SafePdfDownloader(
        timeout_seconds=5,
        connect_timeout_seconds=1,
        max_bytes=1024,
        max_redirects=1,
        transport=httpx.MockTransport(handler),
        resolver=private_resolver,
    )
    try:
        with pytest.raises(UnsafeExternalResourceError, match="private test address"):
            downloader.download("https://files.example.org/article.pdf")
        assert requests == []
    finally:
        downloader.close()


def test_network_backend_connects_to_vetted_ip_instead_of_resolving_hostname_again() -> None:
    class RecordingBackend(httpcore.SyncBackend):
        def __init__(self) -> None:
            self.hosts: list[str] = []

        def connect_tcp(
            self,
            host: str,
            port: int,
            timeout: float | None = None,
            local_address: str | None = None,
            socket_options: Any = None,
        ) -> httpcore.NetworkStream:
            self.hosts.append(host)
            return cast(httpcore.NetworkStream, object())

    delegate = RecordingBackend()
    resolver_calls: list[tuple[str, int]] = []

    def resolver(host: str, port: int) -> tuple[str, ...]:
        resolver_calls.append((host, port))
        return ("93.184.216.34",)

    backend = PublicAddressNetworkBackend(resolver, delegate=delegate)
    backend.connect_tcp("rebind.example.org", 443)

    assert resolver_calls == [("rebind.example.org", 443)]
    assert delegate.hosts == ["93.184.216.34"]


def test_network_backend_rejects_private_address_from_resolver_before_connect() -> None:
    class RecordingBackend(httpcore.SyncBackend):
        def __init__(self) -> None:
            self.calls = 0

        def connect_tcp(
            self,
            host: str,
            port: int,
            timeout: float | None = None,
            local_address: str | None = None,
            socket_options: Any = None,
        ) -> httpcore.NetworkStream:
            self.calls += 1
            return cast(httpcore.NetworkStream, object())

    delegate = RecordingBackend()
    backend = PublicAddressNetworkBackend(
        lambda _host, _port: ("127.0.0.1",),
        delegate=delegate,
    )

    with pytest.raises(UnsafeExternalResourceError, match="non-public"):
        backend.connect_tcp("rebind.example.org", 443)
    assert delegate.calls == 0
