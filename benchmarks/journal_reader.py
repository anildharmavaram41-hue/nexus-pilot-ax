import json
import re

from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from benchmarks.result_store import (
    ExperimentManifest,
    TrialIdentity,
    ResultStoreError,
    RESULT_SCHEMA_VERSION,
    FROZEN_APPLICATION_COMMIT,
    dataset_fingerprint,
)


@dataclass(frozen=True)
class JournalInspection:

    manifest: ExperimentManifest

    records: tuple[dict, ...]

    completed_trials: tuple[str, ...]
    failed_trials: tuple[str, ...]
    unfinished_trials: tuple[str, ...]

    closed: bool

    @property
    def complete(self) -> bool:

        return (
            self.closed
            and not self.unfinished_trials
            and (
                len(self.completed_trials)
                + len(self.failed_trials)
            ) == self.manifest.planned_trials
        )


def require(condition: bool, message: str) -> None:

    if not condition:

        raise ResultStoreError(message)


def read_manifest(
    directory: Path,
) -> ExperimentManifest:

    try:

        payload = json.loads(
            (directory / "manifest.json").read_text(
                encoding="utf-8"
            )
        )

        manifest = ExperimentManifest(**payload)

        require(
            str(UUID(manifest.run_id)) == manifest.run_id,
            "Invalid experiment identity.",
        )

        require(
            manifest.run_id == directory.name,
            "Manifest directory identity mismatch.",
        )

        require(
            manifest.result_schema_version
            == RESULT_SCHEMA_VERSION,
            "Unsupported result schema.",
        )

        require(
            manifest.application_commit
            == FROZEN_APPLICATION_COMMIT,
            "Unexpected application commit.",
        )

        require(
            bool(
                re.fullmatch(
                    r"[0-9a-f]{40}",
                    manifest.benchmark_commit,
                )
            ),
            "Invalid benchmark commit.",
        )

        require(
            manifest.dataset_sha256
            == dataset_fingerprint(),
            "Dataset fingerprint mismatch.",
        )

        require(
            type(manifest.planned_trials) is int
            and manifest.planned_trials > 0,
            "Invalid planned trial budget.",
        )

        require(
            manifest.run_type in ("pilot", "formal"),
            "Invalid experiment run type.",
        )

        require(
            isinstance(
                manifest.protocol_version,
                str,
            )
            and bool(
                manifest.protocol_version.strip()
            ),
            "Invalid protocol version.",
        )

    except (
        OSError,
        UnicodeError,
        ValueError,
        TypeError,
    ) as exc:

        raise ResultStoreError(
            "Invalid experiment manifest."
        ) from exc

    return manifest


def read_records(path: Path) -> tuple[dict, ...]:

    try:

        content = path.read_bytes().decode("utf-8")

    except (OSError, UnicodeError) as exc:

        raise ResultStoreError(
            "Unable to read experiment journal."
        ) from exc

    if not content:

        return ()

    require(
        content.endswith("\n"),
        "Journal contains an incomplete final record.",
    )

    records = []

    for index, line in enumerate(
        content[:-1].split("\n"),
        start=1,
    ):

        try:

            record = json.loads(line)

        except ValueError as exc:

            raise ResultStoreError(
                f"Invalid JSON record at line {index}."
            ) from exc

        require(
            isinstance(record, dict),
            f"Invalid record object at line {index}.",
        )

        records.append(record)

    return tuple(records)


def inspect_journal(
    directory: Path,
) -> JournalInspection:

    directory = Path(directory)

    manifest = read_manifest(directory)

    records = read_records(
        directory / "trials.jsonl"
    )

    started = {}

    completed = []
    failed = []

    terminal = set()

    active = None
    closed = False

    for sequence, record in enumerate(
        records,
        start=1,
    ):

        require(
            not closed,
            "Records exist after experiment closure.",
        )

        require(
            type(record.get("sequence")) is int
            and record["sequence"] == sequence,
            "Journal sequence mismatch.",
        )

        require(
            record.get("run_id") == manifest.run_id,
            "Journal run identity mismatch.",
        )

        record_type = record.get("record_type")
        payload = record.get("payload")

        require(
            isinstance(payload, dict),
            "Invalid journal record payload.",
        )

        if record_type == "trial_started":

            try:

                identity = TrialIdentity(
                    **payload["identity"]
                )

            except (
                ValueError,
                TypeError,
                KeyError,
            ) as exc:

                raise ResultStoreError(
                    "Invalid trial identity."
                ) from exc

            trial_id = identity.trial_id

            require(
                payload.get("trial_id") == trial_id,
                "Trial-start identity mismatch.",
            )

            require(
                trial_id not in started,
                "Duplicate trial identity.",
            )

            require(
                active is None,
                "Overlapping sequential trials.",
            )

            require(
                len(started) < manifest.planned_trials,
                "Planned trial budget exceeded.",
            )

            started[trial_id] = identity

            active = trial_id

        elif record_type in (
            "trial_completed",
            "trial_error",
        ):

            trial_id = payload.get("trial_id")

            require(
                isinstance(trial_id, str),
                "Invalid terminal trial identity.",
            )

            require(
                trial_id in started
                and trial_id == active
                and trial_id not in terminal,
                "Unexpected terminal trial record.",
            )

            identity = started[trial_id]

            if record_type == "trial_completed":

                result = payload.get("result")

                require(
                    isinstance(result, dict),
                    "Missing completed trial result.",
                )

                require(
                    result.get("fixture_id")
                    == identity.fixture_id
                    and result.get("architecture")
                    == identity.architecture
                    and result.get("scenario_id")
                    == identity.fixture_id.split("-")[0],
                    "Completed result identity mismatch.",
                )

                completed.append(trial_id)

            else:

                error_type = payload.get("error_type")

                require(
                    isinstance(error_type, str)
                    and bool(error_type.strip()),
                    "Invalid trial error record.",
                )

                failed.append(trial_id)

            terminal.add(trial_id)

            active = None

        elif record_type == "experiment_closed":

            require(
                active is None,
                "Experiment closed with unfinished trial.",
            )

            require(
                len(started)
                == len(terminal)
                == manifest.planned_trials,
                "Experiment closed before trial budget completed.",
            )

            require(
                payload.get("started_trials")
                == len(started)
                and payload.get("terminal_trials")
                == len(terminal),
                "Experiment closure count mismatch.",
            )

            closed = True

        else:

            raise ResultStoreError(
                "Unknown journal record type."
            )

    unfinished = tuple(
        trial_id
        for trial_id in started
        if trial_id not in terminal
    )

    return JournalInspection(
        manifest=manifest,
        records=records,
        completed_trials=tuple(completed),
        failed_trials=tuple(failed),
        unfinished_trials=unfinished,
        closed=closed,
    )
