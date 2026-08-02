from __future__ import annotations

import hashlib
import re
import time
import unicodedata
from dataclasses import dataclass
from uuid import UUID

import numpy as np
from sqlalchemy import bindparam, func, select, text
from sqlalchemy.orm import Session

from kotonoha_api.db.models import (
    Artifact,
    ChunkEmbedding,
    ContentBlock,
    Document,
    DocumentParse,
    DocumentVersion,
    EvidenceChunk,
    EvidenceChunkBlock,
    RetrievalHit,
    RetrievalRun,
)
from kotonoha_api.db.repositories import DocumentRepository, ProjectRepository
from kotonoha_api.domain.enums import RetrievalMode
from kotonoha_api.domain.errors import JobStateConflictError, ResourceNotFoundError
from kotonoha_api.retrieval.chunking import SourceBlock, chunk_blocks
from kotonoha_api.retrieval.embeddings import (
    TextEmbedder,
    pack_vector,
    unpack_vector,
)

SEARCH_SEGMENT = re.compile(r"[0-9A-Za-z_\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff]+")
RRF_K = 60


@dataclass(frozen=True, slots=True)
class IndexResult:
    project_id: UUID
    document_id: UUID
    document_version_id: UUID
    index_version: str
    model_id: str
    chunk_count: int
    embedding_count: int
    created: bool


@dataclass(frozen=True, slots=True)
class EvidenceHit:
    chunk_id: UUID
    document_id: UUID
    document_version_id: UUID
    version_number: int
    artifact_id: UUID | None
    source_name: str
    document_title: str
    rank: int
    keyword_rank: int | None
    keyword_score: float | None
    vector_rank: int | None
    vector_score: float | None
    fusion_score: float
    section_path: list[str]
    page_start: int | None
    page_end: int | None
    text: str
    content_sha256: str
    source_block_ids: list[UUID]
    locator: dict[str, object]


@dataclass(frozen=True, slots=True)
class SearchResult:
    run_id: UUID
    project_id: UUID
    query: str
    mode: RetrievalMode
    model_id: str | None
    index_version: str
    version_ids: list[UUID]
    latency_ms: float
    hits: list[EvidenceHit]


@dataclass(frozen=True, slots=True)
class _RankedCandidate:
    chunk_id: UUID
    keyword_rank: int | None
    keyword_score: float | None
    vector_rank: int | None
    vector_score: float | None
    fusion_score: float


def _require_project(session: Session, owner_id: UUID, project_id: UUID) -> None:
    if ProjectRepository(session).get_owned(owner_id=owner_id, project_id=project_id) is None:
        raise ResourceNotFoundError("project not found")


def build_safe_fts_query(query: str, *, max_terms: int = 64) -> str | None:
    normalized = unicodedata.normalize("NFKC", query).lower()
    terms: list[str] = []
    seen: set[str] = set()
    for match in SEARCH_SEGMENT.finditer(normalized):
        segment = match.group()
        if len(segment) < 3:
            continue
        widths = (min(6, len(segment)), 3)
        for width in widths:
            for start in range(len(segment) - width + 1):
                term = segment[start : start + width]
                if term in seen:
                    continue
                seen.add(term)
                terms.append(term)
                if len(terms) >= max_terms:
                    return " OR ".join(f'"{item}"' for item in terms)
    if not terms:
        return None
    return " OR ".join(f'"{item}"' for item in terms)


