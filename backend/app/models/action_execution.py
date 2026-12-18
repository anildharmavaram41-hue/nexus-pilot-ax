from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.database import Base


class ActionExecution(Base):
    __tablename__ = "action_executions"

    __table_args__ = (
        UniqueConstraint(
            "proposal_id",
            name="uq_execution_proposal",
        ),
        UniqueConstraint(
            "document_version_id",
            name="uq_execution_document_version",
        ),
        UniqueConstraint(
            "authorization_id",
            name="uq_execution_authorization",
        ),
        CheckConstraint(
            "status IN ("
            "'queued', "
            "'dispatching', "
            "'uncertain', "
            "'reconciling', "
            "'succeeded', "
            "'failed', "
            "'canceled', "
            "'needs_review'"
            ")",
            name="ck_execution_status",
        ),
        CheckConstraint(
            "proposal_sha256 ~ '^[0-9a-f]{64}$'",
            name="ck_execution_proposal_hash",
        ),
        CheckConstraint(
            "attempt_count >= 0",
            name="ck_execution_attempt_count",
        ),
        CheckConstraint(
            "status != 'succeeded' "
            "OR external_event_id IS NOT NULL",
            name="ck_execution_success_event",
        ),
        CheckConstraint(
            "("
            "status IN ('dispatching', 'reconciling') "
            "AND claim_token IS NOT NULL "
            "AND lease_expires_at IS NOT NULL"
            ") OR ("
            "status NOT IN ('dispatching', 'reconciling') "
            "AND claim_token IS NULL "
            "AND lease_expires_at IS NULL"
            ")",
            name="ck_execution_worker_claim",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid,
        primary_key=True,
        default=uuid4,
    )

    proposal_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "action_proposals.id",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )

    authorization_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "action_authorizations.id",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )

    document_version_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "document_versions.id",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )

    proposal_sha256: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
    )

    calendar_event_key: Mapped[UUID] = mapped_column(
        Uuid,
        nullable=False,
        index=True,
    )

    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="queued",
        server_default=text("'queued'"),
        index=True,
    )

    attempt_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )

    claim_token: Mapped[UUID | None] = mapped_column(
        Uuid,
        nullable=True,
    )

    lease_expires_at: Mapped[datetime | None] = (
        mapped_column(
            DateTime(timezone=True),
            nullable=True,
        )
    )

    external_event_id: Mapped[str | None] = (
        mapped_column(
            String(255),
            nullable=True,
        )
    )

    last_error_code: Mapped[str | None] = (
        mapped_column(
            String(64),
            nullable=True,
        )
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
