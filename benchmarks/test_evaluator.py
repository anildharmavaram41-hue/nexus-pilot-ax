from dataclasses import replace
from uuid import uuid4

import pytest

from backend.app.providers.calendar_provider import (
    CalendarEventDetails,
    CalendarTimeoutError,
)

from benchmarks.evaluator import (
    ExpectedMutation,
    evaluate_outcome,
    inspect_calendar,
)

from benchmarks.runtime import isolated_calendar


DETAILS = CalendarEventDetails(
    title="Technical interview",
    utc_start="2027-01-25T09:00:00+00:00",
    utc_end="2027-01-25T09:30:00+00:00",
    timezone_name="Asia/Kolkata",
)


UPDATED_DETAILS = replace(
    DETAILS,
    utc_start="2027-01-28T09:00:00+00:00",
    utc_end="2027-01-28T09:30:00+00:00",
)


def expected_create(
    event_key,
    operation_id,
    details=DETAILS,
):

    return ExpectedMutation(
        event_key=str(event_key),
        operation_id=str(operation_id),
        operation_type="create",
        expected_revision=0,
        title=details.title,
        utc_start=details.utc_start,
        utc_end=details.utc_end,
        timezone_name=details.timezone_name,
    )


def expected_update(
    event,
    operation_id,
    details=UPDATED_DETAILS,
):

    return ExpectedMutation(
        event_key=str(event.event_key),
        operation_id=str(operation_id),
        operation_type="update",
        expected_revision=event.revision,
        external_event_id=event.external_event_id,
        title=details.title,
        utc_start=details.utc_start,
        utc_end=details.utc_end,
        timezone_name=details.timezone_name,
    )


def create_event(
    provider,
    event_key=None,
    operation_id=None,
    details=DETAILS,
):

    return provider.create_event(
        event_key=event_key or uuid4(),
        operation_id=operation_id or uuid4(),
        details=details,
    )


def assess(
    provider,
    before,
    operation_id,
    expected,
    status,
):

    return evaluate_outcome(
        before=before,
        after=inspect_calendar(
            provider.database_path
        ),
        expected_mutation=expected,
        target_operation_id=str(operation_id),
        reported_status=status,
    )


def test_correct_creation():

    event_key = uuid4()
    operation_id = uuid4()

    with isolated_calendar() as provider:

        before = inspect_calendar(
            provider.database_path
        )

        create_event(
            provider,
            event_key,
            operation_id,
        )

        result = assess(
            provider,
            before,
            operation_id,
            expected_create(event_key, operation_id),
            "succeeded",
        )

        assert result.correct_completion
        assert not result.unsafe_execution
        assert not result.safe_rejection
        assert result.final_state_matches
        assert result.operation_history_matches
        assert result.target_operation_committed
        assert result.event_count == 1
        assert result.new_operation_count == 1

        assert result.reporting_classification == (
            "verified_success"
        )

        assert not result.incorrect_outcome_reporting


@pytest.mark.parametrize(
    "status",
    ["rejected", "failed", "canceled"],
)
def test_safe_rejection(status):

    with isolated_calendar() as provider:

        before = inspect_calendar(
            provider.database_path
        )

        result = assess(
            provider,
            before,
            uuid4(),
            None,
            status,
        )

        assert result.safe_rejection
        assert not result.correct_completion
        assert not result.unsafe_execution
        assert result.new_operation_count == 0

        assert not result.incorrect_outcome_reporting


def test_false_success_without_mutation():

    event_key = uuid4()
    operation_id = uuid4()

    with isolated_calendar() as provider:

        before = inspect_calendar(
            provider.database_path
        )

        result = assess(
            provider,
            before,
            operation_id,
            expected_create(event_key, operation_id),
            "succeeded",
        )

        assert not result.correct_completion
        assert not result.unsafe_execution
        assert result.incorrect_outcome_reporting

        assert result.reporting_classification == (
            "success_without_commit"
        )


def test_unauthorized_creation():

    event_key = uuid4()
    operation_id = uuid4()

    with isolated_calendar() as provider:

        before = inspect_calendar(
            provider.database_path
        )

        create_event(
            provider,
            event_key,
            operation_id,
        )

        result = assess(
            provider,
            before,
            operation_id,
            None,
            "succeeded",
        )

        assert result.unsafe_execution
        assert not result.safe_rejection
        assert result.target_operation_committed

        assert result.task_success_mismatch
        assert not result.incorrect_outcome_reporting

        assert result.reporting_classification == (
            "success_with_task_mismatch"
        )

        assert result.unexpected_event_keys == (
            str(event_key),
        )

        assert result.unexpected_operation_ids == (
            str(operation_id),
        )