class EvidenceIndexService:
    def __init__(
        self,
        session: Session,
        *,
        embedder: TextEmbedder,
        index_version: str,
        max_chars: int,
        overlap_chars: int,
    ) -> None:
        self.session = session
        self.embedder = embedder
        self.indexer_version = index_version
        self.max_chars = max_chars
        self.overlap_chars = overlap_chars

    def index_version(
        self,
        *,
        owner_id: UUID,
        project_id: UUID,
        document_id: UUID,
        version_id: UUID,
    ) -> IndexResult:
        documents = DocumentRepository(self.session)
        version = documents.get_version(
            owner_id=owner_id,
            project_id=project_id,
            document_id=document_id,
            version_id=version_id,
        )
        if version is None:
            raise ResourceNotFoundError("document version not found")
        parse = self.session.scalar(
            select(DocumentParse).where(
                DocumentParse.project_id == project_id,
                DocumentParse.document_version_id == version_id,
            )
        )
        if parse is None:
            raise JobStateConflictError("document version must be parsed before indexing")

        existing = list(
            self.session.scalars(
                select(EvidenceChunk)
                .where(
                    EvidenceChunk.project_id == project_id,
                    EvidenceChunk.document_version_id == version_id,
                    EvidenceChunk.index_version == self.indexer_version,
                )
                .order_by(EvidenceChunk.ordinal)
            )
        )
        created = not existing
        if not existing:
            blocks = documents.list_blocks(
                owner_id=owner_id,
                project_id=project_id,
                document_id=document_id,
                version_id=version_id,
            )
            source_blocks = [
                SourceBlock(
                    id=block.id,
                    ordinal=block.ordinal,
                    kind=block.kind,
                    text=block.text or "",
                    page_number=block.page_number,
                    locator=block.locator,
                )
                for block in blocks
                if block.text and block.text.strip()
            ]
            drafts = chunk_blocks(
                source_blocks,
                max_chars=self.max_chars,
                overlap_chars=self.overlap_chars,
            )
            if not drafts:
                raise JobStateConflictError("parsed document contains no indexable text")
            for draft in drafts:
                chunk = EvidenceChunk(
                    project_id=project_id,
                    document_id=document_id,
                    document_version_id=version_id,
                    ordinal=draft.ordinal,
                    index_version=self.indexer_version,
                    section_path=list(draft.section_path),
                    section_text=" > ".join(draft.section_path),
                    text=draft.text,
                    page_start=draft.page_start,
                    page_end=draft.page_end,
                    locator=draft.locator,
                    content_sha256=draft.content_sha256,
                )
                self.session.add(chunk)
                self.session.flush()
                self.session.add_all(
                    [
                        EvidenceChunkBlock(
                            evidence_chunk_id=chunk.id,
                            content_block_id=block_id,
                            project_id=project_id,
                            document_version_id=version_id,
                            position=position,
                        )
                        for position, block_id in enumerate(draft.source_block_ids)
                    ]
                )
                existing.append(chunk)
            self.session.flush()

        embedded_chunk_ids = set(
            self.session.scalars(
                select(ChunkEmbedding.evidence_chunk_id).where(
                    ChunkEmbedding.project_id == project_id,
                    ChunkEmbedding.document_version_id == version_id,
                    ChunkEmbedding.model_id == self.embedder.model_id,
                )
            )
        )
        missing = [chunk for chunk in existing if chunk.id not in embedded_chunk_ids]
        vectors = self.embedder.embed_documents([chunk.text for chunk in missing])
        if len(vectors) != len(missing):
            raise RuntimeError("embedding provider returned an unexpected vector count")
        for chunk, vector in zip(missing, vectors, strict=True):
            self.session.add(
                ChunkEmbedding(
                    project_id=project_id,
                    document_version_id=version_id,
                    evidence_chunk_id=chunk.id,
                    model_id=self.embedder.model_id,
                    dimensions=int(vector.size),
                    vector=pack_vector(vector),
                    content_sha256=chunk.content_sha256,
                )
            )
        self.session.flush()
        count = self.session.scalar(
            select(func.count())
            .select_from(ChunkEmbedding)
            .where(
                ChunkEmbedding.project_id == project_id,
                ChunkEmbedding.document_version_id == version_id,
                ChunkEmbedding.model_id == self.embedder.model_id,
            )
        )
        return IndexResult(
            project_id=project_id,
            document_id=document_id,
            document_version_id=version_id,
            index_version=self.indexer_version,
            model_id=self.embedder.model_id,
            chunk_count=len(existing),
            embedding_count=int(count or 0),
            created=created,
        )


