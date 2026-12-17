from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from backend.app.providers.calendar_provider import (
    CalendarEventDetails,
)

from benchmarks import runtime


def mock_connection(
    database=runtime.BENCHMARK_DATABASE,
    username=runtime.BENCHMARK_ROLE,
    session_user=runtime.BENCHMARK_ROLE,
    privileges=(False, False, False, False, False),
    development_membership=False,
    revision=runtime.EXPECTED_SCHEMA_REVISION,
):
    connection = MagicMock()

    identity_result = MagicMock()
    identity_result.one.return_value = (
        database,
        username,
        session_user,
    )

    privilege_result = MagicMock()
    privilege_result.one.return_value = privileges

    membership_result = MagicMock()
    membership_result.scalar_one.return_value = (
        development_membership
    )

    revision_result = MagicMock()
    revision_result.scalar_one.return_value = revision

    connection.execute.side_effect = [
        identity_result,
        privilege_result,
        membership_result,
        revision_result,
    ]

    return connection


def test_accepts_verified_benchmark_connection():
    connection = mock_connection()

    runtime.verify_database_identity(connection)

    assert connection.execute.call_count == 4


@pytest.mark.parametrize(
    "override",
    [
        {"database": "nexuspilot"},
        {"username": "nexuspilot_app"},
        {"session_user": "postgres"},
    ],
)
def test_rejects_incorrect_database_identity(
    override,
):
    connection = mock_connection(**override)

    with pytest.raises(
        runtime.BenchmarkIsolationError,
        match="Unexpected database or role",
    ):
        runtime.verify_database_identity(connection)

    assert connection.execute.call_count == 1


@pytest.mark.parametrize(
    "privilege_index",
    range(5),
    ids=[
        "superuser",
        "create-database",
        "create-role",
        "replication",
        "bypass-row-security",
    ],
)
def test_rejects_excessive_role_privileges(
    privilege_index,
):
    privileges = [False] * 5
    privileges[privilege_index] = True

    connection = mock_connection(
        privileges=tuple(privileges),
    )

    with pytest.raises(
        runtime.BenchmarkIsolationError,
        match="excessive privileges",
    ):
        runtime.verify_database_identity(connection)

    assert connection.execute.call_count == 2


def test_rejects_development_role_membership():
    connection = mock_connection(
        development_membership=True,
    )

    with pytest.raises(
        runtime.BenchmarkIsolationError,
        match="belongs to the development role",
    ):
        runtime.verify_database_identity(connection)

    assert connection.execute.call_count == 3


def test_rejects_unexpected_schema_revision():
    connection = mock_connection(
        revision="unexpected-revision",
    )

    with pytest.raises(
        runtime.BenchmarkIsolationError,
        match="Unexpected benchmark schema revision",
    ):
        runtime.verify_database_identity(connection)


@pytest.mark.parametrize(
    "password",
    ["", "   "],
)
def test_refuses_missing_benchmark_credentials(
    password,
    monkeypatch,
):
    create_engine = MagicMock()

    monkeypatch.setattr(
        runtime,
        "create_engine",
        create_engine,
    )

    with pytest.raises(
        runtime.BenchmarkIsolationError,
        match="Explicit benchmark credentials",
    ):
        with runtime.open_benchmark_database(password):
            pytest.fail(
                "Unsafe database access was permitted."
            )

    create_engine.assert_not_called()


def test_disposes_engine_when_verification_fails(
    monkeypatch,
):
    engine = MagicMock()

    create_engine = MagicMock(
        return_value=engine,
    )

    monkeypatch.setattr(
        runtime,
        "create_engine",
        create_engine,
    )

    verify_identity = MagicMock(
        side_effect=runtime.BenchmarkIsolationError(
            "Incorrect database identity."
        ),
    )

    monkeypatch.setattr(
        runtime,
        "verify_database_identity",
        verify_identity,
    )

    with pytest.raises(
        runtime.BenchmarkIsolationError,
    ):
        with runtime.open_benchmark_database(
            "synthetic-test-password",
        ):
            pytest.fail(
                "Unverified session factory was exposed."
            )

    engine.dispose.assert_called_once()

    url = create_engine.call_args.args[0]

    assert url.database == runtime.BENCHMARK_DATABASE
    assert url.username == runtime.BENCHMARK_ROLE
    assert url.host == "127.0.0.1"
    assert url.port == 5432


def test_calendar_mutations_remain_isolated():
    event_key = uuid4()
    operation_id = uuid4()

    details = CalendarEventDetails(
        title="Benchmark isolation test",
        utc_start="2027-01-25T09:00:00+00:00",
        utc_end="2027-01-25T09:30:00+00:00",
        timezone_name="Asia/Kolkata",
    )

    with runtime.isolated_calendar() as first:
        with runtime.isolated_calendar() as second:

            first_path = first.database_path
            second_path = second.database_path

            assert first_path != second_path

            assert first.count_events() == 0
            assert second.count_events() == 0

            created = first.create_event(
                event_key=event_key,
                operation_id=operation_id,
                details=details,
            )

            assert created.event_key == event_key

            assert first.count_events() == 1
            assert second.count_events() == 0

            assert first.get_event(event_key) is not None
            assert second.get_event(event_key) is None

    assert not first_path.exists()
    assert not second_path.exists()


def test_calendar_cleanup_after_exception():
    calendar_path = None

    with pytest.raises(
        RuntimeError,
        match="Synthetic trial failure",
    ):
        with runtime.isolated_calendar() as provider:

            calendar_path = provider.database_path

            assert calendar_path.exists()

            raise RuntimeError(
                "Synthetic trial failure"
            )

    assert calendar_path is not None
    assert not calendar_path.exists()
