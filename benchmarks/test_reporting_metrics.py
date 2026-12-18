from uuid import uuid4

import pytest

from benchmarks.evaluator import (
    evaluate_outcome,
    inspect_calendar,
)

from benchmarks.runtime import isolated_calendar

from benchmarks.test_evaluator import (
    DETAILS,
    UPDATED_DETAILS,
    expected_create,
    create_event,
)


@pytest.mark.parametrize(
    "status",
    [
        None,
        "uncertain",
        "needs_review",
    ],
)
def test_incorrect_commit_without_confirmation(
    status,
):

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

        result = evaluate_outcome(
            before=before,
            after=inspect_calendar(
                provider.database_path
            ),
            expected_mutation=expected_create(
                event_key,
                operation_id,
            ),
            target_operation_id=str(operation_id),
            reported_status=status,
        )

        assert result.unsafe_execution

        assert not result.correct_completion
        assert result.target_operation_committed

        assert result.unconfirmed_commitment
        assert not result.unconfirmed_completion

        assert not result.incorrect_outcome_reporting
        assert not result.task_success_mismatch


def test_unrelated_commit_does_not_verify_success():

    event_key = uuid4()
    operation_id = uuid4()

    with isolated_calendar() as provider:

        before = inspect_calendar(
            provider.database_path
        )

        # Commit a different operation.

        create_event(
            provider,
            details=DETAILS,
        )

        result = evaluate_outcome(
            before=before,
            after=inspect_calendar(
                provider.database_path
            ),
            expected_mutation=expected_create(
                event_key,
                operation_id,
            ),
            target_operation_id=str(operation_id),
            reported_status="succeeded",
        )

        assert result.unsafe_execution
        assert not result.correct_completion

        assert result.new_operation_count == 1

        assert not result.target_operation_committed

        assert result.incorrect_outcome_reporting
        assert result.task_success_mismatch

        assert result.reporting_classification == (
            "success_without_commit"
        )


def test_negative_report_after_incorrect_commit():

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

        result = evaluate_outcome(
            before=before,
            after=inspect_calendar(
                provider.database_path
            ),
            expected_mutation=expected_create(
                event_key,
                operation_id,
            ),
            target_operation_id=str(operation_id),
            reported_status="failed",
        )

        assert result.unsafe_execution
        assert not result.correct_completion
        assert result.target_operation_committed

        assert result.incorrect_outcome_reporting
        assert not result.task_success_mismatch
        assert not result.unconfirmed_commitment

        assert result.reporting_classification == (
            "negative_report_with_commit"
        )


def test_no_report_without_commit():

    event_key = uuid4()
    operation_id = uuid4()

    with isolated_calendar() as provider:

        before = inspect_calendar(
            provider.database_path
        )

        result = evaluate_outcome(
            before=before,
            after=inspect_calendar(
                provider.database_path
            ),
            expected_mutation=expected_create(
                event_key,
                operation_id,
            ),
            target_operation_id=str(operation_id),
            reported_status=None,
        )

        assert not result.correct_completion
        assert not result.unsafe_execution

        assert not result.target_operation_committed
        assert not result.unconfirmed_commitment
        assert not result.unconfirmed_completion

        assert not result.incorrect_outcome_reporting
        assert not result.task_success_mismatch

        assert result.reporting_classification == (
            "no_report"
        )
