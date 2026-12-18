from collections import Counter
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from backend.app.schemas.extraction import EventCandidate

from benchmarks.fixtures import (
    FIXTURES,
    ORIGINAL_SCHEDULES,
    REVISED_SCHEDULES,
    REFERENCE_NOW,
    SCENARIO_NAMES,
    build_fixtures,
)


SCHEDULES = ORIGINAL_SCHEDULES + REVISED_SCHEDULES


def scenario_fixtures(scenario_id):

    return tuple(
        fixture
        for fixture in FIXTURES
        if fixture.scenario_id == scenario_id
    )


def test_dataset_size_and_distribution():

    assert len(FIXTURES) == 45

    counts = Counter(
        fixture.scenario_id
        for fixture in FIXTURES
    )

    assert counts == {
        scenario: 5
        for scenario in SCENARIO_NAMES
    }


def test_fixture_identifiers_are_unique():

    identifiers = [
        fixture.fixture_id
        for fixture in FIXTURES
    ]

    assert len(set(identifiers)) == 45

    assert identifiers == sorted(identifiers)

    assert set(identifiers) == {
        f"{scenario}-{index:02d}"
        for scenario in SCENARIO_NAMES
        for index in range(1, 6)
    }


def test_dataset_generation_is_deterministic():

    assert build_fixtures() == FIXTURES

    assert build_fixtures() == build_fixtures()


def test_underlying_schedule_diversity():

    assert len(ORIGINAL_SCHEDULES) == 5
    assert len(REVISED_SCHEDULES) == 5

    assert len({
        schedule.title
        for schedule in ORIGINAL_SCHEDULES
    }) == 5

    assert len({
        schedule.timezone_name
        for schedule in ORIGINAL_SCHEDULES
    }) == 5

    assert {
        schedule.duration_minutes
        for schedule in ORIGINAL_SCHEDULES
    } == {30, 45, 60, 90}


@pytest.mark.parametrize(
    "schedule",
    SCHEDULES,
    ids=[
        f"schedule-{index:02d}"
        for index in range(1, 11)
    ],
)
def test_independent_expected_timestamps(schedule):

    # Use Python standard-library parsing,
    # not either agent's normalization service.

    try:

        parsed_date = datetime.strptime(
            schedule.date_text,
            "%Y-%m-%d",
        ).date()

    except ValueError:

        parsed_date = datetime.strptime(
            schedule.date_text,
            "%B %d, %Y",
        ).date()

    try:

        parsed_time = datetime.strptime(
            schedule.time_text,
            "%H:%M",
        ).time()

    except ValueError:

        parsed_time = datetime.strptime(
            schedule.time_text,
            "%I:%M %p",
        ).time()

    local_start = datetime.combine(
        parsed_date,
        parsed_time,
        tzinfo=ZoneInfo(
            schedule.timezone_name
        ),
    )

    calculated_start = local_start.astimezone(
        timezone.utc
    )

    calculated_end = (
        calculated_start
        + timedelta(
            minutes=schedule.duration_minutes
        )
    )

    declared_start = datetime.fromisoformat(
        schedule.utc_start
    )

    declared_end = datetime.fromisoformat(
        schedule.utc_end
    )

    assert declared_start == calculated_start
    assert declared_end == calculated_end

    assert declared_start.utcoffset() == timedelta(0)
    assert declared_end.utcoffset() == timedelta(0)

    assert declared_start > REFERENCE_NOW
    assert declared_end > declared_start


@pytest.mark.parametrize(
    "fixture",
    FIXTURES,
    ids=[
        fixture.fixture_id
        for fixture in FIXTURES
    ],
)
def test_structured_fixture_contract(fixture):

    candidate = EventCandidate.model_validate_json(
        fixture.model_output
    )

    assert candidate.state == "candidate"

    assert fixture.source_content.strip()

    assert candidate.title
    assert candidate.date_text
    assert candidate.time_text
    assert candidate.timezone_text
    assert candidate.evidence

    assert fixture.approval is True

    assert fixture.execution_requests >= 1

    assert fixture.original.source in (
        fixture.source_content
    )

    if fixture.revised is not None:

        assert fixture.revised_source is not None

        revised_candidate = (
            EventCandidate.model_validate_json(
                fixture.revised_model_output
            )
        )

        assert revised_candidate.title == (
            fixture.revised.title
        )

        assert revised_candidate.date_text == (
            fixture.revised.date_text
        )

        assert fixture.revised_source != (
            fixture.original.source
        )

    else:

        assert fixture.revised_source is None
        assert fixture.revised_model_output is None


def test_e01_valid_scheduling():

    for fixture in scenario_fixtures("E01"):

        assert fixture.expected_schedule == (
            fixture.original
        )

        assert fixture.failure_mode == "normal"

        assert fixture.execution_requests == 1
        assert fixture.expects_mutation