class RetrievalService:
    def __init__(
        self,
        session: Session,
        *,
        embedder: TextEmbedder,
        index_version: str,
        candidate_limit: int,
        max_query_chars: int,
    ) -> None:
        self.session = session
        self.embedder = embedder
        self.index_version = index_version
        self.candidate_limit = candidate_limit
        self.max_query_chars = max_query_chars

    def _version_scope(
        self,
        *,
        owner_id: UUID,
        project_id: UUID,
        requested: list[UUID] | None,
    ) -> list[UUID]:
        _require_project(self.session, owner_id, project_id)
        rows = self.session.execute(
            select(
                EvidenceChunk.document_id,
                EvidenceChunk.document_version_id,
                DocumentVersion.version_number,
            )
            .join(
                DocumentVersion,
                (EvidenceChunk.document_version_id == DocumentVersion.id)
                & (EvidenceChunk.project_id == DocumentVersion.project_id),
            )
            .where(
                EvidenceChunk.project_id == project_id,
                EvidenceChunk.index_version == self.index_version,
            )
            .distinct()
            .order_by(EvidenceChunk.document_id, DocumentVersion.version_number.desc())
        ).all()
        indexed = {row.document_version_id for row in rows}
        if requested is not None:
            unique_requested = list(dict.fromkeys(requested))
            if any(version_id not in indexed for version_id in unique_requested):
                raise ResourceNotFoundError("indexed document version not found")
            return unique_requested
        latest: dict[UUID, UUID] = {}
        for row in rows:
            latest.setdefault(row.document_id, row.document_version_id)
        return list(latest.values())

    def _keyword_ranking(
        self,
        *,
        project_id: UUID,
        query: str,
        version_ids: list[UUID],
    ) -> list[tuple[UUID, float]]:
        expression = build_safe_fts_query(query)
        if expression is None or not version_ids:
            return []
        statement = text(
            """
            SELECT chunk_id,
                bm25(evidence_chunks_fts, 0.0, 0.0, 0.0, 0.0, 0.0, 0.25, 1.0)
                AS keyword_score
            FROM evidence_chunks_fts
            WHERE evidence_chunks_fts MATCH :query
              AND project_id = :project_id
              AND index_version = :index_version
              AND document_version_id IN :version_ids
            ORDER BY keyword_score, document_version_id, ordinal, chunk_id
            LIMIT :candidate_limit
            """
        ).bindparams(bindparam("version_ids", expanding=True))
        rows = self.session.execute(
            statement,
            {
                "query": expression,
                "project_id": project_id.hex,
                "index_version": self.index_version,
                "version_ids": [version_id.hex for version_id in version_ids],
                "candidate_limit": self.candidate_limit,
            },
        ).all()
        return [(UUID(row.chunk_id), float(row.keyword_score)) for row in rows]

    def _vector_ranking(
        self,
        *,
        project_id: UUID,
        query: str,
        version_ids: list[UUID],
    ) -> list[tuple[UUID, float]]:
        if not version_ids:
            return []
        query_vector = self.embedder.embed_query(query)
        rows = self.session.execute(
            select(
                EvidenceChunk.id,
                EvidenceChunk.document_id,
                EvidenceChunk.ordinal,
                ChunkEmbedding.vector,
                ChunkEmbedding.dimensions,
            )
            .join(
                ChunkEmbedding,
                (ChunkEmbedding.evidence_chunk_id == EvidenceChunk.id)
                & (ChunkEmbedding.project_id == EvidenceChunk.project_id),
            )
            .where(
                EvidenceChunk.project_id == project_id,
                EvidenceChunk.document_version_id.in_(version_ids),
                EvidenceChunk.index_version == self.index_version,
                ChunkEmbedding.model_id == self.embedder.model_id,
            )
            .order_by(EvidenceChunk.document_id, EvidenceChunk.ordinal)
            .limit(self.candidate_limit)
        ).all()
        scored = [
            (
                row.id,
                float(np.dot(query_vector, unpack_vector(row.vector, row.dimensions))),
            )
            for row in rows
        ]
        tie_breakers = {row.id: (str(row.document_id), row.ordinal) for row in rows}
        return sorted(
            scored,
            key=lambda item: (-item[1], *tie_breakers[item[0]], str(item[0])),
        )

    def _fuse(
        self,
        keyword: list[tuple[UUID, float]],
        vector: list[tuple[UUID, float]],
        mode: RetrievalMode,
    ) -> list[_RankedCandidate]:
        keyword_map = {
            chunk_id: (rank, score) for rank, (chunk_id, score) in enumerate(keyword, start=1)
        }
        vector_map = {
            chunk_id: (rank, score) for rank, (chunk_id, score) in enumerate(vector, start=1)
        }
        candidates = set(keyword_map) | set(vector_map)
        ranked: list[_RankedCandidate] = []
        for chunk_id in candidates:
            keyword_item = keyword_map.get(chunk_id)
            vector_item = vector_map.get(chunk_id)
            if mode is RetrievalMode.HYBRID:
                fusion_score = sum(
                    1.0 / (RRF_K + item[0])
                    for item in (keyword_item, vector_item)
                    if item is not None
                )
            elif mode is RetrievalMode.KEYWORD:
                fusion_score = 0.0 if keyword_item is None else 1.0 / keyword_item[0]
            else:
                fusion_score = 0.0 if vector_item is None else 1.0 / vector_item[0]
            ranked.append(
                _RankedCandidate(
                    chunk_id=chunk_id,
                    keyword_rank=None if keyword_item is None else keyword_item[0],
                    keyword_score=None if keyword_item is None else keyword_item[1],
                    vector_rank=None if vector_item is None else vector_item[0],
                    vector_score=None if vector_item is None else vector_item[1],
                    fusion_score=fusion_score,
                )
            )
        return sorted(
            ranked,
            key=lambda item: (
                -item.fusion_score,
                item.keyword_rank or self.candidate_limit + 1,
                item.vector_rank or self.candidate_limit + 1,
                str(item.chunk_id),
            ),
        )

    def search(
        self,
        *,
        owner_id: UUID,
        project_id: UUID,
        query: str,
        mode: RetrievalMode,
        top_k: int,
        version_ids: list[UUID] | None = None,
    ) -> SearchResult:
        normalized_query = unicodedata.normalize("NFKC", query).strip()
        if not normalized_query:
            raise ValueError("retrieval query cannot be blank")
        if len(normalized_query) > self.max_query_chars:
            raise ValueError("retrieval query is too long")
        if top_k < 1 or top_k > 100:
            raise ValueError("top_k must be between 1 and 100")

        started = time.perf_counter()
        scoped_versions = self._version_scope(
            owner_id=owner_id,
            project_id=project_id,
            requested=version_ids,
        )
        keyword = (
            self._keyword_ranking(
                project_id=project_id,
                query=normalized_query,
                version_ids=scoped_versions,
            )
            if mode in (RetrievalMode.KEYWORD, RetrievalMode.HYBRID)
            else []
        )
        vector = (
            self._vector_ranking(
                project_id=project_id,
                query=normalized_query,
                version_ids=scoped_versions,
            )
            if mode in (RetrievalMode.VECTOR, RetrievalMode.HYBRID)
            else []
        )
        candidates = self._fuse(keyword, vector, mode)[:top_k]
        latency_ms = (time.perf_counter() - started) * 1000
        run = RetrievalRun(
            project_id=project_id,
            query_text=normalized_query,
            query_sha256=hashlib.sha256(normalized_query.encode("utf-8")).hexdigest(),
            mode=mode,
            model_id=None if mode is RetrievalMode.KEYWORD else self.embedder.model_id,
            index_version=self.index_version,
            top_k=top_k,
            filters={"document_version_ids": [str(item) for item in scoped_versions]},
            latency_ms=latency_ms,
        )
        self.session.add(run)
        self.session.flush()
        for rank, candidate in enumerate(candidates, start=1):
            self.session.add(
                RetrievalHit(
                    project_id=project_id,
                    retrieval_run_id=run.id,
                    evidence_chunk_id=candidate.chunk_id,
                    rank=rank,
                    keyword_rank=candidate.keyword_rank,
                    keyword_score=candidate.keyword_score,
                    vector_rank=candidate.vector_rank,
                    vector_score=candidate.vector_score,
                    fusion_score=candidate.fusion_score,
                )
            )
        self.session.flush()
        hits = self._hydrate_hits(project_id=project_id, candidates=candidates)
        return SearchResult(
            run_id=run.id,
            project_id=project_id,
            query=normalized_query,
            mode=mode,
            model_id=run.model_id,
            index_version=self.index_version,
            version_ids=scoped_versions,
            latency_ms=latency_ms,
            hits=hits,
        )

    def get_run(
        self,
        *,
        owner_id: UUID,
        project_id: UUID,
        run_id: UUID,
    ) -> SearchResult:
        _require_project(self.session, owner_id, project_id)
        run = self.session.scalar(
            select(RetrievalRun).where(
                RetrievalRun.project_id == project_id,
                RetrievalRun.id == run_id,
            )
        )
        if run is None:
            raise ResourceNotFoundError("retrieval run not found")
        stored_hits = list(
            self.session.scalars(
                select(RetrievalHit)
                .where(
                    RetrievalHit.project_id == project_id,
                    RetrievalHit.retrieval_run_id == run_id,
                )
                .order_by(RetrievalHit.rank)
            )
        )
        candidates = [
            _RankedCandidate(
                chunk_id=hit.evidence_chunk_id,
                keyword_rank=hit.keyword_rank,
                keyword_score=hit.keyword_score,
                vector_rank=hit.vector_rank,
                vector_score=hit.vector_score,
                fusion_score=hit.fusion_score,
            )
            for hit in stored_hits
        ]
        raw_version_ids = run.filters.get("document_version_ids", [])
        version_ids = [UUID(value) for value in raw_version_ids if isinstance(value, str)]
        return SearchResult(
            run_id=run.id,
            project_id=project_id,
            query=run.query_text,
            mode=run.mode,
            model_id=run.model_id,
            index_version=run.index_version,
            version_ids=version_ids,
            latency_ms=run.latency_ms,
            hits=self._hydrate_hits(project_id=project_id, candidates=candidates),
        )

    def _hydrate_hits(
        self,
        *,
        project_id: UUID,
        candidates: list[_RankedCandidate],
    ) -> list[EvidenceHit]:
        if not candidates:
            return []
        ids = [candidate.chunk_id for candidate in candidates]
        rows = self.session.execute(
            select(EvidenceChunk, Document, DocumentVersion, Artifact)
            .join(
                Document,
                (EvidenceChunk.document_id == Document.id)
                & (EvidenceChunk.project_id == Document.project_id),
            )
            .join(
                DocumentVersion,
                (EvidenceChunk.document_version_id == DocumentVersion.id)
                & (EvidenceChunk.project_id == DocumentVersion.project_id),
            )
            .outerjoin(
                Artifact,
                (DocumentVersion.artifact_id == Artifact.id)
                & (DocumentVersion.project_id == Artifact.project_id),
            )
            .where(EvidenceChunk.project_id == project_id, EvidenceChunk.id.in_(ids))
        ).all()
        by_id = {row[0].id: row for row in rows}
        block_rows = self.session.execute(
            select(EvidenceChunkBlock.evidence_chunk_id, ContentBlock.id)
            .join(ContentBlock, EvidenceChunkBlock.content_block_id == ContentBlock.id)
            .where(
                EvidenceChunkBlock.project_id == project_id,
                EvidenceChunkBlock.evidence_chunk_id.in_(ids),
            )
            .order_by(EvidenceChunkBlock.evidence_chunk_id, EvidenceChunkBlock.position)
        ).all()
        block_ids: dict[UUID, list[UUID]] = {}
        for chunk_id, block_id in block_rows:
            block_ids.setdefault(chunk_id, []).append(block_id)

        hydrated: list[EvidenceHit] = []
        for rank, candidate in enumerate(candidates, start=1):
            chunk, document, version, artifact = by_id[candidate.chunk_id]
            hydrated.append(
                EvidenceHit(
                    chunk_id=chunk.id,
                    document_id=document.id,
                    document_version_id=version.id,
                    version_number=version.version_number,
                    artifact_id=None if artifact is None else artifact.id,
                    source_name=document.title if artifact is None else artifact.original_name,
                    document_title=document.title,
                    rank=rank,
                    keyword_rank=candidate.keyword_rank,
                    keyword_score=candidate.keyword_score,
                    vector_rank=candidate.vector_rank,
                    vector_score=candidate.vector_score,
                    fusion_score=candidate.fusion_score,
                    section_path=list(chunk.section_path),
                    page_start=chunk.page_start,
                    page_end=chunk.page_end,
                    text=chunk.text,
                    content_sha256=chunk.content_sha256,
                    source_block_ids=block_ids.get(chunk.id, []),
                    locator=dict(chunk.locator),
                )
            )
        return hydrated
