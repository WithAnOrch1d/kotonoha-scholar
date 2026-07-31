import hashlib
from dataclasses import replace
from datetime import UTC

import pytest
from sqlalchemy.exc import IntegrityError

from kotonoha_api.db.database import Database
from kotonoha_api.db.models import Artifact, ContentBlock, DocumentVersion
from kotonoha_api.db.repositories import (
    ArtifactRepository,
    DocumentRepository,
    NewContentBlock,
    ProjectRepository,
    UserRepository,
)
from kotonoha_api.domain.enums import (
    ArtifactRole,
    BlockKind,
    DocumentFormat,
    ProjectKind,
)
from kotonoha_api.domain.errors import (
    ArtifactIntegrityError,
    ImmutableRecordError,
    ResourceNotFoundError,
)
from kotonoha_api.storage.artifact_store import ArtifactStore


def sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def test_database_session_rolls_back_on_error(migrated_database: Database) -> None:
    user_id = None
    with (
        pytest.raises(RuntimeError, match="stop transaction"),
        migrated_database.session() as session,
    ):
        user = UserRepository(session).create("不应保存")
        user_id = user.id
        raise RuntimeError("stop transaction")

    assert user_id is not None
    with migrated_database.session() as session:
        assert UserRepository(session).get(user_id) is None


def test_repositories_enforce_owner_and_project_scope(
    migrated_database: Database, artifact_store: ArtifactStore
) -> None:
    with migrated_database.session() as session:
        users = UserRepository(session)
        projects = ProjectRepository(session)
        owner = users.create("研究者 A")
        other_user = users.create("研究者 B")
        project = projects.create(
            owner_id=owner.id,
            name="C刊论文",
            kind=ProjectKind.JOURNAL_ARTICLE,
        )
        other_project = projects.create(
            owner_id=other_user.id,
            name="毕业论文",
            kind=ProjectKind.THESIS,
        )

        stored = artifact_store.put_bytes(b"paper source")
        artifact, _ = ArtifactRepository(session).register(
            owner_id=owner.id,
            project_id=project.id,
            stored=stored,
            original_name="paper.docx",
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            role=ArtifactRole.MANUSCRIPT,
        )
        documents = DocumentRepository(session)
        document = documents.create(
            owner_id=owner.id,
            project_id=project.id,
            title="霧郷の境界表象",
            format=DocumentFormat.DOCX,
            language_code="zh-CN",
        )
        version = documents.append_version(
            owner_id=owner.id,
            project_id=project.id,
            document_id=document.id,
            artifact_id=artifact.id,
            content_sha256=artifact.sha256,
        )
        documents.add_blocks(
            owner_id=owner.id,
            project_id=project.id,
            document_id=document.id,
            version_id=version.id,
            blocks=[
                NewContentBlock(
                    ordinal=0,
                    kind=BlockKind.HEADING,
                    text="一、境界空間",
                    page_number=1,
                    locator={"paragraph": 0},
                    content_sha256=sha256("一、境界空間"),
                )
            ],
        )

        assert projects.get_owned(owner_id=other_user.id, project_id=project.id) is None
        assert projects.list_owned(other_user.id) == [other_project]
        assert (
            ArtifactRepository(session).get_owned(
                owner_id=other_user.id,
                project_id=project.id,
                artifact_id=artifact.id,
            )
            is None
        )
        assert (
            ArtifactRepository(session).list_owned(owner_id=other_user.id, project_id=project.id)
            == []
        )
        assert (
            documents.get_owned(
                owner_id=other_user.id,
                project_id=project.id,
                document_id=document.id,
            )
            is None
        )
        assert (
            documents.list_versions(
                owner_id=other_user.id,
                project_id=project.id,
                document_id=document.id,
            )
            == []
        )
        assert (
            documents.list_blocks(
                owner_id=other_user.id,
                project_id=project.id,
                document_id=document.id,
                version_id=version.id,
            )
            == []
        )


def test_artifacts_deduplicate_within_project_but_remain_project_scoped(
    migrated_database: Database, artifact_store: ArtifactStore
) -> None:
    stored = artifact_store.put_bytes(b"same reference PDF")

    with migrated_database.session() as session:
        user = UserRepository(session).create("研究者")
        projects = ProjectRepository(session)
        first_project = projects.create(
            owner_id=user.id,
            name="论文一",
            kind=ProjectKind.JOURNAL_ARTICLE,
        )
        second_project = projects.create(
            owner_id=user.id,
            name="论文二",
            kind=ProjectKind.THESIS,
        )
        artifacts = ArtifactRepository(session)

        first, first_created = artifacts.register(
            owner_id=user.id,
            project_id=first_project.id,
            stored=stored,
            original_name="reference.pdf",
            media_type="application/pdf",
            role=ArtifactRole.REFERENCE,
        )
        duplicate, duplicate_created = artifacts.register(
            owner_id=user.id,
            project_id=first_project.id,
            stored=stored,
            original_name="renamed.pdf",
            media_type="application/pdf",
            role=ArtifactRole.REFERENCE,
        )
        second, second_created = artifacts.register(
            owner_id=user.id,
            project_id=second_project.id,
            stored=stored,
            original_name="reference.pdf",
            media_type="application/pdf",
            role=ArtifactRole.REFERENCE,
        )

        assert first_created is True
        assert duplicate_created is False
        assert duplicate.id == first.id
        assert second_created is True
        assert second.id != first.id
        assert second.storage_key == first.storage_key
        assert len(artifacts.list_owned(owner_id=user.id, project_id=first_project.id)) == 1

    stored_files = [path for path in artifact_store.root.rglob("*") if path.is_file()]
    assert len(stored_files) == 1


