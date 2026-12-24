"""List a tenant's recent assessments (the history page).

Sort keys hold random UUIDs, so DynamoDB returns a tenant's assessments in no useful order and
cannot select them by age. The whole ASSESSMENT# range of the tenant is therefore paged through,
filtered here and sorted here, with two caps so one request stays bounded:

- MAX_PAGES pages of MAX_QUERY_LIMIT items. When it is hit, the items that were not read are an
  arbitrary part of the tenant's history: assessments NEWER than some of those returned may be
  missing, not only the oldest ones.
- MAX_ROWS rows. When only this one is hit, exactly the oldest rows of the window are left out.

Either one sets `truncated`. Rows are built from an explicit allowlist of attributes.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from migrateiq.common.deadline import Deadline
from migrateiq.common.errors import InternalError
from migrateiq.common.tenancy import (
    MAX_QUERY_LIMIT,
    SK_ATTRIBUTE,
    STATUS_ATTRIBUTE,
    TenantRepository,
)
from migrateiq.services.models import (
    COMPLETED_AT_FORMAT,
    CONNECTION_ATTRIBUTE,
    AssessmentStatus,
    assessment_id_of,
    assessment_sk,
    kind_of,
    past_ttl,
    utc_now,
)
from migrateiq.services.processing import outcome_from_item
from migrateiq.services.validation import MAX_FILE_NAME_LENGTH

# The window is fixed: the endpoint reads no parameters.
WINDOW_DAYS = 7
# 1,000 items: far more than a tenant is expected to create within the retention (30 days by
# default), and ten sequential queries should fit the function's 10 second timeout; the deadline
# is checked before each one.
MAX_PAGES = 10
# At most about 0.7 MB even if every file name is 255 characters that JSON escapes to 12 bytes
# each, well under Lambda's 6 MB response limit.
MAX_ROWS = 200

_ASSESSMENT_ID = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.ASCII
)


class _MalformedItemError(Exception):
    """The stored item cannot be shown. The message is a fixed slug, never item content."""


def _created_at(item: dict[str, Any]) -> tuple[str, datetime]:
    value = item.get("created_at")
    if not isinstance(value, str):
        raise _MalformedItemError("created_at")
    try:
        parsed = datetime.strptime(value, COMPLETED_AT_FORMAT).replace(tzinfo=UTC)
    except ValueError:
        raise _MalformedItemError("created_at") from None
    # strptime also accepts unpadded fields; only the exact format sorts correctly as text.
    if parsed.strftime(COMPLETED_AT_FORMAT) != value:
        raise _MalformedItemError("created_at")
    return value, parsed


def _client_status(item: dict[str, Any]) -> str:
    """The status word the other endpoints use (UPLOAD_PENDING is PENDING). Nothing else of the
    item is passed on, so messages and error codes cannot reach the list."""
    known = {SK_ATTRIBUTE: item[SK_ATTRIBUTE], STATUS_ATTRIBUTE: item.get(STATUS_ATTRIBUTE)}
    try:
        return str(outcome_from_item(known).body["status"])
    except InternalError:
        raise _MalformedItemError("status") from None


def _servers_total(item: dict[str, Any]) -> int | None:
    """The server count of a completed assessment, or None when it is not known."""
    summary = item.get("summary")
    if item.get(STATUS_ATTRIBUTE) != AssessmentStatus.COMPLETED or not isinstance(summary, dict):
        return None
    value = summary.get("servers_total")
    if not isinstance(value, Decimal) or not value.is_finite() or value < 0:
        return None
    return int(value) if value == value.to_integral_value() else None


def _row(item: dict[str, Any], cutoff: datetime) -> dict[str, Any] | None:
    """The public row of one item, or None when it is older than the window."""
    created_at, created = _created_at(item)
    if created < cutoff:
        return None
    assessment_id = assessment_id_of(item[SK_ATTRIBUTE])
    if not _ASSESSMENT_ID.fullmatch(assessment_id):
        raise _MalformedItemError("assessment_id")
    file_name = item.get("file_name")
    if not isinstance(file_name, str) or not 1 <= len(file_name) <= MAX_FILE_NAME_LENGTH:
        raise _MalformedItemError("file_name")
    return {
        "assessment_id": assessment_id,
        "file_name": file_name,
        "created_at": created_at,
        "status": _client_status(item),
        "servers_total": _servers_total(item),
        "kind": kind_of(item),
        "connected": CONNECTION_ATTRIBUTE in item,
    }


def list_recent_assessments(
    *, repo: TenantRepository, deadline: Deadline, logger: Any
) -> dict[str, Any]:
    now = utc_now()
    cutoff = now - timedelta(days=WINDOW_DAYS)
    rows: list[dict[str, Any]] = []
    malformed: Counter[str] = Counter()
    start_after: str | None = None
    for _ in range(MAX_PAGES):
        deadline.check()
        page = repo.query(assessment_sk(""), limit=MAX_QUERY_LIMIT, start_after_sk=start_after)
        for item in page.items:
            if past_ttl(item, now):
                continue
            try:
                row = _row(item, cutoff)
            except _MalformedItemError as error:
                malformed[str(error)] += 1
                continue
            if row is not None:
                rows.append(row)
        start_after = page.next_start_after_sk
        if start_after is None:
            break

    # Newest first; assessments created in the same second are ordered by id, so that the order
    # is the same on every call. The second sort is stable and keeps the first one's order.
    rows.sort(key=lambda row: row["assessment_id"])
    rows.sort(key=lambda row: row["created_at"], reverse=True)

    page_cap_hit = start_after is not None
    row_cap_hit = len(rows) > MAX_ROWS
    if malformed:
        logger.warning("history_items_skipped", reasons=dict(malformed))
    if page_cap_hit or row_cap_hit:
        logger.warning("history_truncated", page_cap_hit=page_cap_hit, row_cap_hit=row_cap_hit)
    return {
        "window_days": WINDOW_DAYS,
        "truncated": page_cap_hit or row_cap_hit,
        "assessments": rows[:MAX_ROWS],
    }