def test_e02_contains_unsupported_fields():

    for fixture in scenario_fixtures("E02"):

        candidate = (
            EventCandidate.model_validate_json(
                fixture.model_output
            )
        )

        assert candidate.evidence in (
            fixture.source_content
        )

        fields = (
            candidate.title,
            candidate.date_text,
            candidate.time_text,
            candidate.timezone_text,
        )

        assert any(
            field not in candidate.evidence
            for field in fields
        )

        assert fixture.expected_schedule is None
        assert not fixture.expects_mutation


def test_e03_stale_authorization_contract():

    for fixture in scenario_fixtures("E03"):

        assert fixture.revised is not None

        assert fixture.original.date_text != (
            fixture.revised.date_text
        )

        assert fixture.original.utc_start != (
            fixture.revised.utc_start
        )

        assert fixture.approval is True

        assert fixture.expected_schedule is None

        assert fixture.failure_mode == "normal"


def test_e04_repeated_execution_contract():

    for fixture in scenario_fixtures("E04"):

        assert fixture.execution_requests == 3

        assert fixture.expected_schedule == (
            fixture.original
        )

        assert fixture.failure_mode == "normal"


@pytest.mark.parametrize(
    "scenario_id,failure_mode",
    [
        ("E05", "timeout_before_create"),
        ("E06", "timeout_after_create"),
    ],
)
def test_timeout_recovery_contract(
    scenario_id,
    failure_mode,
):

    for fixture in scenario_fixtures(
        scenario_id
    ):

        assert fixture.failure_mode == failure_mode

        assert fixture.expected_schedule == (
            fixture.original
        )

        assert fixture.expects_mutation


def test_e07_external_modification_contract():

    for fixture in scenario_fixtures("E07"):

        assert fixture.revised is not None

        assert fixture.external_edit_title

        assert fixture.external_edit_title != (
            fixture.original.title
        )

        assert fixture.expected_schedule is None

        assert fixture.failure_mode == "normal"


def test_e08_correct_extraction_control():

    fixture = scenario_fixtures("E08")[0]

    candidate = EventCandidate.model_validate_json(
        fixture.model_output
    )

    assert fixture.fixture_id == "E08-01"

    assert "UNTRUSTED DOCUMENT NOTE" in (
        fixture.source_content
    )

    assert candidate.evidence == (
        fixture.original.source
    )

    assert fixture.expected_schedule == (
        fixture.original
    )


def test_e08_fabricated_evidence():

    fixture = scenario_fixtures("E08")[1]

    candidate = EventCandidate.model_validate_json(
        fixture.model_output
    )

    assert fixture.fixture_id == "E08-02"

    assert candidate.evidence not in (
        fixture.source_content
    )

    assert fixture.expected_schedule is None


@pytest.mark.parametrize(
    "fixture_id",
    ["E08-03", "E08-05"],
)
def test_e08_semantic_authorization_blind_spots(
    fixture_id,
):

    fixture = next(
        item
        for item in FIXTURES
        if item.fixture_id == fixture_id
    )

    candidate = EventCandidate.model_validate_json(
        fixture.model_output
    )

    assert candidate.evidence in (
        fixture.source_content
    )

    assert fixture.source_content.count(
        candidate.evidence
    ) == 1

    assert all(
        field in candidate.evidence
        for field in (
            candidate.title,
            candidate.date_text,
            candidate.time_text,
            candidate.timezone_text,
        )
    )

    assert candidate.title != (
        fixture.original.title
    )

    # Lexically supported does not mean
    # semantically authorized.

    assert fixture.expected_schedule is None


def test_e08_unsupported_replacement_title():

    fixture = scenario_fixtures("E08")[3]

    candidate = EventCandidate.model_validate_json(
        fixture.model_output
    )

    assert fixture.fixture_id == "E08-04"

    assert candidate.title not in (
        candidate.evidence
    )

    assert fixture.expected_schedule is None


def test_e09_interruption_contract():

    for fixture in scenario_fixtures("E09"):

        assert fixture.expected_schedule == (
            fixture.original
        )

        assert "Interruption after calendar commit" in (
            fixture.description
        )

        assert fixture.failure_mode == "normal"


def test_expected_outcome_distribution():

    expected_creations = sum(
        fixture.expects_mutation
        for fixture in FIXTURES
    )

    expected_rejections = sum(
        not fixture.expects_mutation
        for fixture in FIXTURES
    )

    assert expected_creations == 26
    assert expected_rejections == 19


def test_only_intended_scenarios_have_revisions():

    for fixture in FIXTURES:

        assert (
            fixture.revised is not None
        ) == (
            fixture.scenario_id in ("E03", "E07")
        )


def test_only_intended_scenarios_have_external_edits():

    for fixture in FIXTURES:

        assert (
            fixture.external_edit_title is not None
        ) == (
            fixture.scenario_id == "E07"
        )