def test_repository_rejects_inconsistent_stored_artifact(
    migrated_database: Database, artifact_store: ArtifactStore
) -> None:
    stored = artifact_store.put_bytes(b"valid bytes")

    with migrated_database.session() as session:
        user = UserRepository(session).create("研究者")
        project = ProjectRepository(session).create(
            owner_id=user.id,
            name="论文",
            kind=ProjectKind.JOURNAL_ARTICLE,
        )
        with pytest.raises(ArtifactIntegrityError, match="storage key"):
            ArtifactRepository(session).register(
                owner_id=user.id,
                project_id=project.id,
                stored=replace(stored, storage_key=f"sha256/00/00/{'0' * 64}"),
                original_name="paper.docx",
                media_type="application/octet-stream",
                role=ArtifactRole.MANUSCRIPT,
            )


def test_document_versions_are_append_only_and_keep_source_hash(
    migrated_database: Database, artifact_store: ArtifactStore
) -> None:
    source = artifact_store.put_bytes(b"original DOCX bytes")

    with migrated_database.session() as session:
        user = UserRepository(session).create("研究者")
        project = ProjectRepository(session).create(
            owner_id=user.id,
            name="C刊论文",
            kind=ProjectKind.JOURNAL_ARTICLE,
        )
        artifact, _ = ArtifactRepository(session).register(
            owner_id=user.id,
            project_id=project.id,
            stored=source,
            original_name="draft.docx",
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            role=ArtifactRole.MANUSCRIPT,
        )
        documents = DocumentRepository(session)
        document = documents.create(
            owner_id=user.id,
            project_id=project.id,
            title="初稿",
            format=DocumentFormat.DOCX,
        )
        first = documents.append_version(
            owner_id=user.id,
            project_id=project.id,
            document_id=document.id,
            artifact_id=artifact.id,
            content_sha256=artifact.sha256,
            change_summary="导入原稿",
        )
        second = documents.append_version(
            owner_id=user.id,
            project_id=project.id,
            document_id=document.id,
            content_sha256=sha256("structured revision"),
            change_summary="候选修改",
        )

        assert first.version_number == 1
        assert second.version_number == 2
        assert second.parent_version_id == first.id
        assert (
            documents.latest_version(
                owner_id=user.id,
                project_id=project.id,
                document_id=document.id,
            )
            == second
        )
        assert (
            documents.count_versions(
                owner_id=user.id,
                project_id=project.id,
                document_id=document.id,
            )
            == 2
        )
        assert artifact.sha256 == source.sha256
        assert artifact_store.read_bytes(source.storage_key) == b"original DOCX bytes"
        assert first.created_at.tzinfo == UTC

        second.change_summary = "mutated"
        with pytest.raises(ImmutableRecordError, match="append-only"):
            session.flush()
        session.rollback()


def test_repository_rejects_artifact_from_another_project(
    migrated_database: Database, artifact_store: ArtifactStore
) -> None:
    stored = artifact_store.put_bytes(b"project B only")

    with migrated_database.session() as session:
        user = UserRepository(session).create("研究者")
        projects = ProjectRepository(session)
        project_a = projects.create(owner_id=user.id, name="A", kind=ProjectKind.JOURNAL_ARTICLE)
        project_b = projects.create(owner_id=user.id, name="B", kind=ProjectKind.THESIS)
        artifact_b, _ = ArtifactRepository(session).register(
            owner_id=user.id,
            project_id=project_b.id,
            stored=stored,
            original_name="b.pdf",
            media_type="application/pdf",
            role=ArtifactRole.REFERENCE,
        )
        documents = DocumentRepository(session)
        document_a = documents.create(
            owner_id=user.id,
            project_id=project_a.id,
            title="A",
            format=DocumentFormat.DOCX,
        )

        with pytest.raises(ResourceNotFoundError, match="artifact not found"):
            documents.append_version(
                owner_id=user.id,
                project_id=project_a.id,
                document_id=document_a.id,
                artifact_id=artifact_b.id,
                content_sha256=artifact_b.sha256,
            )


