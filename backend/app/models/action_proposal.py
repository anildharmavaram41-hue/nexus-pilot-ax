from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    String,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.database import Base


class ActionProposal(Base):
    __tablename__ = "action_proposals"

    __table_args__ = (
        UniqueConstraint(
            "extraction_id",
            "proposal_sha256",
            name="uq_action_proposal_extraction_hash",
        ),
        CheckConstraint(
            "status IN ("
            "'pending_approval', "
            "'approved', "
            "'rejected', "
            "'superseded'"
            ")",
            name="ck_action_proposal_status",
        ),
        CheckConstraint(
            "proposal_sha256 ~ '^[0-9a-f]{64}$'",
            name="ck_action_proposal_hash",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid,
        primary_key=True,
        default=uuid4,
    )

    extraction_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "event_extractions.id",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )

    proposal_sha256: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
    )

    payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
    )

    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="pending_approval",
        server_default=text("'pending_approval'"),
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
