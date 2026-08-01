import threading
import time
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from kotonoha_api.db.database import Database
from kotonoha_api.db.models import ParseJob
from kotonoha_api.db.repositories import (
    DocumentRepository,
    ParseJobRepository,
    ParseResultRepository,
    ProjectRepository,
    UserRepository,
)
from kotonoha_api.db.types import utc_now
from kotonoha_api.domain.enums import ArtifactRole, DocumentFormat, JobStatus, ProjectKind
from kotonoha_api.jobs.executor import (
    DirectParseExecutor,
    IsolatedParseExecutor,
    IsolationLimits,
    ParseCancelledError,
)
from kotonoha_api.jobs.runner import JobWorker, JobWorkerLoop
from kotonoha_api.parsing.models import ParseResult
from kotonoha_api.parsing.serialization import parse_result_to_payload
from kotonoha_api.parsing.text import TextParser
from kotonoha_api.storage.artifact_store import ArtifactStore
from kotonoha_api.uploads import DocumentUploadService

REPOSITORY = Path(__file__).parents[3]
DOCX_SOURCE = REPOSITORY / "fixtures/synthetic_kirikou/input/c_journal_with_feedback.docx"


def ingest_source(
    database: Database,
    artifact_store: ArtifactStore,
    *,
    owner_id: UUID,
    source: Path = DOCX_SOURCE,
    max_attempts: int = 3,
) -> tuple[UUID, UUID, UUID, UUID]:
    with database.session() as session:
        UserRepository(session).ensure(user_id=owner_id, display_name="研究者")
        project = ProjectRepository(session).create(
            owner_id=owner_id,
            name=f"项目-{uuid4().hex}",
            kind=ProjectKind.JOURNAL_ARTICLE,
        )
        with source.open("rb") as stream:
            ingested = DocumentUploadService(
                artifact_store,
                max_bytes=64 * 1024 * 1024,
            ).ingest(
                session=session,
                owner_id=owner_id,
                project_id=project.id,
                stream=stream,
                filename=source.name,
                role=ArtifactRole.MANUSCRIPT,
            )
        ingested.job.max_attempts = max_attempts
        return project.id, ingested.document.id, ingested.version.id, ingested.job.id


def test_worker_parses_and_atomically_persists_blocks_annotations_and_summary(
    migrated_database: Database,
    artifact_store: ArtifactStore,
) -> None:
    owner_id = uuid4()
    project_id, document_id, version_id, job_id = ingest_source(
        migrated_database,
        artifact_store,
        owner_id=owner_id,
    )
    before = DOCX_SOURCE.read_bytes()
    worker = JobWorker(
        database=migrated_database,
        artifact_store=artifact_store,
        executor=DirectParseExecutor(),
        owner_id=owner_id,
        lease_seconds=30,
        worker_id="test-worker",
    )

    assert worker.run_once() is True
    assert worker.run_once() is False

    with migrated_database.session() as session:
        job = ParseJobRepository(session).get_owned(
            owner_id=owner_id,
            project_id=project_id,
            job_id=job_id,
        )
        assert job is not None
        assert job.status is JobStatus.SUCCEEDED
        assert job.progress == 100
        assert job.attempt == 1
        assert job.result_summary["annotations"] == 8
        parse = ParseResultRepository(session).get_owned(
            owner_id=owner_id,
            project_id=project_id,
            document_id=document_id,
            version_id=version_id,
        )
        assert parse is not None
        blocks = DocumentRepository(session).list_blocks(
            owner_id=owner_id,
            project_id=project_id,
            document_id=document_id,
            version_id=version_id,
        )
        annotations = ParseResultRepository(session).list_annotations(
            owner_id=owner_id,
            project_id=project_id,
            document_id=document_id,
            version_id=version_id,
        )
        assert blocks
        assert [annotation.ordinal for annotation in annotations] == list(range(8))
        assert {annotation.kind.value for annotation in annotations[-2:]} == {
            "deletion",
            "insertion",
        }
    assert DOCX_SOURCE.read_bytes() == before


