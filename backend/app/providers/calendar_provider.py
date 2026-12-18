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
    "timeout_before_update",
    "timeout_after_update",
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


class CalendarUpdateProvider(CalendarProvider, Protocol):

    def update_event(
        self,
        *,
        event_key: UUID,
        operation_id: UUID,
        external_event_id: str,
        expected_revision: int,
        details: CalendarEventDetails,
    ) -> CalendarEvent:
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
            "timeout_before_update",
            "timeout_after_update",
        ):
            raise ValueError(
                "Unsupported failure mode"
            )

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

        connection.execute(
            "PRAGMA foreign_keys = ON"
        )

        return connection

    def initialize_database(self) -> None:

        with closing(self.connect()) as connection:

            with connection:

                connection.execute(
                    "BEGIN IMMEDIATE"
                )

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

                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS calendar_operations (
                        operation_id TEXT PRIMARY KEY,
                        event_key TEXT NOT NULL,
                        external_event_id TEXT NOT NULL,
                        operation_type TEXT NOT NULL,
                        expected_revision INTEGER NOT NULL,
                        result_revision INTEGER NOT NULL,
                        title TEXT NOT NULL,
                        utc_start TEXT NOT NULL,
                        utc_end TEXT NOT NULL,
                        timezone_name TEXT NOT NULL,

                        CHECK (
                            operation_type IN ('create', 'update')
                        ),

                        CHECK (expected_revision >= 0),

                        CHECK (result_revision >= 1),

                        FOREIGN KEY (external_event_id)
                            REFERENCES calendar_events(external_event_id)
                            ON DELETE RESTRICT
                    )
                    """
                )

                # Preserve identities from databases created
                # before the operation history was introduced.
                #
                # Legacy events already edited externally
                # cannot be treated as original create results.

                connection.execute(
                    """
                    INSERT OR IGNORE INTO calendar_operations (
                        operation_id,
                        event_key,
                        external_event_id,
                        operation_type,
                        expected_revision,
                        result_revision,
                        title,
                        utc_start,
                        utc_end,
                        timezone_name
                    )
                    SELECT
                        operation_id,
                        event_key,
                        external_event_id,
                        'create',
                        0,
                        revision,
                        title,
                        utc_start,
                        utc_end,
                        timezone_name
                    FROM calendar_events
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

    @staticmethod
    def record_operation(
        connection: sqlite3.Connection,
        event: CalendarEvent,
        *,
        operation_type: str,
        expected_revision: int,
    ) -> None:

        connection.execute(
            """
            INSERT INTO calendar_operations (
                operation_id,
                event_key,
                external_event_id,
                operation_type,
                expected_revision,
                result_revision,
                title,
                utc_start,
                utc_end,
                timezone_name
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(event.operation_id),
                str(event.event_key),
                event.external_event_id,
                operation_type,
                expected_revision,
                event.revision,
                event.details.title,
                event.details.utc_start,
                event.details.utc_end,
                event.details.timezone_name,
            ),
        )

    @staticmethod
    def replay_operation(
        connection: sqlite3.Connection,
        *,
        event_key: UUID,
        operation_id: UUID,
        operation_type: str,
        expected_revision: int,
        external_event_id: str | None,
        details: CalendarEventDetails,
    ) -> CalendarEvent | None:

        operation = connection.execute(
            """
            SELECT *
            FROM calendar_operations
            WHERE operation_id = ?
            """,
            (str(operation_id),),
        ).fetchone()

        if operation is None:
            return None

        recorded_details = CalendarEventDetails(
            title=operation["title"],
            utc_start=operation["utc_start"],
            utc_end=operation["utc_end"],
            timezone_name=operation["timezone_name"],
        )

        if (
            operation["event_key"] != str(event_key)
            or operation["operation_type"] != operation_type
            or operation["expected_revision"] != expected_revision
            or recorded_details != details
            or (
                external_event_id is not None
                and operation["external_event_id"]
                != external_event_id
            )
            or operation["result_revision"]
            != expected_revision + 1
        ):

            raise CalendarConflictError(
                "Operation identity conflicts "
                "with a previously recorded request"
            )

        current_row = connection.execute(
            """
            SELECT *
            FROM calendar_events
            WHERE event_key = ?
            """,
            (str(event_key),),
        ).fetchone()

        if current_row is None:

            raise CalendarConflictError(
                "Previously recorded event is missing"
            )

        current = (
            SimulatedCalendarProvider.row_to_event(
                current_row
            )
        )

        # Do not claim that a historical operation
        # describes the current calendar state if
        # the event has subsequently changed.

        if (
            current.external_event_id
            != operation["external_event_id"]
            or current.operation_id != operation_id
            or current.revision
            != operation["result_revision"]
            or current.details != recorded_details
        ):

            raise CalendarConflictError(
                "Calendar event changed "
                "after the recorded operation"
            )

        return current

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

                connection.execute(
                    "BEGIN IMMEDIATE"
                )

                replayed = self.replay_operation(
                    connection,
                    event_key=event_key,
                    operation_id=operation_id,
                    operation_type="create",
                    expected_revision=0,
                    external_event_id=None,
                    details=details,
                )

                if replayed is not None:

                    event = replayed

                else:

                    existing = connection.execute(
                        """
                        SELECT external_event_id
                        FROM calendar_events
                        WHERE event_key = ?
                           OR operation_id = ?
                        """,
                        (
                            str(event_key),
                            str(operation_id),
                        ),
                    ).fetchone()

                    if existing is not None:

                        raise CalendarConflictError(
                            "Calendar identity already exists"
                        )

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

                    self.record_operation(
                        connection,
                        event,
                        operation_type="create",
                        expected_revision=0,
                    )

        # Both event and operation history are committed.

        if self.failure_mode == "timeout_after_create":

            raise CalendarTimeoutError(
                "Calendar request timed out"
            )

        return event

    def update_event(
        self,
        *,
        event_key: UUID,
        operation_id: UUID,
        external_event_id: str,
        expected_revision: int,
        details: CalendarEventDetails,
    ) -> CalendarEvent:

        if (
            type(expected_revision) is not int
            or expected_revision < 1
        ):

            raise ValueError(
                "Expected revision must be "
                "a positive integer"
            )

        if (
            not isinstance(external_event_id, str)
            or not external_event_id.strip()
        ):

            raise ValueError(
                "External event ID is required"
            )

        if self.failure_mode == "reject":

            raise CalendarRejectedError(
                "Calendar provider rejected the request"
            )

        if self.failure_mode == "timeout_before_update":

            raise CalendarTimeoutError(
                "Calendar request timed out"
            )

        with closing(self.connect()) as connection:

            with connection:

                connection.execute(
                    "BEGIN IMMEDIATE"
                )

                replayed = self.replay_operation(
                    connection,
                    event_key=event_key,
                    operation_id=operation_id,
                    operation_type="update",
                    expected_revision=expected_revision,
                    external_event_id=external_event_id,
                    details=details,
                )

                if replayed is not None:

                    event = replayed

                else:

                    current_row = connection.execute(
                        """
                        SELECT *
                        FROM calendar_events
                        WHERE event_key = ?
                        """,
                        (str(event_key),),
                    ).fetchone()

                    if current_row is None:

                        raise CalendarConflictError(
                            "Calendar event does not exist"
                        )

                    current = self.row_to_event(
                        current_row
                    )

                    if (
                        current.external_event_id
                        != external_event_id
                        or current.revision
                        != expected_revision
                    ):

                        raise CalendarConflictError(
                            "External event identity "
                            "or revision has changed"
                        )

                    event = CalendarEvent(
                        external_event_id=(
                            current.external_event_id
                        ),
                        event_key=event_key,
                        operation_id=operation_id,
                        details=details,
                        revision=expected_revision + 1,
                    )

                    cursor = connection.execute(
                        """
                        UPDATE calendar_events
                        SET operation_id = ?,
                            title = ?,
                            utc_start = ?,
                            utc_end = ?,
                            timezone_name = ?,
                            revision = revision + 1
                        WHERE event_key = ?
                          AND external_event_id = ?
                          AND revision = ?
                        """,
                        (
                            str(operation_id),
                            details.title,
                            details.utc_start,
                            details.utc_end,
                            details.timezone_name,
                            str(event_key),
                            external_event_id,
                            expected_revision,
                        ),
                    )

                    if cursor.rowcount != 1:

                        raise CalendarConflictError(
                            "Conditional calendar update failed"
                        )

                    self.record_operation(
                        connection,
                        event,
                        operation_type="update",
                        expected_revision=expected_revision,
                    )

        # The update and its operation record
        # have committed in the same SQLite transaction.

        if self.failure_mode == "timeout_after_update":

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

    def count_operations(self) -> int:

        with closing(self.connect()) as connection:

            row = connection.execute(
                "SELECT COUNT(*) FROM calendar_operations"
            ).fetchone()

            return int(row[0])

    def simulate_external_edit(
        self,
        event_key: UUID,
        details: CalendarEventDetails,
    ) -> CalendarEvent:

        with closing(self.connect()) as connection:

            with connection:

                connection.execute(
                    "BEGIN IMMEDIATE"
                )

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
