from uuid import UUID

from sqlalchemy.orm import Session

from backend.app.models import URLSourceSnapshot

from backend.app.services.document_service import (
    IngestionResult,
    InvalidDocumentError,
    _append_locked_version,
    _lock_latest_version,
    build_result,
    calculate_content_hash,
    create_document,
)

from backend.app.services.url_content import (
    URLContentResult,
    URLContentError,
    validate_extracted_content,
)

from backend.app.services.url_fetch import (
    ALLOWED_MEDIA_TYPES,
    UnsafeURLError,
    normalize_url,
)


class URLPersistenceError(InvalidDocumentError):
    pass


class URLSourceConflictError(URLPersistenceError):
    pass


class StaleURLRefreshError(URLSourceConflictError):
    pass


def validate_source(
    source: URLContentResult,
) -> None:

    try:

        requested = normalize_url(
            source.requested_url
        )

        final = normalize_url(
            source.final_url
        )

    except UnsafeURLError as exc:

        raise URLPersistenceError(
            "Invalid source URL"
        ) from exc

    if (
        requested.url != source.requested_url
        or final.url != source.final_url
    ):

        raise URLPersistenceError(
            "Source URLs must be normalized"
        )

    if source.media_type not in ALLOWED_MEDIA_TYPES:

        raise URLPersistenceError(
            "Unsupported source media type"
        )

    if source.media_type == "application/pdf":

        if (
            type(source.page_count) is not int
            or not 1 <= source.page_count <= 100
        ):

            raise URLPersistenceError(
                "Invalid PDF page count"
            )

    elif source.page_count is not None:

        raise URLPersistenceError(
            "Only PDF sources may have a page count"
        )

    try:

        content = validate_extracted_content(
            source.content
        )

    except URLContentError as exc:

        raise URLPersistenceError(
            str(exc)
        ) from exc

    if content != source.content:

        raise URLPersistenceError(
            "Source content must already be normalized"
        )


def store_snapshot(
    session: Session,
    version_id: UUID,
    source: URLContentResult,
) -> None:

    snapshot = URLSourceSnapshot(
        document_version_id=version_id,
        requested_url=source.requested_url,
        final_url=source.final_url,
        media_type=source.media_type,
        page_count=source.page_count,
    )

    session.add(snapshot)
    session.flush()


def create_url_document(
    session: Session,
    source: URLContentResult,
) -> IngestionResult:

    # The caller owns the transaction.
    # Content retrieval must already be complete.

    validate_source(source)

    source_name = normalize_url(
        source.requested_url
    ).hostname

    result = create_document(
        session=session,
        source_name=source_name,
        content=source.content,
    )

    store_snapshot(
        session,
        result.version_id,
        source,
    )

    return result


def refresh_url_document(
    session: Session,
    document_id: UUID,
    source: URLContentResult,
    *,
    expected_version_id: UUID,
) -> IngestionResult:

    # The expected version must be captured before
    # performing the external network retrieval.

    validate_source(source)

    latest_version = _lock_latest_version(
        session,
        document_id,
    )

    if (
        latest_version.id
        != expected_version_id
    ):

        raise StaleURLRefreshError(
            "Source changed while refresh was in progress"
        )

    snapshot = session.get(
        URLSourceSnapshot,
        latest_version.id,
        populate_existing=True,
    )

    if snapshot is None:

        raise URLSourceConflictError(
            "Document does not have URL source provenance"
        )

    if (
        snapshot.requested_url
        != source.requested_url
    ):

        raise URLSourceConflictError(
            "Refresh must use the original source URL"
        )

    stored_hash = calculate_content_hash(
        latest_version.content
    )

    if (
        stored_hash
        != latest_version.content_sha256
    ):

        raise URLSourceConflictError(
            "Stored source content hash is inconsistent"
        )

    metadata_changed = (
        snapshot.final_url != source.final_url
        or snapshot.media_type != source.media_type
        or snapshot.page_count != source.page_count
    )

    content_changed = (
        latest_version.content != source.content
    )

    if not metadata_changed and not content_changed:

        return build_result(
            latest_version,
            "unchanged",
        )

    result = _append_locked_version(
        session,
        latest_version,
        source.content,
        force_new_version=metadata_changed,
    )

    store_snapshot(
        session,
        result.version_id,
        source,
    )

    return result
