import json
import os
import resource
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from conftest import REPOSITORY_ROOT, alembic_config

from alembic import command
from kotonoha_api.db.database import Database
from kotonoha_api.db.repositories import (
    ArtifactRepository,
    DocumentRepository,
    NewContentBlock,
    NewDocumentParse,
    ParseResultRepository,
    ProjectRepository,
    UserRepository,
)
from kotonoha_api.domain.enums import ArtifactRole, DocumentFormat, ProjectKind, RetrievalMode
from kotonoha_api.parsing.pdf import PdfParseOptions, PdfParser
from kotonoha_api.parsing.serialization import parse_result_to_payload
from kotonoha_api.retrieval.embeddings import FastEmbedTextEmbedder
from kotonoha_api.retrieval.service import EvidenceIndexService, RetrievalService
from kotonoha_api.storage.artifact_store import ArtifactStore

DATASET_ROOT = REPOSITORY_ROOT / "fixtures" / "synthetic_kirikou"
MODEL_ID = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
INDEX_VERSION = "chapter-trigram-v1"


def _persist_pdf(
    *,
    database: Database,
    store: ArtifactStore,
    owner_id: UUID,
    project_id: UUID,
    relative_path: str,
) -> tuple[UUID, UUID]:
    path = DATASET_ROOT / relative_path
    parsed = parse_result_to_payload(
        PdfParser(options=PdfParseOptions(enable_ocr=False, minimum_text_characters=0)).parse(path)
    )
    with database.session() as session:
        stored = store.put_bytes(path.read_bytes())
        artifact, _ = ArtifactRepository(session).register(
            owner_id=owner_id,
            project_id=project_id,
            stored=stored,
            original_name=path.name,
            media_type="application/pdf",
            role=(
                ArtifactRole.SOURCE_TEXT
                if relative_path.startswith("input/original/")
                else ArtifactRole.REFERENCE
            ),
        )
        documents = DocumentRepository(session)
        document = documents.create(
            owner_id=owner_id,
            project_id=project_id,
            title=path.stem,
            format=DocumentFormat.PDF,
        )
        version = documents.append_version(
            owner_id=owner_id,
            project_id=project_id,
            document_id=document.id,
            artifact_id=artifact.id,
            content_sha256=artifact.sha256,
        )
        ParseResultRepository(session).save(
            owner_id=owner_id,
            project_id=project_id,
            document_id=document.id,
            version_id=version.id,
            parsed=NewDocumentParse(
                source_format=parsed.source_format,
                source_sha256=parsed.source_sha256,
                parser_version="acceptance-pdf-v1",
                page_count=parsed.page_count,
                ocr_pages=parsed.ocr_pages,
                metadata=parsed.metadata,
                quality=parsed.quality.model_dump(mode="json"),
            ),
            blocks=[
                NewContentBlock(
                    ordinal=block.locator.ordinal,
                    kind=block.kind,
                    text=block.text,
                    page_number=block.locator.page_number,
                    locator={
                        **block.locator.model_dump(mode="json"),
                        "metadata": block.metadata,
                    },
                    content_sha256=block.content_sha256,
                )
                for block in parsed.blocks
            ],
            annotations=[],
        )
        return document.id, version.id


