import hashlib
import re
import unicodedata
from dataclasses import asdict, dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from kotonoha_api.db.models import (
    ExternalSearchHit,
    ExternalSearchRun,
    LiteratureRecord,
    LiteratureSource,
    ResearchProject,
    ZoteroSyncState,
)
from kotonoha_api.db.types import utc_now
from kotonoha_api.domain.enums import (
    ExternalRunStatus,
    ExternalSearchKind,
    LiteratureProvider,
    LiteratureRecordKind,
)
from kotonoha_api.domain.errors import (
    ExternalActionConflictError,
    InvalidResearchRequestError,
    ResearchProviderError,
    ResourceNotFoundError,
)
from kotonoha_api.research.clients import ResearchRegistry, validate_brave_query
from kotonoha_api.research.contracts import NormalizedLiterature
from kotonoha_api.workflows.integrity import IntegritySigner, sha256_json

WHITESPACE = re.compile(r"\s+")
SEARCH_PROVIDERS = {
    LiteratureProvider.OPENALEX: ExternalSearchKind.ACADEMIC,
    LiteratureProvider.CROSSREF: ExternalSearchKind.ACADEMIC,
    LiteratureProvider.BRAVE: ExternalSearchKind.WEB,
    LiteratureProvider.UNPAYWALL: ExternalSearchKind.OPEN_ACCESS,
}


@dataclass(frozen=True, slots=True)
class ZoteroSyncResult:
    state: ZoteroSyncState
    imported: int
    updated: int
    deleted: int


@dataclass(frozen=True, slots=True)
class SearchExecutionResult:
    run: ExternalSearchRun
    hits: tuple[ExternalSearchHit, ...]