def test_parse_result_and_job_completion_roll_back_together(
    migrated_database: Database,
    artifact_store: ArtifactStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner_id = uuid4()
    project_id, document_id, version_id, job_id = ingest_source(
        migrated_database,
        artifact_store,
        owner_id=owner_id,
    )

    def broken_complete(self: ParseJobRepository, **_kwargs: Any) -> ParseJob:
        del self
        raise RuntimeError("injected completion failure")

    monkeypatch.setattr(ParseJobRepository, "complete", broken_complete)
    worker = JobWorker(
        database=migrated_database,
        artifact_store=artifact_store,
        executor=DirectParseExecutor(),
        owner_id=owner_id,
        lease_seconds=30,
        worker_id="atomic-worker",
    )

    assert worker.run_once() is True

    with migrated_database.session() as session:
        job = ParseJobRepository(session).get_owned(
            owner_id=owner_id,
            project_id=project_id,
            job_id=job_id,
        )
        assert job is not None and job.status is JobStatus.QUEUED
        assert (
            ParseResultRepository(session).get_owned(
                owner_id=owner_id,
                project_id=project_id,
                document_id=document_id,
                version_id=version_id,
            )
            is None
        )
        assert (
            DocumentRepository(session).list_blocks(
                owner_id=owner_id,
                project_id=project_id,
                document_id=document_id,
                version_id=version_id,
            )
            == []
        )


def test_lease_recovery_is_owner_scoped_and_stops_after_max_attempts(
    migrated_database: Database,
    artifact_store: ArtifactStore,
) -> None:
    owner_id = uuid4()
    foreign_owner_id = uuid4()
    project_id, _document_id, _version_id, job_id = ingest_source(
        migrated_database,
        artifact_store,
        owner_id=owner_id,
        max_attempts=2,
    )
    foreign_project_id, _foreign_document, _foreign_version, foreign_job_id = ingest_source(
        migrated_database,
        artifact_store,
        owner_id=foreign_owner_id,
    )
    started = utc_now()

    with migrated_database.session() as session:
        jobs = ParseJobRepository(session)
        first = jobs.claim_next(
            owner_id=owner_id,
            worker_id="lease-worker",
            lease_seconds=10,
            now=started,
        )
        assert first is not None and first.id == job_id and first.attempt == 1
        assert (
            jobs.recover_expired(
                owner_id=foreign_owner_id,
                now=started + timedelta(seconds=11),
            )
            == 0
        )

    with migrated_database.session() as session:
        jobs = ParseJobRepository(session)
        assert (
            jobs.recover_expired(
                owner_id=owner_id,
                now=started + timedelta(seconds=11),
            )
            == 1
        )
        recovered = jobs.get_owned(owner_id=owner_id, project_id=project_id, job_id=job_id)
        assert recovered is not None and recovered.status is JobStatus.QUEUED
        second = jobs.claim_next(
            owner_id=owner_id,
            worker_id="lease-worker",
            lease_seconds=10,
            now=started + timedelta(seconds=12),
        )
        assert second is not None and second.attempt == 2

    with migrated_database.session() as session:
        jobs = ParseJobRepository(session)
        assert (
            jobs.recover_expired(
                owner_id=owner_id,
                now=started + timedelta(seconds=23),
            )
            == 1
        )
        exhausted = jobs.get_owned(owner_id=owner_id, project_id=project_id, job_id=job_id)
        assert exhausted is not None and exhausted.status is JobStatus.FAILED
        foreign = jobs.get_owned(
            owner_id=foreign_owner_id,
            project_id=foreign_project_id,
            job_id=foreign_job_id,
        )
        assert foreign is not None and foreign.status is JobStatus.QUEUED


class CancellingExecutor:
    def __init__(self, database: Database, owner_id: UUID, project_id: UUID) -> None:
        self.database = database
        self.owner_id = owner_id
        self.project_id = project_id

    def execute(
        self,
        *,
        source_path: Path,
        document_format: DocumentFormat,
        job_id: UUID,
        should_cancel: Callable[[], bool],
        heartbeat: Callable[[], None],
    ) -> ParseResult:
        del source_path, document_format, heartbeat
        with self.database.session() as session:
            ParseJobRepository(session).request_cancel(
                owner_id=self.owner_id,
                project_id=self.project_id,
                job_id=job_id,
            )
        if should_cancel():
            raise ParseCancelledError
        raise AssertionError("cancellation must be observed")


def test_running_job_observes_cancellation_without_persisting_results(
    migrated_database: Database,
    artifact_store: ArtifactStore,
) -> None:
    owner_id = uuid4()
    project_id, document_id, version_id, job_id = ingest_source(
        migrated_database,
        artifact_store,
        owner_id=owner_id,
    )
    worker = JobWorker(
        database=migrated_database,
        artifact_store=artifact_store,
        executor=CancellingExecutor(migrated_database, owner_id, project_id),
        owner_id=owner_id,
        lease_seconds=30,
        worker_id="cancel-worker",
    )

    assert worker.run_once() is True
    with migrated_database.session() as session:
        job = ParseJobRepository(session).get_owned(
            owner_id=owner_id,
            project_id=project_id,
            job_id=job_id,
        )
        assert job is not None and job.status is JobStatus.CANCELLED
        assert (
            ParseResultRepository(session).get_owned(
                owner_id=owner_id,
                project_id=project_id,
                document_id=document_id,
                version_id=version_id,
            )
            is None
        )


class WaitingExecutor:
    def __init__(self) -> None:
        self.started = threading.Event()

    def execute(
        self,
        *,
        source_path: Path,
        document_format: DocumentFormat,
        job_id: UUID,
        should_cancel: Callable[[], bool],
        heartbeat: Callable[[], None],
    ) -> ParseResult:
        del source_path, document_format, job_id
        self.started.set()
        while True:
            if should_cancel():
                raise ParseCancelledError
            heartbeat()
            time.sleep(0.01)


def test_worker_loop_clean_shutdown_returns_running_job_to_queue(
    migrated_database: Database,
    artifact_store: ArtifactStore,
) -> None:
    owner_id = uuid4()
    project_id, _document_id, _version_id, job_id = ingest_source(
        migrated_database,
        artifact_store,
        owner_id=owner_id,
    )
    executor = WaitingExecutor()
    loop = JobWorkerLoop(
        JobWorker(
            database=migrated_database,
            artifact_store=artifact_store,
            executor=executor,
            owner_id=owner_id,
            lease_seconds=30,
            worker_id="shutdown-worker",
        ),
        poll_interval_seconds=0.01,
    )

    loop.start()
    assert executor.started.wait(timeout=2)
    loop.stop(timeout=2)

    assert loop.is_alive is False
    with migrated_database.session() as session:
        job = ParseJobRepository(session).get_owned(
            owner_id=owner_id,
            project_id=project_id,
            job_id=job_id,
        )
        assert job is not None and job.status is JobStatus.QUEUED
        assert job.attempt == 0
        assert job.error_code == "worker_stopped"


def test_isolated_executor_uses_fixed_argv_and_drops_unrelated_environment_secrets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "feedback.txt"
    source.write_text("补充先行研究。", encoding="utf-8")
    expected = TextParser().parse(source)
    captured: dict[str, Any] = {}

    class FinishedProcess:
        returncode = 0

        @staticmethod
        def poll() -> int:
            return 0

    def fake_popen(command: list[str], **kwargs: Any) -> FinishedProcess:
        captured["command"] = command
        captured["environment"] = kwargs["env"]
        output_path = Path(command[command.index("--output") + 1])
        output_path.write_text(
            parse_result_to_payload(expected).model_dump_json(),
            encoding="utf-8",
        )
        return FinishedProcess()

    monkeypatch.setenv("OPENAI_API_KEY", "must-not-reach-parser")
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/test")
    monkeypatch.setattr("kotonoha_api.jobs.executor.shutil.which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr("kotonoha_api.jobs.executor.subprocess.Popen", fake_popen)
    executor = IsolatedParseExecutor(
        project_root=REPOSITORY,
        python_executable=Path("/usr/bin/python3"),
        limits=IsolationLimits(
            memory_bytes=512 * 1024 * 1024,
            swap_bytes=64 * 1024 * 1024,
            output_bytes=8 * 1024 * 1024,
            task_count=32,
            timeout_seconds=30,
        ),
    )

    result = executor.execute(
        source_path=source,
        document_format=DocumentFormat.TEXT,
        job_id=uuid4(),
        should_cancel=lambda: False,
        heartbeat=lambda: None,
    )

    assert result.source_sha256 == expected.source_sha256
    environment = captured["environment"]
    assert "OPENAI_API_KEY" not in environment
    assert environment["XDG_RUNTIME_DIR"] == "/run/user/test"
    command = captured["command"]
    assert "PrivateNetwork=yes" in command
    assert "ProtectSystem=strict" in command
    assert "ProtectHome=tmpfs" in command
    assert "NoNewPrivileges=yes" in command
    assert any(value.startswith("BindReadOnlyPaths=") for value in command)
    assert any(value.startswith("ReadWritePaths=") for value in command)
    separator = command.index("--")
    assert command[separator + 1 : separator + 3] == ["/usr/bin/env", "-i"]
    assert any(value.startswith("TMPDIR=") for value in command[separator + 3 :])
    assert not any(value.startswith("OPENAI_API_KEY=") for value in command)
    python_index = command.index("/usr/bin/python3")
    assert command[python_index + 1 : command.index("--input")] == [
        "-m",
        "kotonoha_api.jobs.parse_worker",
    ]


def test_isolated_executor_stops_its_unit_when_cancellation_is_requested(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "feedback.txt"
    source.write_text("修改意见", encoding="utf-8")
    stopped = threading.Event()

    class RunningProcess:
        returncode: int | None = None

        @staticmethod
        def poll() -> None:
            return None

    process = RunningProcess()

    def fake_popen(_command: list[str], **_kwargs: Any) -> RunningProcess:
        return process

    def fake_stop(_systemctl: str, _unit_name: str, _process: Any) -> None:
        process.returncode = -15
        stopped.set()

    monkeypatch.setattr("kotonoha_api.jobs.executor.shutil.which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr("kotonoha_api.jobs.executor.subprocess.Popen", fake_popen)
    monkeypatch.setattr(IsolatedParseExecutor, "_stop_unit", staticmethod(fake_stop))
    executor = IsolatedParseExecutor(
        project_root=REPOSITORY,
        python_executable=Path("/usr/bin/python3"),
        limits=IsolationLimits(
            memory_bytes=512 * 1024 * 1024,
            swap_bytes=0,
            output_bytes=8 * 1024 * 1024,
            task_count=32,
            timeout_seconds=30,
        ),
    )

    with pytest.raises(ParseCancelledError):
        executor.execute(
            source_path=source,
            document_format=DocumentFormat.TEXT,
            job_id=uuid4(),
            should_cancel=lambda: True,
            heartbeat=lambda: None,
        )

    assert stopped.is_set()


@pytest.mark.system_cgroup
def test_real_cgroup_worker_completes_an_uploaded_text_job(
    migrated_database: Database,
    artifact_store: ArtifactStore,
) -> None:
    owner_id = uuid4()
    source = REPOSITORY / "fixtures/synthetic_kirikou/input/chat_feedback.txt"
    project_id, _document_id, _version_id, job_id = ingest_source(
        migrated_database,
        artifact_store,
        owner_id=owner_id,
        source=source,
    )
    worker = JobWorker(
        database=migrated_database,
        artifact_store=artifact_store,
        executor=IsolatedParseExecutor(
            project_root=REPOSITORY,
            limits=IsolationLimits(
                memory_bytes=512 * 1024 * 1024,
                swap_bytes=64 * 1024 * 1024,
                output_bytes=8 * 1024 * 1024,
                task_count=32,
                timeout_seconds=30,
            ),
        ),
        owner_id=owner_id,
        lease_seconds=60,
        worker_id="real-cgroup-worker",
    )

    assert worker.run_once() is True
    with migrated_database.session() as session:
        job = ParseJobRepository(session).get_owned(
            owner_id=owner_id,
            project_id=project_id,
            job_id=job_id,
        )
        assert job is not None and job.status is JobStatus.SUCCEEDED
        assert job.result_summary["blocks"] >= 1