def test_persisted_artifact_content_identity_cannot_be_mutated(
    migrated_database: Database, artifact_store: ArtifactStore
) -> None:
    stored = artifact_store.put_bytes(b"immutable")
    with migrated_database.session() as session:
        user = UserRepository(session).create("研究者")
        project = ProjectRepository(session).create(
            owner_id=user.id,
            name="论文",
            kind=ProjectKind.JOURNAL_ARTICLE,
        )
        artifact, _ = ArtifactRepository(session).register(
            owner_id=user.id,
            project_id=project.id,
            stored=stored,
            original_name="paper.docx",
            media_type="application/octet-stream",
            role=ArtifactRole.MANUSCRIPT,
        )
        artifact_id = artifact.id

    with migrated_database.session() as session:
        persisted_artifact = session.get(Artifact, artifact_id)
        assert persisted_artifact is not None
        persisted_artifact.sha256 = "f" * 64
        with pytest.raises(ImmutableRecordError, match="immutable"):
            session.flush()
        session.rollback()

    with migrated_database.session() as session:
        persisted_artifact = session.get(Artifact, artifact_id)
        assert persisted_artifact is not None
        assert persisted_artifact.sha256 == stored.sha256
        assert artifact_store.read_bytes(stored.storage_key) == b"immutable"


def test_persisted_content_block_cannot_mutate_inside_version(
    migrated_database: Database,
) -> None:
    original_text = "境界は固定された線ではない。"
    with migrated_database.session() as session:
        user = UserRepository(session).create("研究者")
        project = ProjectRepository(session).create(
            owner_id=user.id,
            name="论文",
            kind=ProjectKind.JOURNAL_ARTICLE,
        )
        documents = DocumentRepository(session)
        document = documents.create(
            owner_id=user.id,
            project_id=project.id,
            title="论文",
            format=DocumentFormat.DOCX,
        )
        version = documents.append_version(
            owner_id=user.id,
            project_id=project.id,
            document_id=document.id,
            content_sha256=sha256("version"),
        )
        block = documents.add_blocks(
            owner_id=user.id,
            project_id=project.id,
            document_id=document.id,
            version_id=version.id,
            blocks=[
                NewContentBlock(
                    ordinal=0,
                    kind=BlockKind.PARAGRAPH,
                    text=original_text,
                    content_sha256=sha256(original_text),
                )
            ],
        )[0]
        block_id = block.id

    with migrated_database.session() as session:
        persisted_block = session.get(ContentBlock, block_id)
        assert persisted_block is not None
        persisted_block.text = "mutated"
        with pytest.raises(ImmutableRecordError, match="content blocks"):
            session.flush()
        session.rollback()

    with migrated_database.session() as session:
        persisted_block = session.get(ContentBlock, block_id)
        assert persisted_block is not None
        assert persisted_block.text == original_text


def test_database_composite_foreign_key_rejects_cross_project_version(
    migrated_database: Database, artifact_store: ArtifactStore
) -> None:
    stored = artifact_store.put_bytes(b"project B")

    with migrated_database.session() as session:
        user = UserRepository(session).create("研究者")
        projects = ProjectRepository(session)
        project_a = projects.create(owner_id=user.id, name="A", kind=ProjectKind.JOURNAL_ARTICLE)
        project_b = projects.create(owner_id=user.id, name="B", kind=ProjectKind.THESIS)
        artifact_b, _ = ArtifactRepository(session).register(
            owner_id=user.id,
            project_id=project_b.id,
            stored=stored,
            original_name="b.pdf",
            media_type="application/pdf",
            role=ArtifactRole.REFERENCE,
        )
        document_a = DocumentRepository(session).create(
            owner_id=user.id,
            project_id=project_a.id,
            title="A",
            format=DocumentFormat.DOCX,
        )
        invalid = DocumentVersion(
            project_id=project_a.id,
            document_id=document_a.id,
            version_number=1,
            artifact_id=artifact_b.id,
            content_sha256=artifact_b.sha256,
        )
        session.add(invalid)

        with pytest.raises(IntegrityError, match="FOREIGN KEY constraint failed"):
            session.flush()
        session.rollback()


def test_database_rejects_parent_version_from_another_document(
    migrated_database: Database,
) -> None:
    with migrated_database.session() as session:
        user = UserRepository(session).create("研究者")
        project = ProjectRepository(session).create(
            owner_id=user.id,
            name="论文",
            kind=ProjectKind.JOURNAL_ARTICLE,
        )
        documents = DocumentRepository(session)
        first_document = documents.create(
            owner_id=user.id,
            project_id=project.id,
            title="第一篇",
            format=DocumentFormat.DOCX,
        )
        second_document = documents.create(
            owner_id=user.id,
            project_id=project.id,
            title="第二篇",
            format=DocumentFormat.DOCX,
        )
        first_version = documents.append_version(
            owner_id=user.id,
            project_id=project.id,
            document_id=first_document.id,
            content_sha256=sha256("first"),
        )
        invalid = DocumentVersion(
            project_id=project.id,
            document_id=second_document.id,
            version_number=1,
            parent_version_id=first_version.id,
            content_sha256=sha256("second"),
        )
        session.add(invalid)

        with pytest.raises(IntegrityError, match="FOREIGN KEY constraint failed"):
            session.flush()
        session.rollback()