class LiteratureService:
    def __init__(
        self,
        session: Session,
        *,
        registry: ResearchRegistry,
        signer: IntegritySigner,
        search_max_results: int,
    ) -> None:
        self.session = session
        self.registry = registry
        self.signer = signer
        self.search_max_results = search_max_results

    def sync_zotero(
        self,
        *,
        owner_id: UUID,
        project_id: UUID,
        max_items: int,
        full: bool = False,
    ) -> ZoteroSyncResult:
        self._require_project(owner_id, project_id)
        state = self.session.scalar(
            select(ZoteroSyncState).where(ZoteroSyncState.project_id == project_id)
        )
        if state is None:
            state = ZoteroSyncState(project_id=project_id)
            self.session.add(state)
            self.session.flush()
        since = 0 if full else state.last_library_version
        batch = self.registry.sync_zotero(since=since, max_items=max_items)
        imported = 0
        updated = 0
        for item in batch.items:
            _record, created = self._upsert(project_id, item)
            imported += int(created)
            updated += int(not created)

        deleted = 0
        if batch.deleted_item_keys:
            sources = list(
                self.session.scalars(
                    select(LiteratureSource).where(
                        LiteratureSource.project_id == project_id,
                        LiteratureSource.provider == LiteratureProvider.ZOTERO_LOCAL,
                        LiteratureSource.external_id.in_(batch.deleted_item_keys),
                    )
                )
            )
            for source in sources:
                if not source.is_deleted:
                    source.is_deleted = True
                    deleted += 1

        state.last_library_version = batch.library_version
        state.api_version = batch.api_version
        state.schema_version = batch.schema_version
        state.last_item_count = len(batch.items)
        state.last_synced_at = utc_now()
        state.last_error_code = None
        self.session.flush()
        return ZoteroSyncResult(state, imported, updated, deleted)

    def list_records(
        self, *, owner_id: UUID, project_id: UUID, include_deleted: bool = False
    ) -> list[LiteratureRecord]:
        self._require_project(owner_id, project_id)
        query = select(LiteratureRecord).where(LiteratureRecord.project_id == project_id)
        if not include_deleted:
            query = query.where(
                exists().where(
                    LiteratureSource.project_id == LiteratureRecord.project_id,
                    LiteratureSource.literature_record_id == LiteratureRecord.id,
                    LiteratureSource.is_deleted.is_(False),
                )
            )
        query = query.order_by(
            LiteratureRecord.year.desc().nullslast(), LiteratureRecord.title, LiteratureRecord.id
        )
        return list(self.session.scalars(query))

    def preview_search(
        self,
        *,
        owner_id: UUID,
        project_id: UUID,
        provider: LiteratureProvider,
        query: str,
        limit: int,
    ) -> ExternalSearchRun:
        self._require_project(owner_id, project_id)
        kind = SEARCH_PROVIDERS.get(provider)
        if kind is None:
            raise InvalidResearchRequestError(f"{provider.value} cannot execute external searches")
        normalized_query = WHITESPACE.sub(" ", query.strip())
        if not normalized_query:
            raise InvalidResearchRequestError("search query cannot be blank")
        if provider is LiteratureProvider.BRAVE:
            validate_brave_query(normalized_query)
        if limit < 1 or limit > self.search_max_results:
            raise InvalidResearchRequestError(
                f"search result limit must be between 1 and {self.search_max_results}"
            )
        manifest = {
            "provider": provider.value,
            "kind": kind.value,
            "query": normalized_query,
            "limit": limit,
        }
        run = ExternalSearchRun(
            project_id=project_id,
            provider=provider,
            kind=kind,
            query=normalized_query,
            limit_count=limit,
            request_manifest=manifest,
            request_sha256=sha256_json(manifest),
            request_hmac=self.signer.sign(manifest),
            status=ExternalRunStatus.PREVIEWED,
        )
        self.session.add(run)
        self.session.flush()
        return run

    def execute_search(
        self,
        *,
        owner_id: UUID,
        project_id: UUID,
        run_id: UUID,
        request_sha256: str,
    ) -> SearchExecutionResult:
        run = self._get_run(owner_id=owner_id, project_id=project_id, run_id=run_id)
        if request_sha256 != run.request_sha256:
            raise ExternalActionConflictError("search confirmation payload hash does not match")
        if not self.signer.verify(run.request_manifest, run.request_hmac):
            raise ExternalActionConflictError("stored search preview failed its integrity check")
        if sha256_json(run.request_manifest) != run.request_sha256:
            raise ExternalActionConflictError("stored search preview hash does not match")
        if run.status is ExternalRunStatus.SUCCEEDED:
            return SearchExecutionResult(run, tuple(self._list_hits(run)))
        if run.status is not ExternalRunStatus.PREVIEWED:
            raise ExternalActionConflictError(f"search cannot run from {run.status.value}")

        run.status = ExternalRunStatus.RUNNING
        self.session.flush()
        try:
            result = self.registry.search(
                provider=run.provider,
                query=run.query,
                limit=run.limit_count,
            )
            ordinal = 0
            for item in result.literature[: run.limit_count]:
                record, _created = self._upsert(project_id, item)
                self.session.add(
                    ExternalSearchHit(
                        project_id=project_id,
                        search_run_id=run.id,
                        literature_record_id=record.id,
                        ordinal=ordinal,
                        title=record.title,
                        url=record.url,
                        snippet=record.abstract,
                        source_name=record.container_title,
                        published_date=record.publication_date,
                        hit_metadata={
                            "provider": item.provider.value,
                            "kind": item.kind.value,
                            "canonical_key": record.canonical_key,
                        },
                    )
                )
                ordinal += 1
            for web_hit in result.web_hits[: max(0, run.limit_count - ordinal)]:
                self.session.add(
                    ExternalSearchHit(
                        project_id=project_id,
                        search_run_id=run.id,
                        ordinal=ordinal,
                        title=web_hit.title,
                        url=web_hit.url,
                        snippet=web_hit.snippet,
                        source_name=web_hit.source_name,
                        published_date=web_hit.published_date,
                        hit_metadata=web_hit.metadata,
                    )
                )
                ordinal += 1
            run.result_count = ordinal
            run.status = ExternalRunStatus.SUCCEEDED
            run.finished_at = utc_now()
            self.session.flush()
        except Exception as error:
            run.status = ExternalRunStatus.FAILED
            run.error_code = type(error).__name__
            run.error_message = str(error)[:300]
            run.finished_at = utc_now()
            self.session.flush()
        return SearchExecutionResult(run, tuple(self._list_hits(run)))

    def get_search(
        self, *, owner_id: UUID, project_id: UUID, run_id: UUID
    ) -> SearchExecutionResult:
        run = self._get_run(owner_id=owner_id, project_id=project_id, run_id=run_id)
        return SearchExecutionResult(run, tuple(self._list_hits(run)))

    def get_record(self, *, owner_id: UUID, project_id: UUID, record_id: UUID) -> LiteratureRecord:
        self._require_project(owner_id, project_id)
        record = self.session.scalar(
            select(LiteratureRecord).where(
                LiteratureRecord.project_id == project_id,
                LiteratureRecord.id == record_id,
            )
        )
        if record is None:
            raise ResourceNotFoundError("literature record not found")
        return record

    def _upsert(
        self, project_id: UUID, item: NormalizedLiterature
    ) -> tuple[LiteratureRecord, bool]:
        if not item.external_id or len(item.external_id) > 500 or not item.title.strip():
            raise ResearchProviderError("provider returned an invalid literature identity")
        canonical_key = _canonical_key(item)
        source = self.session.scalar(
            select(LiteratureSource).where(
                LiteratureSource.project_id == project_id,
                LiteratureSource.provider == item.provider,
                LiteratureSource.external_id == item.external_id,
            )
        )
        target = self.session.scalar(
            select(LiteratureRecord).where(
                LiteratureRecord.project_id == project_id,
                LiteratureRecord.canonical_key == canonical_key,
            )
        )
        created = False
        if target is None and source is not None:
            target = self.session.get(LiteratureRecord, source.literature_record_id)
            if target is None or target.project_id != project_id:
                raise ResourceNotFoundError("literature source record not found")
            target.canonical_key = canonical_key
        elif target is None:
            target = LiteratureRecord(
                project_id=project_id,
                kind=item.kind,
                canonical_key=canonical_key,
                title=item.title.strip(),
                content_sha256="0" * 64,
            )
            self.session.add(target)
            self.session.flush()
            created = True
        if source is not None and source.literature_record_id != target.id:
            source.literature_record_id = target.id

        _apply_record(target, item)
        target.content_sha256 = sha256_json(_record_manifest(target))
        source_manifest = asdict(item)
        source_hash = sha256_json(source_manifest)
        if source is None:
            source = LiteratureSource(
                project_id=project_id,
                literature_record_id=target.id,
                provider=item.provider,
                external_id=item.external_id,
                source_url=item.source_url,
                source_version=item.source_version,
                is_deleted=False,
                payload_sha256=source_hash,
                source_metadata=item.metadata,
            )
            self.session.add(source)
        else:
            source.source_url = item.source_url
            source.source_version = item.source_version
            source.is_deleted = False
            source.payload_sha256 = source_hash
            source.source_metadata = item.metadata
            source.retrieved_at = utc_now()
        self.session.flush()
        return target, created

    def _get_run(self, *, owner_id: UUID, project_id: UUID, run_id: UUID) -> ExternalSearchRun:
        self._require_project(owner_id, project_id)
        run = self.session.scalar(
            select(ExternalSearchRun).where(
                ExternalSearchRun.project_id == project_id,
                ExternalSearchRun.id == run_id,
            )
        )
        if run is None:
            raise ResourceNotFoundError("external search run not found")
        return run

    def _list_hits(self, run: ExternalSearchRun) -> list[ExternalSearchHit]:
        return list(
            self.session.scalars(
                select(ExternalSearchHit)
                .where(
                    ExternalSearchHit.project_id == run.project_id,
                    ExternalSearchHit.search_run_id == run.id,
                )
                .order_by(ExternalSearchHit.ordinal)
            )
        )

    def _require_project(self, owner_id: UUID, project_id: UUID) -> None:
        project = self.session.scalar(
            select(ResearchProject).where(
                ResearchProject.id == project_id,
                ResearchProject.owner_id == owner_id,
            )
        )
        if project is None:
            raise ResourceNotFoundError("project not found")


