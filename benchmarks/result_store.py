import hashlib
import json
import os
import platform
import re

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from benchmarks.fixtures import FIXTURES
from benchmarks.runner import TrialResult


FROZEN_APPLICATION_COMMIT = (
    "f096657a64b6b2ddbc4cba5ccd8d4ebf8dddb0b5"
)

RESULT_SCHEMA_VERSION = "1.0.0"

ARCHITECTURES = (
    "baseline",
    "nexuspilot",
)

FIXTURE_IDS = frozenset(
    fixture.fixture_id
    for fixture in FIXTURES
)


class ResultStoreError(RuntimeError):
    """Experimental result recording failed."""


def utc_timestamp() -> str:

    return datetime.now(
        timezone.utc
    ).isoformat()


def canonical_json(value) -> str:

    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )


def dataset_fingerprint() -> str:

    payload = [
        asdict(fixture)
        for fixture in FIXTURES
    ]

    return hashlib.sha256(
        canonical_json(payload).encode("utf-8")
    ).hexdigest()


def synchronize_directory(path: Path) -> None:

    descriptor = os.open(
        path,
        os.O_RDONLY | os.O_DIRECTORY,
    )

    try:

        os.fsync(descriptor)

    finally:

        os.close(descriptor)


def write_new_file(
    path: Path,
    content: str,
) -> None:

    # Exclusive creation prevents overwriting
    # existing experimental records.

    with path.open(
        "x",
        encoding="utf-8",
        newline="\n",
    ) as file:

        file.write(content)
        file.flush()

        os.fsync(
            file.fileno()
        )

    synchronize_directory(path.parent)


@dataclass(frozen=True)
class TrialIdentity:

    fixture_id: str
    architecture: str
    repetition: int

    def __post_init__(self):

        if self.fixture_id not in FIXTURE_IDS:

            raise ValueError(
                "Unknown experimental fixture."
            )

        if self.architecture not in ARCHITECTURES:

            raise ValueError(
                "Unknown experimental architecture."
            )

        if (
            type(self.repetition) is not int
            or self.repetition < 1
        ):

            raise ValueError(
                "Repetition must be a positive integer."
            )

    @property
    def trial_id(self) -> str:

        return (
            f"{self.fixture_id}:"
            f"{self.architecture}:"
            f"{self.repetition}"
        )


@dataclass(frozen=True)
class ExperimentManifest:

    run_id: str
    created_at_utc: str

    result_schema_version: str

    protocol_version: str
    run_type: str

    application_commit: str
    benchmark_commit: str

    dataset_sha256: str

    python_version: str
    operating_system: str
    machine_architecture: str

    planned_trials: int


