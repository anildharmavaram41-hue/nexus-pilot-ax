from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from getpass import getpass

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import Session, sessionmaker

from backend.app.providers.calendar_provider import (
    SimulatedCalendarProvider,
)

from benchmarks.nexuspilot_adapter import (
    NexusPilotAdapter,
)

from benchmarks.runtime import (
    APPLICATION_TABLES,
    BenchmarkIsolationError,
    isolated_calendar,
    open_benchmark_database,
    verify_database_identity,
    verify_empty_database,
)


TRIAL_LOCK_KEY = 726194831


@dataclass(frozen=True)
class TrialContext:

    adapter: NexusPilotAdapter
    provider: SimulatedCalendarProvider


def count_records(
    connection: Connection,
) -> dict[str, int]:

    return {
        table: connection.execute(
            text(
                f"SELECT COUNT(*) "
                f"FROM public.{table}"
            )
        ).scalar_one()

        for table in APPLICATION_TABLES
    }


def require_empty_state(
    connection: Connection,
) -> None:

    counts = count_records(connection)

    populated = {
        table: count
        for table, count in counts.items()
        if count != 0
    }

    if populated:
        raise BenchmarkIsolationError(
            "Benchmark database contains existing "
            f"records: {populated}. "
            "Automatic entry cleanup refused."
        )


def verify_lock_connection(
    connection: Connection,
    expected_pid: int,
) -> None:

    verify_database_identity(connection)

    current_pid = connection.execute(
        text("SELECT pg_backend_pid()")
    ).scalar_one()

    if current_pid != expected_pid:
        raise BenchmarkIsolationError(
            "Benchmark lock connection changed."
        )


def clean_trial_state(
    connection: Connection,
    expected_pid: int,
) -> None:

    verify_lock_connection(
        connection,
        expected_pid,
    )

    connection.execute(
        text("SET LOCAL lock_timeout = '5s'")
    )

    tables = ", ".join(
        f"public.{table}"
        for table in APPLICATION_TABLES
    )

    # Explicit benchmark application tables only.
    # No CASCADE and no migration metadata removal.

    connection.execute(
        text(
            f"TRUNCATE TABLE {tables} RESTRICT"
        )
    )

    require_empty_state(connection)


@contextmanager
def isolated_trial(
    *,
    factory: sessionmaker[Session],
    clock: Callable[[], datetime],
) -> Iterator[TrialContext]:

    engine = factory.kw.get("bind")

    if not isinstance(engine, Engine):
        raise BenchmarkIsolationError(
            "Explicit benchmark engine required."
        )

    with engine.connect() as connection:

        locked = False
        backend_pid = None

        try:

            with connection.begin():

                verify_database_identity(connection)

                backend_pid = connection.execute(
                    text("SELECT pg_backend_pid()")
                ).scalar_one()

                locked = connection.execute(
                    text(
                        "SELECT pg_try_advisory_lock("
                        ":lock_key)"
                    ),
                    {"lock_key": TRIAL_LOCK_KEY},
                ).scalar_one()

                if not locked:
                    raise BenchmarkIsolationError(
                        "Another benchmark trial is active."
                    )

                require_empty_state(connection)

            # Cleanup is enabled only after the
            # initial empty-state check succeeds.

            try:

                with isolated_calendar() as provider:

                    adapter = NexusPilotAdapter(
                        factory=factory,
                        provider=provider,
                        clock=clock,
                    )

                    yield TrialContext(
                        adapter=adapter,
                        provider=provider,
                    )

            finally:

                with connection.begin():

                    clean_trial_state(
                        connection,
                        backend_pid,
                    )

        finally:

            if locked:

                try:

                    with connection.begin():

                        verify_lock_connection(
                            connection,
                            backend_pid,
                        )

                        released = connection.execute(
                            text(
                                "SELECT pg_advisory_unlock("
                                ":lock_key)"
                            ),
                            {"lock_key": TRIAL_LOCK_KEY},
                        ).scalar_one()

                        if not released:
                            raise BenchmarkIsolationError(
                                "Benchmark lock release "
                                "could not be verified."
                            )

                except BaseException:

                    # Do not return a potentially
                    # locked connection to the pool.

                    connection.invalidate()
                    raise


class SyntheticTrialError(RuntimeError):
    pass


def main() -> None:

    print("\nNEXUSPILOT AX - TRIAL STATE VERIFICATION")
    print("=" * 65)

    password = getpass(
        "Enter benchmark database password: "
    )

    reference_now = datetime(
        2026, 12, 17,
        tzinfo=timezone.utc,
    )

    def clock() -> datetime:
        return reference_now

    with open_benchmark_database(password) as factory:

        verify_empty_database(factory)

        print("Initial database state: EMPTY")

        # Check ordinary trial cleanup.

        with isolated_trial(
            factory=factory,
            clock=clock,
        ) as trial:

            first_path = trial.provider.database_path

            result = trial.adapter.ingest(
                source_name="benchmark-smoke-test.txt",
                content=(
                    "Technical interview scheduled "
                    "for January 25, 2027 at "
                    "2:30 PM Asia/Kolkata."
                ),
            )

            assert result.version_number == 1

            with factory() as session:

                counts = count_records(
                    session.connection()
                )

                assert counts["documents"] == 1
                assert counts["document_versions"] == 1

            print("Trial document ingestion: VERIFIED")

            # A second cooperative trial must
            # not enter while this one is active.

            try:

                with isolated_trial(
                    factory=factory,
                    clock=clock,
                ):
                    raise AssertionError(
                        "Overlapping trial was allowed."
                    )

            except BenchmarkIsolationError as exc:

                if (
                    "Another benchmark trial is active"
                    not in str(exc)
                ):
                    raise

                print(
                    "Overlapping trial rejection: VERIFIED"
                )

        verify_empty_database(factory)

        assert not first_path.exists()

        print("Successful trial cleanup: VERIFIED")

        # Check cleanup after a controlled exception.

        try:

            with isolated_trial(
                factory=factory,
                clock=clock,
            ) as trial:

                second_path = trial.provider.database_path

                assert second_path != first_path

                trial.adapter.ingest(
                    source_name="benchmark-failure-test.txt",
                    content="Synthetic failure trial.",
                )

                raise SyntheticTrialError(
                    "Controlled trial interruption."
                )

        except SyntheticTrialError:

            print("Controlled exception: OBSERVED")

        verify_empty_database(factory)

        assert not second_path.exists()

        print("Failed trial cleanup: VERIFIED")
        print("Independent calendar stores: VERIFIED")
        print("Final database state: EMPTY")

    print("=" * 65)
    print("ALL TRIAL STATE CHECKS PASSED")


if __name__ == "__main__":
    main()