@pytest.mark.retrieval_acceptance
def test_fixed_five_evidence_recall_and_citation_gate(tmp_path: Path) -> None:
    if os.getenv("KOTONOHA_REQUIRE_RETRIEVAL") != "1":
        pytest.skip("set KOTONOHA_REQUIRE_RETRIEVAL=1 to run the real multilingual model gate")

    database_url = f"sqlite+pysqlite:///{tmp_path / 'acceptance.db'}"
    command.upgrade(alembic_config(database_url), "head")
    database = Database(database_url)
    store = ArtifactStore(tmp_path / "artifacts")
    owner_id = UUID("00000000-0000-0000-0000-000000000001")
    embedder = FastEmbedTextEmbedder(
        model_id=MODEL_ID,
        cache_dir=REPOSITORY_ROOT / "data" / "models" / "fastembed",
        threads=2,
    )
    gold_evidence: list[dict[str, Any]] = json.loads(
        (DATASET_ROOT / "expected" / "gold_evidence.json").read_text()
    )
    retrieval_queries: list[dict[str, Any]] = json.loads(
        (REPOSITORY_ROOT / "fixtures" / "expected" / "stage5_retrieval_queries.json").read_text()
    )
    queries = {item["evidence_id"]: item["query"] for item in retrieval_queries}

    try:
        with database.session() as session:
            UserRepository(session).ensure(user_id=owner_id, display_name="验收研究者")
            project = ProjectRepository(session).create(
                owner_id=owner_id,
                name="固定五证据验收",
                kind=ProjectKind.JOURNAL_ARTICLE,
            )
            project_id = project.id

        versions: dict[str, tuple[UUID, UUID]] = {}
        for relative_path in dict.fromkeys(item["file"] for item in gold_evidence):
            document_id, version_id = _persist_pdf(
                database=database,
                store=store,
                owner_id=owner_id,
                project_id=project_id,
                relative_path=relative_path,
            )
            versions[relative_path] = (document_id, version_id)
            with database.session() as session:
                indexed = EvidenceIndexService(
                    session,
                    embedder=embedder,
                    index_version=INDEX_VERSION,
                    max_chars=900,
                    overlap_chars=120,
                ).index_version(
                    owner_id=owner_id,
                    project_id=project_id,
                    document_id=document_id,
                    version_id=version_id,
                )
                assert indexed.chunk_count == indexed.embedding_count

        metrics: dict[str, dict[str, Any]] = {}
        for mode in (RetrievalMode.KEYWORD, RetrievalMode.VECTOR, RetrievalMode.HYBRID):
            found = 0
            correct_citations = 0
            cases: list[dict[str, Any]] = []
            for evidence in gold_evidence:
                query = queries[evidence["evidence_id"]]
                with database.session() as session:
                    result = RetrievalService(
                        session,
                        embedder=embedder,
                        index_version=INDEX_VERSION,
                        candidate_limit=2000,
                        max_query_chars=2000,
                    ).search(
                        owner_id=owner_id,
                        project_id=project_id,
                        query=query,
                        mode=mode,
                        top_k=5,
                    )
                matching = next(
                    (
                        hit
                        for hit in result.hits
                        if hit.source_name == Path(evidence["file"]).name
                        and evidence["quote"] in hit.text
                    ),
                    None,
                )
                recalled = matching is not None
                citation_ok = bool(
                    matching is not None
                    and matching.page_start is not None
                    and matching.page_end is not None
                    and matching.page_start <= evidence["page"] <= matching.page_end
                )
                found += int(recalled)
                correct_citations += int(citation_ok)
                top_hit = result.hits[0] if result.hits else None
                cases.append(
                    {
                        "evidence_id": evidence["evidence_id"],
                        "query": query,
                        "expected": {
                            "source_name": Path(evidence["file"]).name,
                            "page": evidence["page"],
                            "quote": evidence["quote"],
                        },
                        "recalled": recalled,
                        "citation_correct": citation_ok,
                        "rank": None if matching is None else matching.rank,
                        "matched_hit": (
                            None
                            if matching is None
                            else {
                                "chunk_id": str(matching.chunk_id),
                                "source_name": matching.source_name,
                                "page_start": matching.page_start,
                                "page_end": matching.page_end,
                                "text": matching.text,
                            }
                        ),
                        "top_hit": (
                            None
                            if top_hit is None
                            else {
                                "chunk_id": str(top_hit.chunk_id),
                                "source_name": top_hit.source_name,
                                "page_start": top_hit.page_start,
                                "page_end": top_hit.page_end,
                                "text": top_hit.text,
                            }
                        ),
                    }
                )
            metrics[mode.value] = {
                "recall_at_5": found / len(gold_evidence),
                "citation_accuracy": correct_citations / len(gold_evidence),
                "cases": cases,
            }

        report = {
            "dataset": "kotonoha-synthetic-kirikou-v1",
            "model_id": MODEL_ID,
            "index_version": INDEX_VERSION,
            "gold_evidence_count": len(gold_evidence),
            "metrics": metrics,
            "max_rss_mib": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 2),
            "gate": {
                "hybrid_recall_at_5_required": 1.0,
                "hybrid_citation_accuracy_required": 1.0,
                "passed": (
                    metrics["hybrid"]["recall_at_5"] == 1.0
                    and metrics["hybrid"]["citation_accuracy"] == 1.0
                ),
            },
        }
        report_path = os.getenv("KOTONOHA_RETRIEVAL_REPORT")
        if report_path:
            destination = Path(report_path)
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(
                json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )

        assert metrics["hybrid"]["recall_at_5"] == 1.0, report
        assert metrics["hybrid"]["citation_accuracy"] == 1.0, report
    finally:
        database.dispose()
