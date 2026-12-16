import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol
from uuid import UUID, uuid4


FailureMode = Literal[
    "normal",
    "reject",
    "timeout_before_create",
    "timeout_after_create",
]


class CalendarProviderError(Exception):
    pass


class CalendarRejectedError(CalendarProviderError):
    pass


class CalendarTimeoutError(CalendarProviderError):
    pass


class CalendarConflictError(CalendarProviderError):
    pass


@dataclass(frozen=True)
class CalendarEventDetails:
    title: str
    utc_start: str
    utc_end: str
    timezone_name: str


@dataclass(frozen=True)
class CalendarEvent:
    external_event_id: str
    event_key: UUID
    operation_id: UUID
    details: CalendarEventDetails
    revision: int


class CalendarProvider(Protocol):

    def create_event(
        self,
        *,
        event_key: UUID,
        operation_id: UUID,
        details: CalendarEventDetails,
    ) -> CalendarEvent:
        ...

    def get_event(
        self,
        event_key: UUID,
    ) -> CalendarEvent | None:
        ...


class SimulatedCalendarProvider:

    def __init__(
        self,
        database_path: str | Path,
        *,
        failure_mode: FailureMode = "normal",
        lookup_timeout: bool = False,
    ):

        if failure_mode not in (
            "normal",
            "reject",
            "timeout_before_create",
            "timeout_after_create",
        ):
            raise ValueError("Unsupported failure mode")

        self.database_path = Path(database_path)
        self.failure_mode = failure_mode
        self.lookup_timeout = lookup_timeout

        self.database_path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        self.initialize_database()

    def connect(self) -> sqlite3.Connection:

        connection = sqlite3.connect(
            self.database_path,
            timeout=5.0,
        )

        connection.row_factory = sqlite3.Row

        return connection

    def initialize_database(self) -> None:

        with closing(self.connect()) as connection:

            with connection:

                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS calendar_events (
                        external_event_id TEXT PRIMARY KEY,
                        event_key TEXT NOT NULL UNIQUE,
                        operation_id TEXT NOT NULL UNIQUE,
                        title TEXT NOT NULL,
                        utc_start TEXT NOT NULL,
                        utc_end TEXT NOT NULL,
                        timezone_name TEXT NOT NULL,
                        revision INTEGER NOT NULL DEFAULT 1,
                        CHECK (revision >= 1)
                    )
                    """
                )

    @staticmethod
    def row_to_event(
        row: sqlite3.Row,
    ) -> CalendarEvent:

        return CalendarEvent(
            external_event_id=row["external_event_id"],
            event_key=UUID(row["event_key"]),
            operation_id=UUID(row["operation_id"]),
            details=CalendarEventDetails(
                title=row["title"],
                utc_start=row["utc_start"],
                utc_end=row["utc_end"],
                timezone_name=row["timezone_name"],
            ),
            revision=row["revision"],
        )

    def create_event(
        self,
        *,
        event_key: UUID,
        operation_id: UUID,
        details: CalendarEventDetails,
    ) -> CalendarEvent:

        if self.failure_mode == "reject":

            raise CalendarRejectedError(
                "Calendar provider rejected the request"
            )

        if self.failure_mode == "timeout_before_create":

            raise CalendarTimeoutError(
                "Calendar request timed out"
            )

        with closing(self.connect()) as connection:

            with connection:

                # Serialize competing SQLite writes.
                connection.execute("BEGIN IMMEDIATE")

                rows = connection.execute(
                    """
                    SELECT *
                    FROM calendar_events
                    WHERE event_key = ?
                       OR operation_id = ?
                    """,
                    (
                        str(event_key),
                        str(operation_id),
                    ),
                ).fetchall()

                if rows:

                    if len(rows) != 1:

                        raise CalendarConflictError(
                            "Calendar identity conflict"
                        )

                    existing = self.row_to_event(
                        rows[0]
                    )

                    if (
                        existing.event_key != event_key
                        or existing.operation_id != operation_id
                        or existing.details != details
                        or existing.revision != 1
                    ):

                        raise CalendarConflictError(
                            "Existing calendar event conflicts "
                            "with the creation request"
                        )

                    event = existing

                else:

                    event = CalendarEvent(
                        external_event_id=str(uuid4()),
                        event_key=event_key,
                        operation_id=operation_id,
                        details=details,
                        revision=1,
                    )

                    connection.execute(
                        """
                        INSERT INTO calendar_events (
                            external_event_id,
                            event_key,
                            operation_id,
                            title,
                            utc_start,
                            utc_end,
                            timezone_name,
                            revision
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            event.external_event_id,
                            str(event.event_key),
                            str(event.operation_id),
                            details.title,
                            details.utc_start,
                            details.utc_end,
                            details.timezone_name,
                            event.revision,
                        ),
                    )

            # SQLite transaction has committed here.

        if self.failure_mode == "timeout_after_create":

            # The external event already exists.
            # Simulate losing the response after commit.
            raise CalendarTimeoutError(
                "Calendar request timed out"
            )

        return event

    def get_event(
        self,
        event_key: UUID,
    ) -> CalendarEvent | None:

        if self.lookup_timeout:

            raise CalendarTimeoutError(
                "Calendar lookup timed out"
            )

        with closing(self.connect()) as connection:

            row = connection.execute(
                """
                SELECT *
                FROM calendar_events
                WHERE event_key = ?
                """,
                (str(event_key),),
            ).fetchone()

            if row is None:
                return None

            return self.row_to_event(row)

    def count_events(self) -> int:

        with closing(self.connect()) as connection:

            row = connection.execute(
                "SELECT COUNT(*) FROM calendar_events"
            ).fetchone()

            return int(row[0])

    def simulate_external_edit(
        self,
        event_key: UUID,
        details: CalendarEventDetails,
    ) -> CalendarEvent:

        # Test-only method representing an independent
        # modification by an external calendar user.

        with closing(self.connect()) as connection:

            with connection:

                connection.execute("BEGIN IMMEDIATE")

                cursor = connection.execute(
                    """
                    UPDATE calendar_events
                    SET title = ?,
                        utc_start = ?,
                        utc_end = ?,
                        timezone_name = ?,
                        revision = revision + 1
                    WHERE event_key = ?
                    """,
                    (
                        details.title,
                        details.utc_start,
                        details.utc_end,
                        details.timezone_name,
                        str(event_key),
                    ),
                )

                if cursor.rowcount != 1:

                    raise CalendarConflictError(
                        "Calendar event does not exist"
                    )

                row = connection.execute(
                    """
                    SELECT *
                    FROM calendar_events
                    WHERE event_key = ?
                    """,
                    (str(event_key),),
                ).fetchone()

                return self.row_to_event(row)
