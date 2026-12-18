from collections.abc import Iterator
from contextlib import contextmanager
from getpass import getpass
from pathlib import Path
from tempfile import TemporaryDirectory

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, URL
from sqlalchemy.orm import Session, sessionmaker

from backend.app.providers.calendar_provider import (
    FailureMode,
    SimulatedCalendarProvider,
)


BENCHMARK_DATABASE = "nexuspilot_benchmark"
BENCHMARK_ROLE = "nexuspilot_benchmark_app"
EXPECTED_SCHEMA_REVISION = "6cab8d7f2706"


APPLICATION_TABLES = (
    "action_authorizations",
    "action_executions",
    "action_proposals",
    "document_versions",
    "documents",
    "event_extractions",
    "url_source_snapshots",
)


class BenchmarkIsolationError(RuntimeError):
    """Raised when experimental isolation cannot be verified."""


def verify_database_identity(
    connection: Connection,
) -> None:

    database, username, session_user = connection.execute(
        text(
            """
            SELECT current_database(),
                   current_user,
                   session_user
            """
        )
    ).one()

    if (
        database != BENCHMARK_DATABASE
        or username != BENCHMARK_ROLE
        or session_user != BENCHMARK_ROLE
    ):
        raise BenchmarkIsolationError(
            "Unexpected database or role. "
            "Experimental execution refused."
        )

    privileges = connection.execute(
        text(
            """
            SELECT rolsuper,
                   rolcreatedb,
                   rolcreaterole,
                   rolreplication,
                   rolbypassrls
            FROM pg_roles
            WHERE rolname = current_user
            """
        )
    ).one()

    if any(privileges):
        raise BenchmarkIsolationError(
            "Benchmark role has excessive privileges."
        )

    development_membership = connection.execute(
        text(
            """
            SELECT pg_has_role(
                current_user,
                'nexuspilot_app',
                'MEMBER'
            )
            """
        )
    ).scalar_one()

    if development_membership:
        raise BenchmarkIsolationError(
            "Benchmark role belongs to the development role."
        )

    revision = connection.execute(
        text(
            """
            SELECT version_num
            FROM public.alembic_version
            """
        )
    ).scalar_one()

    if revision != EXPECTED_SCHEMA_REVISION:
        raise BenchmarkIsolationError(
            "Unexpected benchmark schema revision."
        )


@contextmanager
def open_benchmark_database(
    password: str,
) -> Iterator[sessionmaker[Session]]:

    if not password or not password.strip():
        raise BenchmarkIsolationError(
            "Explicit benchmark credentials are required."
        )

    url = URL.create(
        drivername="postgresql+pg8000",
        username=BENCHMARK_ROLE,
        password=password,
        host="127.0.0.1",
        port=5432,
        database=BENCHMARK_DATABASE,
    )

    engine = create_engine(
        url,
        pool_pre_ping=True,
        hide_parameters=True,
        echo=False,
    )

    try:
        with engine.connect() as connection:

            connection.execute(
                text("SET TRANSACTION READ ONLY")
            )

            verify_database_identity(connection)

        factory = sessionmaker(
            bind=engine,
            autoflush=False,
            expire_on_commit=False,
        )

        yield factory

    finally:
        engine.dispose()


@contextmanager
def isolated_calendar(
    failure_mode: FailureMode = "normal",
    lookup_timeout: bool = False,
) -> Iterator[SimulatedCalendarProvider]:

    with TemporaryDirectory(
        prefix="nexuspilot-benchmark-",
    ) as directory:

        path = Path(directory) / "calendar.sqlite3"

        provider = SimulatedCalendarProvider(
            path,
            failure_mode=failure_mode,
            lookup_timeout=lookup_timeout,
        )

        yield provider


def verify_empty_database(
    factory: sessionmaker[Session],
) -> dict[str, int]:

    counts: dict[str, int] = {}

    with factory() as session:

        session.execute(
            text("SET TRANSACTION READ ONLY")
        )

        verify_database_identity(
            session.connection()
        )

        for table in APPLICATION_TABLES:

            count = session.execute(
                text(
                    f"SELECT COUNT(*) "
                    f"FROM public.{table}"
                )
            ).scalar_one()

            counts[table] = count

    if any(counts.values()):
        raise BenchmarkIsolationError(
            "Benchmark database is not empty. "
            "Initial smoke test refused."
        )

    return counts


def main() -> None:

    print("\nNEXUSPILOT AX - BENCHMARK RUNTIME")
    print("=" * 65)

    password = getpass(
        "Enter benchmark database password: "
    )

    with open_benchmark_database(password) as factory:

        print("\nPOSTGRESQL")
        print("Database:", BENCHMARK_DATABASE)
        print("Role:", BENCHMARK_ROLE)
        print("Schema:", EXPECTED_SCHEMA_REVISION)
        print("Connection identity: VERIFIED")
        print("Role restrictions: VERIFIED")
        print("Development role membership: NONE")

        counts = verify_empty_database(factory)

        for table, count in counts.items():
            print(f"{table}: {count} records")

        print("Initial database state: EMPTY")

        print("\nCALENDAR ISOLATION")

        with isolated_calendar() as first:
            with isolated_calendar() as second:

                first_path = first.database_path
                second_path = second.database_path

                if first_path == second_path:
                    raise BenchmarkIsolationError(
                        "Calendar stores are not isolated."
                    )

                if (
                    first.count_events() != 0
                    or second.count_events() != 0
                ):
                    raise BenchmarkIsolationError(
                        "Temporary calendars are not empty."
                    )

                print("Independent calendar stores: VERIFIED")
                print("First calendar events: 0")
                print("Second calendar events: 0")

        if first_path.exists() or second_path.exists():
            raise BenchmarkIsolationError(
                "Temporary calendar cleanup failed."
            )

        print("Temporary calendar cleanup: VERIFIED")

    print("=" * 65)
    print("ALL BENCHMARK RUNTIME CHECKS PASSED")


if __name__ == "__main__":
    main()