class ResultJournal:

    def __init__(
        self,
        *,
        root: Path,
        protocol_version: str,
        benchmark_commit: str,
        planned_trials: int,
        run_type: str = "pilot",
    ):

        if not re.fullmatch(
            r"[0-9a-f]{40}",
            benchmark_commit,
        ):

            raise ValueError(
                "Full benchmark commit hash required."
            )

        if not protocol_version.strip():

            raise ValueError(
                "Protocol version is required."
            )

        if run_type not in (
            "pilot",
            "formal",
        ):

            raise ValueError(
                "Unsupported experiment run type."
            )

        if (
            type(planned_trials) is not int
            or planned_trials < 1
        ):

            raise ValueError(
                "Planned trial count must be positive."
            )

        self._started: set[str] = set()
        self._finished: set[str] = set()

        self._closed = False
        self._poisoned = False

        self._sequence = 0

        self.manifest = ExperimentManifest(
            run_id=str(uuid4()),
            created_at_utc=utc_timestamp(),
            result_schema_version=RESULT_SCHEMA_VERSION,
            protocol_version=protocol_version,
            run_type=run_type,
            application_commit=FROZEN_APPLICATION_COMMIT,
            benchmark_commit=benchmark_commit,
            dataset_sha256=dataset_fingerprint(),
            python_version=platform.python_version(),
            operating_system=platform.platform(),
            machine_architecture=platform.machine(),
            planned_trials=planned_trials,
        )

        root = Path(root)

        root.mkdir(
            parents=True,
            exist_ok=True,
        )

        self.directory = (
            root / self.manifest.run_id
        )

        self.directory.mkdir(
            mode=0o700,
            exist_ok=False,
        )

        synchronize_directory(root)

        self.manifest_path = (
            self.directory / "manifest.json"
        )

        self.journal_path = (
            self.directory / "trials.jsonl"
        )

        write_new_file(
            self.manifest_path,
            canonical_json(
                asdict(self.manifest)
            ) + "\n",
        )

        write_new_file(
            self.journal_path,
            "",
        )

    def _require_writable(self) -> None:

        if self._closed:

            raise ResultStoreError(
                "Experiment journal is closed."
            )

        if self._poisoned:

            raise ResultStoreError(
                "Previous journal write failed. "
                "Further writes are refused."
            )

    def _append(
        self,
        record_type: str,
        payload: dict,
    ) -> None:

        self._require_writable()

        record = {
            "run_id": self.manifest.run_id,
            "sequence": self._sequence + 1,
            "recorded_at_utc": utc_timestamp(),
            "record_type": record_type,
            "payload": payload,
        }

        serialized = canonical_json(record) + "\n"

        try:

            with self.journal_path.open(
                "a",
                encoding="utf-8",
                newline="\n",
            ) as file:

                file.write(serialized)
                file.flush()

                os.fsync(
                    file.fileno()
                )

        except BaseException:

            # A partial write may have occurred.
            # Never continue appending blindly.

            self._poisoned = True

            raise

        self._sequence += 1

    def start_trial(
        self,
        identity: TrialIdentity,
    ) -> None:

        self._require_writable()

        trial_id = identity.trial_id

        if trial_id in self._started:

            raise ResultStoreError(
                "Duplicate trial identity."
            )

        if self._started != self._finished:

            raise ResultStoreError(
                "Previous trial remains unfinished."
            )

        if len(self._started) >= (
            self.manifest.planned_trials
        ):

            raise ResultStoreError(
                "Planned trial budget exhausted."
            )

        self._append(
            "trial_started",
            {
                "trial_id": trial_id,
                "identity": asdict(identity),
            },
        )

        self._started.add(trial_id)

    def _require_active(
        self,
        identity: TrialIdentity,
    ) -> None:

        self._require_writable()

        if identity.trial_id not in self._started:

            raise ResultStoreError(
                "Trial has not been started."
            )

        if identity.trial_id in self._finished:

            raise ResultStoreError(
                "Trial already has a terminal record."
            )

    def complete_trial(
        self,
        identity: TrialIdentity,
        result: TrialResult,
    ) -> None:

        self._require_active(identity)

        if (
            result.fixture_id != identity.fixture_id
            or result.architecture != identity.architecture
        ):

            raise ResultStoreError(
                "Trial result identity mismatch."
            )

        self._append(
            "trial_completed",
            {
                "trial_id": identity.trial_id,
                "result": asdict(result),
            },
        )

        self._finished.add(
            identity.trial_id
        )

    def record_error(
        self,
        identity: TrialIdentity,
        error: BaseException,
    ) -> None:

        self._require_active(identity)

        # Record the exception class, not arbitrary
        # exception messages or credential-bearing
        # request payloads.

        self._append(
            "trial_error",
            {
                "trial_id": identity.trial_id,
                "error_type": type(error).__name__,
            },
        )

        self._finished.add(
            identity.trial_id
        )

    def close(self) -> None:

        self._require_writable()

        if self._started != self._finished:

            raise ResultStoreError(
                "Cannot close with unfinished trials."
            )

        if len(self._finished) != (
            self.manifest.planned_trials
        ):

            raise ResultStoreError(
                "Experiment trial budget incomplete."
            )

        self._append(
            "experiment_closed",
            {
                "started_trials": len(self._started),
                "terminal_trials": len(self._finished),
            },
        )

        self._closed = True