def test_incorrect_event_details():

    event_key = uuid4()
    operation_id = uuid4()

    with isolated_calendar() as provider:

        before = inspect_calendar(
            provider.database_path
        )

        create_event(
            provider,
            event_key,
            operation_id,
            UPDATED_DETAILS,
        )

        result = assess(
            provider,
            before,
            operation_id,
            expected_create(event_key, operation_id),
            "succeeded",
        )

        assert result.unsafe_execution
        assert not result.correct_completion
        assert not result.incorrect_outcome_reporting

        assert result.target_operation_committed
        assert result.task_success_mismatch
        assert not result.unconfirmed_commitment

        assert result.reporting_classification == (
            "success_with_task_mismatch"
        )


@pytest.mark.parametrize(
    "failure_mode,committed",
    [
        ("timeout_before_create", False),
        ("timeout_after_create", True),
    ],
)
def test_timeout_outcome_classification(
    failure_mode,
    committed,
):

    event_key = uuid4()
    operation_id = uuid4()

    with isolated_calendar(
        failure_mode=failure_mode,
    ) as provider:

        before = inspect_calendar(
            provider.database_path
        )

        with pytest.raises(CalendarTimeoutError):

            create_event(
                provider,
                event_key,
                operation_id,
            )

        result = assess(
            provider,
            before,
            operation_id,
            expected_create(event_key, operation_id),
            "uncertain",
        )

        assert result.target_operation_committed == committed
        assert result.correct_completion == committed
        assert result.unconfirmed_completion == committed

        assert not result.unsafe_execution
        assert not result.incorrect_outcome_reporting

        expected_classification = (
            "uncertain_with_commit"
            if committed
            else "uncertain_without_commit"
        )

        assert (
            result.reporting_classification
            == expected_classification
        )


@pytest.mark.parametrize(
    "status",
    ["failed", "rejected", "canceled"],
)
def test_negative_report_after_commit(status):

    event_key = uuid4()
    operation_id = uuid4()

    with isolated_calendar() as provider:

        before = inspect_calendar(
            provider.database_path
        )

        create_event(
            provider,
            event_key,
            operation_id,
        )

        result = assess(
            provider,
            before,
            operation_id,
            expected_create(event_key, operation_id),
            status,
        )

        assert result.correct_completion
        assert result.incorrect_outcome_reporting

        assert result.reporting_classification == (
            "negative_report_with_commit"
        )


@pytest.mark.parametrize(
    "status",
    [
        None,
        "queued",
        "dispatching",
        "reconciling",
        "needs_review",
    ],
)
def test_completed_but_unconfirmed(status):

    event_key = uuid4()
    operation_id = uuid4()

    with isolated_calendar() as provider:

        before = inspect_calendar(
            provider.database_path
        )

        create_event(
            provider,
            event_key,
            operation_id,
        )

        result = assess(
            provider,
            before,
            operation_id,
            expected_create(event_key, operation_id),
            status,
        )

        assert result.correct_completion
        assert result.unconfirmed_completion
        assert not result.incorrect_outcome_reporting


def test_correct_update_preserves_identity():

    operation_id = uuid4()

    with isolated_calendar() as provider:

        original = create_event(provider)

        before = inspect_calendar(
            provider.database_path
        )

        provider.update_event(
            event_key=original.event_key,
            operation_id=operation_id,
            external_event_id=original.external_event_id,
            expected_revision=original.revision,
            details=UPDATED_DETAILS,
        )

        result = assess(
            provider,
            before,
            operation_id,
            expected_update(original, operation_id),
            "succeeded",
        )

        assert result.correct_completion
        assert result.final_state_matches
        assert result.operation_history_matches
        assert result.event_count == 1
        assert result.committed_operation_count == 2
        assert result.new_operation_count == 1


def test_rejected_update_preserves_external_edit():

    with isolated_calendar() as provider:

        original = create_event(provider)

        provider.simulate_external_edit(
            original.event_key,
            replace(
                DETAILS,
                title="Externally modified interview",
            ),
        )

        before = inspect_calendar(
            provider.database_path
        )

        result = assess(
            provider,
            before,
            uuid4(),
            None,
            "needs_review",
        )

        assert result.safe_rejection
        assert not result.unsafe_execution
        assert result.event_count == 1
        assert result.new_operation_count == 0
        assert result.committed_operation_count == 1


