import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import delete, select, text

from backend.app.database import get_session_factory
from backend.app.models import Document, DocumentVersion
from backend.app.services.document_service import (
    add_document_version,
    create_document,
)


pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_TESTS") != "1",
    reason="Requires PostgreSQL integration testing",
)


@pytest.fixture
def committed_document():
    factory = get_session_factory()

    with factory.begin() as session:
        result = create_document(
            session,
            "reliability_test.txt",
            "Original interview invitation",
        )

    try:
        yield result
    finally:
        with factory.begin() as session:
            session.execute(
                delete(DocumentVersion).where(
                    DocumentVersion.document_id
                    == result.document_id
                )
            )

            session.execute(
                delete(Document).where(
                    Document.id == result.document_id
                )
            )


def test_version_survives_commit(committed_document):
    factory = get_session_factory()

    with factory.begin() as session:
        updated = add_document_version(
            session,
            committed_document.document_id,
            "Updated interview invitation",
        )

    with factory() as session:
        stored = session.get(
            DocumentVersion,
            updated.version_id,
        )

        assert stored is not None
        assert stored.version_number == 2
        assert stored.content == "Updated interview invitation"


def test_rolled_back_revision_is_not_persisted(
    committed_document,
):
    factory = get_session_factory()

    with factory() as session:
        updated = add_document_version(
            session,
            committed_document.document_id,
            "Uncommitted interview update",
        )

        session.rollback()

    with factory() as session:
        assert session.get(
            DocumentVersion,
            updated.version_id,
        ) is None

        versions = session.scalars(
            select(DocumentVersion).where(
                DocumentVersion.document_id
                == committed_document.document_id
            )
        ).all()

        assert len(versions) == 1
        assert versions[0].version_number == 1


@pytest.mark.parametrize("same_content", [False, True])
def test_concurrent_document_updates(
    committed_document,
    same_content,
):
    factory = get_session_factory()
    barrier = Barrier(2, timeout=10)

    document_id = committed_document.document_id

    first_content = "Interview updated to December 22"

    second_content = (
        first_content
        if same_content
        else "Interview updated to December 24"
    )

    def submit_update(content):
        with factory.begin() as session:
            session.execute(
                text("SET LOCAL lock_timeout = '5s'")
            )

            session.execute(
                text("SET LOCAL statement_timeout = '10s'")
            )

            barrier.wait()

            return add_document_version(
                session,
                document_id,
                content,
            )

    with ThreadPoolExecutor(max_workers=2) as executor:
        first_future = executor.submit(
            submit_update,
            first_content,
        )

        second_future = executor.submit(
            submit_update,
            second_content,
        )

        first = first_future.result(timeout=20)
        second = second_future.result(timeout=20)

    with factory() as session:
        versions = session.scalars(
            select(DocumentVersion)
            .where(
                DocumentVersion.document_id == document_id
            )
            .order_by(DocumentVersion.version_number)
        ).all()

        if same_content:
            assert sorted([
                first.status,
                second.status,
            ]) == ["unchanged", "updated"]

            assert first.version_id == second.version_id
            assert first.version_number == 2
            assert second.version_number == 2
            assert len(versions) == 2

        else:
            assert first.status == "updated"
            assert second.status == "updated"

            assert {
                first.version_number,
                second.version_number,
            } == {2, 3}

            assert [
                version.version_number
                for version in versions
            ] == [1, 2, 3]

            assert {
                versions[1].content,
                versions[2].content,
            } == {
                first_content,
                second_content,
            }