def _normalize_identity(value: str) -> str:
    return WHITESPACE.sub(" ", unicodedata.normalize("NFKC", value).casefold()).strip()


def _canonical_key(item: NormalizedLiterature) -> str:
    if item.doi:
        identity = f"doi:{item.doi.casefold()}"
    elif item.kind is LiteratureRecordKind.ATTACHMENT:
        identity = f"attachment:{item.provider.value}:{item.external_id}"
    else:
        first_author = ""
        if item.authors:
            first_author = str(item.authors[0].get("name") or item.authors[0].get("family") or "")
        identity = "|".join(
            (
                "metadata",
                _normalize_identity(item.title),
                str(item.year or ""),
                _normalize_identity(first_author),
            )
        )
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def _apply_record(record: LiteratureRecord, item: NormalizedLiterature) -> None:
    record.kind = item.kind
    record.title = item.title.strip()
    record.abstract = item.abstract or record.abstract
    record.year = item.year or record.year
    record.publication_date = item.publication_date or record.publication_date
    record.language_code = item.language_code or record.language_code
    record.doi = item.doi or record.doi
    record.url = item.url or record.url
    record.container_title = item.container_title or record.container_title
    record.authors = item.authors or record.authors
    record.identifiers = {**record.identifiers, **item.identifiers}
    record.open_access = {**record.open_access, **item.open_access}
    record.record_metadata = {**record.record_metadata, item.provider.value: item.metadata}


def _record_manifest(record: LiteratureRecord) -> dict[str, Any]:
    return {
        "kind": record.kind.value,
        "title": record.title,
        "abstract": record.abstract,
        "year": record.year,
        "publication_date": record.publication_date,
        "language_code": record.language_code,
        "doi": record.doi,
        "url": record.url,
        "container_title": record.container_title,
        "authors": record.authors,
        "identifiers": record.identifiers,
        "open_access": record.open_access,
        "metadata": record.record_metadata,
    }
