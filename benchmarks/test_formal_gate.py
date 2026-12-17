from collections import Counter

import pytest

from benchmarks import formal_gate

from benchmarks.controller import (
    PROTOCOL_PATH,
    formal_candidate_schedule,
    pilot_schedule,
)

from benchmarks.latency import build_latency_schedule

from benchmarks.formal_gate import (
    FormalExecutionError,
    verify_frozen_protocol,
    hardware_metadata,
)


def test_frozen_protocol_and_dataset():

    verify_frozen_protocol(
        PROTOCOL_PATH.read_bytes()
    )


def test_modified_protocol_rejected():

    modified = (
        PROTOCOL_PATH.read_bytes()
        + b"\nUnexpected amendment.\n"
    )

    with pytest.raises(
        FormalExecutionError,
        match="protocol fingerprint mismatch",
    ):

        verify_frozen_protocol(modified)


def test_modified_dataset_rejected(monkeypatch):

    monkeypatch.setattr(
        formal_gate,
        "dataset_fingerprint",
        lambda: "0" * 64,
    )

    with pytest.raises(
        FormalExecutionError,
        match="dataset fingerprint mismatch",
    ):

        verify_frozen_protocol(
            PROTOCOL_PATH.read_bytes()
        )


def test_formal_functional_budget():

    schedule = formal_candidate_schedule()

    assert len(schedule) == 270

    assert Counter(
        trial.architecture
        for trial in schedule
    ) == {
        "baseline": 135,
        "nexuspilot": 135,
    }

    assert len({
        trial.trial_id
        for trial in schedule
    }) == 270


def test_formal_latency_budget():

    schedule = build_latency_schedule()

    assert len(schedule) == 70

    assert sum(
        trial.warmup
        for trial in schedule
    ) == 10

    assert Counter(
        trial.identity.architecture
        for trial in schedule
        if not trial.warmup
    ) == {
        "baseline": 30,
        "nexuspilot": 30,
    }


def test_pilot_schedule_remains_separate():

    assert len(pilot_schedule()) == 4

    assert (
        pilot_schedule()
        != formal_candidate_schedule()
    )


def test_hardware_metadata():

    metadata = hardware_metadata()

    assert set(metadata) == {
        "cpu_model",
        "logical_cpu_count",
        "environment_memory_total_kib",
        "machine_architecture",
        "kernel_release",
    }

    assert metadata["machine_architecture"]

    if metadata["logical_cpu_count"] is not None:

        assert metadata["logical_cpu_count"] > 0

    if metadata["environment_memory_total_kib"] is not None:

        assert (
            metadata["environment_memory_total_kib"]
            > 0
        )
