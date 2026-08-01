import logging
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from uuid import UUID, uuid4

from kotonoha_api.db.database import Database
from kotonoha_api.db.models import Artifact, Document, DocumentVersion
from kotonoha_api.db.repositories import (
    ArtifactRepository,
    DocumentRepository,
    NewContentBlock,
    NewDocumentAnnotation,
    NewDocumentParse,
    ParseJobRepository,
    ParseResultRepository,
)
from kotonoha_api.domain.enums import AnnotationKind, DocumentFormat
from kotonoha_api.domain.errors import (
    ArtifactIntegrityError,
    InvalidDocumentError,
    JobStateConflictError,
    OcrUnavailableError,
    ParseExecutionError,
    ParsingError,
)
from kotonoha_api.jobs.executor import ParseCancelledError, ParseWorkerStoppingError
from kotonoha_api.parsing.models import ParseResult, RevisionKind
from kotonoha_api.parsing.serialization import parse_result_to_payload
from kotonoha_api.storage.artifact_store import ArtifactStore

LOGGER = logging.getLogger(__name__)
PARSER_VERSION = "stage4-v1"


class ParseExecutor(Protocol):
    def execute(
        self,
        *,
        source_path: Path,
        document_format: DocumentFormat,
        job_id: UUID,
        should_cancel: Callable[[], bool],
        heartbeat: Callable[[], None],
    ) -> ParseResult: ...


@dataclass(frozen=True, slots=True)
class ClaimedParseJob:
    job_id: UUID
    project_id: UUID
    document_id: UUID
    version_id: UUID
    artifact: Artifact
    document: Document
    version: DocumentVersion


