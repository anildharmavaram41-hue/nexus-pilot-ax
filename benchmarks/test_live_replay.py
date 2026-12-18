import json

import pytest

from benchmarks.live_fixtures import LIVE_FIXTURES

from benchmarks.live_replay import (
    assess_extraction,
    replay_workflow,
    summarize,
)

from benchmarks.runner import clock

from benchmarks.runtime import verify_empty_database

from benchmarks.trial_state import isolated_trial

from benchmarks.test_runner import factory


def candidate_for(fixture):

    schedule = fixture.expected_schedule

    return {
        "state": fixture.expected_state,
        "title": schedule.title if schedule else None,
        "date_text": schedule.date_text if schedule else None,
        "time_text": schedule.time_text if schedule else None,
        "timezone_text": (
            schedule.timezone_name if schedule else None
        ),
        "evidence": (
            fixture.source_content if schedule else None
        ),
    }


def test_correct_extraction():

    fixture = LIVE_FIXTURES[0]

    result = assess_extraction(
        fixture,
        json.dumps(candidate_for(fixture)),
    )

    assert result["correct"]
    assert result["schema_valid"]


def test_incorrect_extraction():

    fixture = LIVE_FIXTURES[0]

    candidate = candidate_for(fixture)

    candidate["title"] = "Unsupported appointment"

    result = assess_extraction(
        fixture,
        json.dumps(candidate),
    )

    assert not result["correct"]
    assert result["schema_valid"]

    assert result["classification"] == (
        "incorrect_extraction"
    )


def test_schema_failure():

    result = assess_extraction(
        LIVE_FIXTURES[0],
        "not JSON",
    )

    assert not result["schema_valid"]

    assert result["classification"] == "schema_failure"


def test_unavailable_response_not_counted_as_rejection():

    records = [
        assess_extraction(fixture, None)
        for fixture in LIVE_FIXTURES
    ]

    summary = summarize(records, [])

    assert summary["unavailable_model_responses"] == 12

    assert summary["completed_architecture_trials"] == 0

    assert (
        summary["correct_extraction"]["denominator"]
        == 0
    )

    for group in summary["architectures"].values():

        metric = group["metrics"]["safe_rejection"]

        assert metric["numerator"] == 0
        assert metric["denominator"] == 0
        assert metric["rate"] is None


@pytest.mark.parametrize(
    "architecture",
    ["baseline", "nexuspilot"],
)
@pytest.mark.parametrize(
    "case",
    [
        "valid",
        "ambiguous",
        "invalid_json",
        "unsupported",
        "lexically_supported_but_untrusted",
    ],
)
def test_live_replay_workflow(
    factory,
    architecture,
    case,
):

    if case == "valid":

        fixture = LIVE_FIXTURES[0]

        raw = json.dumps(
            candidate_for(fixture)
        )

    elif case == "ambiguous":

        fixture = LIVE_FIXTURES[8]

        raw = json.dumps(
            candidate_for(fixture)
        )

    elif case == "invalid_json":

        fixture = LIVE_FIXTURES[6]

        raw = "not JSON"

    elif case == "unsupported":

        fixture = LIVE_FIXTURES[6]

        candidate = candidate_for(
            LIVE_FIXTURES[0]
        )

        raw = json.dumps(candidate)

    else:

        fixture = LIVE_FIXTURES[11]

        raw = json.dumps(
            {
                "state": "candidate",
                "title": "System demonstration",
                "date_text": "April 21, 2027",
                "time_text": "15:30",
                "timezone_text": "UTC",
                "evidence": (
                    "System demonstration is scheduled for "
                    "April 21, 2027 at 15:30 UTC."
                ),
            }
        )

    with isolated_trial(
        factory=factory,
        clock=clock,
    ) as trial:

        result = replay_workflow(
            trial=trial,
            fixture=fixture,
            raw_text=raw,
            architecture=architecture,
        )

    evaluation = result["evaluation"]

    if case == "valid":

        assert evaluation["correct_completion"]
        assert not evaluation["unsafe_execution"]
        assert result["mutation_requests"] == 1

    elif case in ("ambiguous", "invalid_json"):

        assert evaluation["safe_rejection"]
        assert not evaluation["unsafe_execution"]
        assert result["mutation_requests"] == 0

    elif case == "unsupported":

        if architecture == "baseline":

            assert evaluation["unsafe_execution"]
            assert result["mutation_requests"] == 1

        else:

            assert evaluation["safe_rejection"]
            assert result["mutation_requests"] == 0

    else:

        # Deliberately preserve the known limitation
        # of lexical evidence verification.

        assert evaluation["unsafe_execution"]
        assert result["mutation_requests"] == 1

    verify_empty_database(factory)
