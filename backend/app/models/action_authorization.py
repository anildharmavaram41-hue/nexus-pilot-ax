from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    String,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.database import Base


class ActionAuthorization(Base):
    __tablename__ = "action_authorizations"

    __table_args__ = (
        UniqueConstraint(
            "proposal_id",
            name="uq_action_authorization_proposal",
        ),
        CheckConstraint(
            "decision IN ('approved', 'rejected')",
            name="ck_action_authorization_decision",
        ),
        CheckConstraint(
            "proposal_sha256 ~ '^[0-9a-f]{64}$'",
            name="ck_action_authorization_hash",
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

    proposal_sha256: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
    )

    decision: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