class JobWorker:
    def __init__(
        self,
        *,
        database: Database,
        artifact_store: ArtifactStore,
        executor: ParseExecutor,
        owner_id: UUID,
        lease_seconds: int,
        worker_id: str | None = None,
    ) -> None:
        self.database = database
        self.artifact_store = artifact_store
        self.executor = executor
        self.owner_id = owner_id
        self.lease_seconds = lease_seconds
        self.worker_id = worker_id or f"{socket.gethostname()}:{uuid4().hex}"
        self._stop_requested = threading.Event()

    def request_stop(self) -> None:
        self._stop_requested.set()

    def reset_stop(self) -> None:
        self._stop_requested.clear()

    def run_once(self) -> bool:
        claimed = self._claim()
        if claimed is None:
            return False
        heartbeat_interval = max(1.0, min(5.0, self.lease_seconds / 3))
        last_heartbeat = time.monotonic()

        def heartbeat() -> None:
            nonlocal last_heartbeat
            current = time.monotonic()
            if current - last_heartbeat < heartbeat_interval:
                return
            self._heartbeat(claimed.job_id)
            last_heartbeat = current

        try:
            verified = self.artifact_store.verify(claimed.artifact.storage_key)
            if (
                verified.sha256 != claimed.version.content_sha256
                or verified.byte_size != claimed.artifact.byte_size
            ):
                raise ArtifactIntegrityError("artifact integrity changed after upload")
            result = self.executor.execute(
                source_path=self.artifact_store.resolve(claimed.artifact.storage_key),
                document_format=claimed.document.format,
                job_id=claimed.job_id,
                should_cancel=lambda: self._should_cancel(claimed.job_id),
                heartbeat=heartbeat,
            )
            if result.source_sha256 != claimed.version.content_sha256:
                raise ArtifactIntegrityError(
                    "parser result hash does not match the source artifact"
                )
            if result.source_format != claimed.document.format:
                raise ArtifactIntegrityError("parser result format does not match the document")
            self._persist_success(claimed, result)
        except ParseCancelledError:
            self._cancel_running(claimed.job_id)
        except ParseWorkerStoppingError:
            self._release_for_shutdown(claimed.job_id)
        except JobStateConflictError:
            LOGGER.warning("parse worker lost its job lease", extra={"job_id": str(claimed.job_id)})
        except (
            InvalidDocumentError,
            OcrUnavailableError,
            ArtifactIntegrityError,
            FileNotFoundError,
        ) as error:
            self._fail(claimed.job_id, error=error, retryable=False)
        except ParseExecutionError as error:
            self._fail(claimed.job_id, error=error, retryable=True)
        except ParsingError as error:
            self._fail(claimed.job_id, error=error, retryable=False)
        except Exception as error:
            LOGGER.exception("unexpected parse job failure", extra={"job_id": str(claimed.job_id)})
            self._fail(claimed.job_id, error=error, retryable=True)
        return True

    def _claim(self) -> ClaimedParseJob | None:
        with self.database.session() as session:
            job = ParseJobRepository(session).claim_next(
                owner_id=self.owner_id,
                worker_id=self.worker_id,
                lease_seconds=self.lease_seconds,
            )
            if job is None:
                return None
            documents = DocumentRepository(session)
            document = documents.get_owned(
                owner_id=self.owner_id,
                project_id=job.project_id,
                document_id=job.document_id,
            )
            version = documents.get_version(
                owner_id=self.owner_id,
                project_id=job.project_id,
                document_id=job.document_id,
                version_id=job.document_version_id,
            )
            if document is None or version is None or version.artifact_id is None:
                raise ArtifactIntegrityError("parse job references an incomplete document version")
            artifact = ArtifactRepository(session).get_owned(
                owner_id=self.owner_id,
                project_id=job.project_id,
                artifact_id=version.artifact_id,
            )
            if artifact is None:
                raise ArtifactIntegrityError("parse job artifact is outside the project")
            return ClaimedParseJob(
                job_id=job.id,
                project_id=job.project_id,
                document_id=job.document_id,
                version_id=job.document_version_id,
                artifact=artifact,
                document=document,
                version=version,
            )

    def _heartbeat(self, job_id: UUID) -> None:
        with self.database.session() as session:
            updated = ParseJobRepository(session).heartbeat(
                job_id=job_id,
                worker_id=self.worker_id,
                lease_seconds=self.lease_seconds,
                progress=50,
            )
            if not updated:
                raise JobStateConflictError("worker no longer holds the running job lease")

    def _cancellation_requested(self, job_id: UUID) -> bool:
        with self.database.session() as session:
            return ParseJobRepository(session).cancellation_requested(
                job_id=job_id,
                worker_id=self.worker_id,
            )

    def _should_cancel(self, job_id: UUID) -> bool:
        if self._stop_requested.is_set():
            raise ParseWorkerStoppingError
        return self._cancellation_requested(job_id)

    def _persist_success(self, claimed: ClaimedParseJob, result: ParseResult) -> None:
        payload = parse_result_to_payload(result)
        payload_data = payload.model_dump(mode="json")
        blocks = [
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
            for block in payload.blocks
        ]
        annotations = [
            NewDocumentAnnotation(
                ordinal=index,
                external_id=comment.comment_id,
                kind=AnnotationKind.COMMENT,
                text=comment.text,
                anchor_text=comment.anchor_text,
                author=comment.author,
                source_created_at=comment.created_at,
                locator=comment.locator.model_dump(mode="json"),
                metadata={},
            )
            for index, comment in enumerate(payload.comments)
        ]
        revision_offset = len(annotations)
        annotations.extend(
            NewDocumentAnnotation(
                ordinal=revision_offset + index,
                external_id=revision.revision_id,
                kind=(
                    AnnotationKind.INSERTION
                    if revision.kind is RevisionKind.INSERTION
                    else AnnotationKind.DELETION
                ),
                text=revision.text,
                anchor_text=None,
                author=revision.author,
                source_created_at=revision.created_at,
                locator=revision.locator.model_dump(mode="json"),
                metadata={"revision_kind": revision.kind.value},
            )
            for index, revision in enumerate(payload.revisions)
        )
        parsed = NewDocumentParse(
            source_format=payload.source_format,
            source_sha256=payload.source_sha256,
            parser_version=PARSER_VERSION,
            page_count=payload.page_count,
            ocr_pages=payload.ocr_pages,
            metadata=payload.metadata,
            quality=payload.quality.model_dump(mode="json"),
        )
        with self.database.session() as session:
            jobs = ParseJobRepository(session)
            if jobs.cancellation_requested(job_id=claimed.job_id, worker_id=self.worker_id):
                jobs.cancel_running(job_id=claimed.job_id, worker_id=self.worker_id)
                return
            parse_record, block_records, annotation_records, _created = ParseResultRepository(
                session
            ).save(
                owner_id=self.owner_id,
                project_id=claimed.project_id,
                document_id=claimed.document_id,
                version_id=claimed.version_id,
                parsed=parsed,
                blocks=blocks,
                annotations=annotations,
            )
            jobs.complete(
                job_id=claimed.job_id,
                worker_id=self.worker_id,
                result_summary={
                    "parse_id": str(parse_record.id),
                    "blocks": len(block_records),
                    "annotations": len(annotation_records),
                    "pages": payload.page_count,
                    "ocr_pages": payload.ocr_pages,
                    "issues": len(payload_data["quality"]["issues"]),
                },
            )

    def _cancel_running(self, job_id: UUID) -> None:
        with self.database.session() as session:
            ParseJobRepository(session).cancel_running(job_id=job_id, worker_id=self.worker_id)

    def _release_for_shutdown(self, job_id: UUID) -> None:
        with self.database.session() as session:
            ParseJobRepository(session).release_for_shutdown(
                job_id=job_id,
                worker_id=self.worker_id,
            )

    def _fail(self, job_id: UUID, *, error: Exception, retryable: bool) -> None:
        with self.database.session() as session:
            ParseJobRepository(session).fail(
                job_id=job_id,
                worker_id=self.worker_id,
                error_code=type(error).__name__,
                error_message=str(error) or type(error).__name__,
                retryable=retryable,
                retry_delay_seconds=1,
            )


class JobWorkerLoop:
    def __init__(self, worker: JobWorker, *, poll_interval_seconds: float) -> None:
        if poll_interval_seconds <= 0:
            raise ValueError("job poll interval must be positive")
        self.worker = worker
        self.poll_interval_seconds = poll_interval_seconds
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self.worker.reset_stop()
        self._thread = threading.Thread(
            target=self._run,
            name="kotonoha-job-worker",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 10) -> None:
        self._stop_event.set()
        self.worker.request_stop()
        if self._thread is not None:
            self._thread.join(timeout=timeout)

    @property
    def is_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _run(self) -> None:
        while not self._stop_event.is_set():
            try:
                did_work = self.worker.run_once()
            except Exception:
                LOGGER.exception("job worker iteration failed")
                did_work = False
            if not did_work:
                self._stop_event.wait(self.poll_interval_seconds)
