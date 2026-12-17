import json

from dataclasses import asdict, replace
from types import SimpleNamespace

import pytest

from benchmarks.fixtures import FIXTURES

from benchmarks.journal_reader import (
    inspect_journal,
)

from benchmarks.result_store import (
    ResultJournal,
    ResultStoreError,
    TrialIdentity,
    dataset_fingerprint,
)

from benchmarks.runner import run_baseline

from benchmarks.runtime import isolated_calendar


BENCHMARK_COMMIT = (
    "cf54402b49f84eaa02d0ac141470b4e089bb020b"
)


@pytest.fixture
def journal(tmp_path):

    return ResultJournal(
        root=tmp_path,
        protocol_version="0.1",
        benchmark_commit=BENCHMARK_COMMIT,
        planned_trials=1,
        run_type="pilot",
    )


@pytest.fixture
def identity():

    return TrialIdentity(
        fixture_id="E01-01",
        architecture="baseline",
        repetition=1,
    )


@pytest.fixture
def result():

    fixture = next(
        item
        for item in FIXTURES
        if item.fixture_id == "E01-01"
    )

    with isolated_calendar() as provider:

        trial = SimpleNamespace(
            provider=provider,
        )

        return run_baseline(
            trial,
            fixture,
        )


def finish_journal(
    journal,
    identity,
    result,
):

    journal.start_trial(identity)

    journal.complete_trial(
        identity,
        result,
    )

    journal.close()


def test_completed_result_roundtrip(
    journal,
    identity,
    result,
):

    finish_journal(
        journal,
        identity,
        result,
    )

    inspection = inspect_journal(
        journal.directory
    )

    assert inspection.complete
    assert inspection.closed

    assert inspection.completed_trials == (
        identity.trial_id,
    )

    assert not inspection.failed_trials
    assert not inspection.unfinished_trials

    assert inspection.manifest.dataset_sha256 == (
        dataset_fingerprint()
    )

    persisted = (
        inspection.records[1]["payload"]["result"]
    )

    expected = json.loads(
        json.dumps(asdict(result))
    )

    assert persisted == expected

    assert persisted["final_evaluation"][
        "correct_completion"
    ]


def test_detects_unfinished_trial(
    journal,
    identity,
):

    journal.start_trial(identity)

    inspection = inspect_journal(
        journal.directory
    )

    assert not inspection.complete
    assert not inspection.closed

    assert inspection.unfinished_trials == (
        identity.trial_id,
    )

    assert not inspection.completed_trials
    assert not inspection.failed_trials


def test_error_record_preserved(
    journal,
    identity,
):

    journal.start_trial(identity)

    journal.record_error(
        identity,
        RuntimeError("private diagnostic"),
    )

    journal.close()

    inspection = inspect_journal(
        journal.directory
    )

    assert inspection.complete

    assert inspection.failed_trials == (
        identity.trial_id,
    )

    assert not inspection.completed_trials

    assert "private diagnostic" not in (
        journal.journal_path.read_text()
    )

    assert (
        inspection.records[1]
        ["payload"]["error_type"]
        == "RuntimeError"
    )


def test_empty_journal_is_incomplete(journal):

    inspection = inspect_journal(
        journal.directory
    )

    assert not inspection.complete
    assert not inspection.closed

    assert not inspection.records
    assert not inspection.completed_trials
    assert not inspection.failed_trials
    assert not inspection.unfinished_trials


@pytest.mark.parametrize(
    "damage",
    [
        "truncated",
        "invalid_json",
        "sequence",
        "run_id",
        "result_identity",
        "unknown_type",
        "after_close",
        "duplicate_start",
    ],
)
def test_rejects_corrupted_journal(
    journal,
    identity,
    result,
    damage,
):

    finish_journal(
        journal,
        identity,
        result,
    )

    path = journal.journal_path

    content = path.read_text()

    records = [
        json.loads(line)
        for line in content.splitlines()
    ]

    if damage == "truncated":

        path.write_text(content[:-1])

    elif damage == "invalid_json":

        path.write_text(content + "invalid-json\n")

    else:

        if damage == "sequence":

            records[1]["sequence"] = 99

        elif damage == "run_id":

            records[1]["run_id"] = "other-run"

        elif damage == "result_identity":

            records[1]["payload"]["result"][
                "fixture_id"
            ] = "E01-02"

        elif damage == "unknown_type":

            records[1]["record_type"] = "unknown"

        elif damage == "after_close":

            records.append(
                {
                    **records[0],
                    "sequence": 4,
                }
            )

        elif damage == "duplicate_start":

            records.insert(
                1,
                dict(records[0]),
            )

            for sequence, record in enumerate(
                records,
                start=1,
            ):

                record["sequence"] = sequence

        path.write_text(
            "".join(
                json.dumps(record) + "\n"
                for record in records
            )
        )

    with pytest.raises(ResultStoreError):

        inspect_journal(journal.directory)


def test_writer_rejects_mismatched_result(
    journal,
    identity,
    result,
):

    journal.start_trial(identity)

    incorrect = replace(
        result,
        fixture_id="E01-02",
    )

    with pytest.raises(
        ResultStoreError,
        match="identity mismatch",
    ):

        journal.complete_trial(
            identity,
            incorrect,
        )

    inspection = inspect_journal(
        journal.directory
    )

    assert inspection.unfinished_trials == (
        identity.trial_id,
    )


def test_writer_refuses_unfinished_closure(
    journal,
    identity,
):

    journal.start_trial(identity)

    with pytest.raises(
        ResultStoreError,
        match="unfinished",
    ):

        journal.close()


def test_writer_rejects_duplicate_terminal_record(
    journal,
    identity,
    result,
):

    journal.start_trial(identity)

    journal.complete_trial(
        identity,
        result,
    )

    with pytest.raises(
        ResultStoreError,
        match="terminal record",
    ):

        journal.record_error(
            identity,
            RuntimeError(),
        )


def test_writer_poisoned_after_sync_failure(
    journal,
    identity,
    monkeypatch,
):

    def fail_sync(descriptor):

        raise OSError(
            "Synthetic synchronization failure"
        )

    monkeypatch.setattr(
        "benchmarks.result_store.os.fsync",
        fail_sync,
    )

    with pytest.raises(OSError):

        journal.start_trial(identity)

    with pytest.raises(
        ResultStoreError,
        match="Previous journal write failed",
    ):

        journal.start_trial(identity)


def test_rejects_manifest_dataset_mismatch(
    journal,
):

    manifest = json.loads(
        journal.manifest_path.read_text()
    )

    manifest["dataset_sha256"] = "0" * 64

    journal.manifest_path.write_text(
        json.dumps(manifest) + "\n"
    )

    with pytest.raises(
        ResultStoreError,
        match="Dataset fingerprint mismatch",
    ):

        inspect_journal(journal.directory)
