from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Uuid,
    func,
)

from sqlalchemy.orm import Mapped, mapped_column

from backend.app.database import Base


class URLSourceSnapshot(Base):

    __tablename__ = "url_source_snapshots"

    __table_args__ = (

        CheckConstraint(
            "char_length(requested_url) BETWEEN 1 AND 4096",
            name="ck_url_snapshot_requested_length",
        ),

        CheckConstraint(
            "char_length(final_url) BETWEEN 1 AND 4096",
            name="ck_url_snapshot_final_length",
        ),

        CheckConstraint(
            "requested_url LIKE 'https://%'",
            name="ck_url_snapshot_requested_https",
        ),

        CheckConstraint(
            "final_url LIKE 'https://%'",
            name="ck_url_snapshot_final_https",
        ),

        CheckConstraint(
            "media_type IN ("
            "'text/html', "
            "'application/xhtml+xml', "
            "'text/plain', "
            "'application/pdf'"
            ")",
            name="ck_url_snapshot_media_type",
        ),

        CheckConstraint(
            "("
            "media_type = 'application/pdf' "
            "AND page_count IS NOT NULL "
            "AND page_count BETWEEN 1 AND 100"
            ") OR ("
            "media_type <> 'application/pdf' "
            "AND page_count IS NULL"
            ")",
            name="ck_url_snapshot_page_count",
        ),
    )

    document_version_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "document_versions.id",
            ondelete="RESTRICT",
        ),
        primary_key=True,
    )

    requested_url: Mapped[str] = mapped_column(
        String(4096),
        nullable=False,
    )

    final_url: Mapped[str] = mapped_column(
        String(4096),
        nullable=False,
    )

    media_type: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
    )

    page_count: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
