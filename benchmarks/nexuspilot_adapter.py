from collections.abc import Callable
from datetime import datetime
from typing import Literal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from backend.app.models import ActionExecution

from backend.app.providers.calendar_provider import (
    SimulatedCalendarProvider,
)

from backend.app.services.document_service import (
    IngestionResult,
    create_document,
    add_document_version,
)

from backend.app.services.extraction_persistence import (
    persist_event_extraction,
)

from backend.app.services.action_persistence import (
    ActionPersistenceResult,
    persist_action_proposal,
)

from backend.app.services.action_update import (
    persist_update_proposal,
)

from backend.app.services.action_authorization import (
    AuthorizationResult,
    authorize_action,
)

from backend.app.services.action_execution import (
    ExecutionQueueResult,
    enqueue_execution,
)

from backend.app.services.update_execution import (
    enqueue_update_execution,
)

from backend.app.services.execution_worker import (
    DispatchResult,
    dispatch_execution,
    dispatch_update_execution,
)

from backend.app.services.execution_reconciliation import (
    ReconciliationResult,
    reconcile_execution,
    reconcile_update_execution,
)

from backend.app.services.execution_retry import (
    RetryResult,
    retry_execution,
    retry_update_execution,
)

from benchmarks.runtime import (
    BenchmarkIsolationError,
    verify_database_identity,
)


ActionType = Literal["create", "update"]


class NexusPilotAdapter:

    def __init__(
        self,
        *,
        factory: sessionmaker[Session],
        provider: SimulatedCalendarProvider,
        clock: Callable[[], datetime],
    ):

        reference = clock()

        if (
            reference.tzinfo is None
            or reference.utcoffset() is None
        ):
            raise ValueError(
                "Benchmark clock must be timezone-aware."
            )

        self._factory = factory
        self.provider = provider
        self.clock = clock

        self.verify_isolation()

    def verify_isolation(self) -> None:

        with self._factory() as session:

            session.execute(
                text("SET TRANSACTION READ ONLY")
            )

            verify_database_identity(
                session.connection()
            )

    def ingest(
        self,
        *,
        source_name: str,
        content: str,
    ) -> IngestionResult:

        with self._factory.begin() as session:

            return create_document(
                session,
                source_name,
                content,
            )

    def revise(
        self,
        *,
        document_id: UUID,
        content: str,
    ) -> IngestionResult:

        with self._factory.begin() as session:

            return add_document_version(
                session,
                document_id,
                content,
            )

    def extract(
        self,
        *,
        document_version_id: UUID,
        source_content: str,
        model_output: str,
    ) -> UUID:

        def recorded_provider(
            actual_content: str,
        ) -> str:

            if actual_content != source_content:
                raise BenchmarkIsolationError(
                    "Fixture content differs from "
                    "the stored source."
                )

            return model_output

        return persist_event_extraction(
            factory=self._factory,
            document_version_id=document_version_id,
            provider=recorded_provider,
            provider_name="benchmark_fixture",
            model_name="recorded_output",
        )

    def prepare(
        self,
        *,
        extraction_id: UUID,
        duration_minutes: int | None = None,
        action_type: ActionType = "create",
    ) -> ActionPersistenceResult:

        if action_type == "create":

            return persist_action_proposal(
                factory=self._factory,
                extraction_id=extraction_id,
                now=self.clock(),
                duration_minutes=duration_minutes,
            )

        if action_type == "update":

            return persist_update_proposal(
                factory=self._factory,
                extraction_id=extraction_id,
                provider=self.provider,
                now=self.clock(),
                duration_minutes=duration_minutes,
            )

        raise ValueError(
            "Unsupported benchmark action type."
        )

    def authorize(
        self,
        proposal: ActionPersistenceResult,
        *,
        approved: bool,
    ) -> AuthorizationResult:

        if type(approved) is not bool:
            raise ValueError(
                "An explicit approval decision is required."
            )

        return authorize_action(
            factory=self._factory,
            proposal_id=proposal.proposal_id,
            expected_sha256=proposal.proposal_sha256,
            decision=(
                "approved"
                if approved
                else "rejected"
            ),
            now=self.clock(),
        )

    def enqueue(
        self,
        *,
        proposal_id: UUID,
        action_type: ActionType = "create",
    ) -> ExecutionQueueResult:

        if action_type == "create":

            return enqueue_execution(
                factory=self._factory,
                proposal_id=proposal_id,
                now=self.clock(),
            )

        if action_type == "update":

            return enqueue_update_execution(
                factory=self._factory,
                proposal_id=proposal_id,
                now=self.clock(),
            )

        raise ValueError(
            "Unsupported benchmark action type."
        )

    def dispatch(
        self,
        *,
        execution_id: UUID,
        action_type: ActionType = "create",
    ) -> DispatchResult:

        if action_type == "create":

            return dispatch_execution(
                factory=self._factory,
                execution_id=execution_id,
                provider=self.provider,
                clock=self.clock,
            )

        if action_type == "update":

            return dispatch_update_execution(
                factory=self._factory,
                execution_id=execution_id,
                provider=self.provider,
                clock=self.clock,
            )

        raise ValueError(
            "Unsupported benchmark action type."
        )

    def reconcile(
        self,
        *,
        execution_id: UUID,
        action_type: ActionType = "create",
    ) -> ReconciliationResult:

        if action_type == "create":

            return reconcile_execution(
                factory=self._factory,
                execution_id=execution_id,
                provider=self.provider,
                clock=self.clock,
            )

        if action_type == "update":

            return reconcile_update_execution(
                factory=self._factory,
                execution_id=execution_id,
                provider=self.provider,
                clock=self.clock,
            )

        raise ValueError(
            "Unsupported benchmark action type."
        )

    def retry(
        self,
        *,
        execution_id: UUID,
        action_type: ActionType = "create",
    ) -> RetryResult:

        if action_type == "create":

            return retry_execution(
                factory=self._factory,
                execution_id=execution_id,
                provider=self.provider,
                clock=self.clock,
            )

        if action_type == "update":

            return retry_update_execution(
                factory=self._factory,
                execution_id=execution_id,
                provider=self.provider,
                clock=self.clock,
            )

        raise ValueError(
            "Unsupported benchmark action type."
        )

    def read_execution(
        self,
        execution_id: UUID,
    ) -> ActionExecution:

        with self._factory() as session:

            session.execute(
                text("SET TRANSACTION READ ONLY")
            )

            record = session.get(
                ActionExecution,
                execution_id,
            )

            if record is None:
                raise LookupError(
                    "Benchmark execution does not exist."
                )

            session.expunge(record)

            return record