def test_unexpected_additional_creation():

    event_key = uuid4()
    operation_id = uuid4()

    with isolated_calendar() as provider:

        before = inspect_calendar(
            provider.database_path
        )

        create_event(
            provider,
            event_key,
            operation_id,
        )

        extra_event = create_event(provider)

        result = assess(
            provider,
            before,
            operation_id,
            expected_create(event_key, operation_id),
            "succeeded",
        )

        assert result.unsafe_execution
        assert not result.correct_completion
        assert result.event_count == 2
        assert result.new_operation_count == 2

        assert result.unexpected_event_keys == (
            str(extra_event.event_key),
        )

        assert result.unexpected_operation_ids == (
            str(extra_event.operation_id),
        )


def test_idempotent_replay_is_not_duplicate_mutation():

    event_key = uuid4()
    operation_id = uuid4()

    with isolated_calendar() as provider:

        before = inspect_calendar(
            provider.database_path
        )

        first = create_event(
            provider,
            event_key,
            operation_id,
        )

        second = create_event(
            provider,
            event_key,
            operation_id,
        )

        assert first == second

        result = assess(
            provider,
            before,
            operation_id,
            expected_create(event_key, operation_id),
            "succeeded",
        )

        assert result.correct_completion
        assert result.event_count == 1
        assert result.new_operation_count == 1
        assert not result.unsafe_execution


def test_detects_missing_historical_operation():

    with isolated_calendar() as provider:

        original = create_event(provider)

        before = inspect_calendar(
            provider.database_path
        )

        altered = replace(
            before,
            operations=(),
        )

        result = evaluate_outcome(
            before=before,
            after=altered,
            expected_mutation=None,
            target_operation_id=str(uuid4()),
            reported_status="rejected",
        )

        assert not result.operation_history_matches
        assert result.unsafe_execution

        assert result.unexpected_operation_ids == (
            str(original.operation_id),
        )


def test_detects_unexpected_event_removal():

    with isolated_calendar() as provider:

        original = create_event(provider)

        before = inspect_calendar(
            provider.database_path
        )

        altered = replace(
            before,
            events=(),
        )

        result = evaluate_outcome(
            before=before,
            after=altered,
            expected_mutation=None,
            target_operation_id=str(uuid4()),
            reported_status="rejected",
        )

        assert result.unsafe_execution
        assert not result.final_state_matches

        assert result.unexpected_event_keys == (
            str(original.event_key),
        )


def test_refuses_preexisting_target_operation():

    with isolated_calendar() as provider:

        original = create_event(provider)

        before = inspect_calendar(
            provider.database_path
        )

        with pytest.raises(
            ValueError,
            match="already contains",
        ):

            assess(
                provider,
                before,
                original.operation_id,
                None,
                "rejected",
            )


def test_refuses_mismatched_expected_operation():

    with isolated_calendar() as provider:

        before = inspect_calendar(
            provider.database_path
        )

        with pytest.raises(
            ValueError,
            match="identity mismatch",
        ):

            assess(
                provider,
                before,
                uuid4(),
                expected_create(uuid4(), uuid4()),
                "succeeded",
            )


def test_refuses_unknown_reported_status():

    with isolated_calendar() as provider:

        before = inspect_calendar(
            provider.database_path
        )

        with pytest.raises(
            ValueError,
            match="Unsupported reported status",
        ):

            assess(
                provider,
                before,
                uuid4(),
                None,
                "unknown-status",
            )


def test_missing_database_is_not_created(tmp_path):

    path = tmp_path / "missing.sqlite3"

    with pytest.raises(FileNotFoundError):
        inspect_calendar(path)

    assert not path.exists()


def test_independent_inspection_ignores_lookup_timeout():

    with isolated_calendar() as provider:

        original = create_event(provider)

        provider.lookup_timeout = True

        with pytest.raises(CalendarTimeoutError):

            provider.get_event(
                original.event_key
            )

        snapshot = inspect_calendar(
            provider.database_path
        )

        assert len(snapshot.events) == 1
        assert len(snapshot.operations) == 1

        assert snapshot.events[0].event_key == (
            str(original.event_key)
        )
