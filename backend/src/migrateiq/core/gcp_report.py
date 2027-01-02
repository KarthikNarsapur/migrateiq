"""The PDF and the CSV of a Google Cloud to AWS assessment. Pure: no AWS, no I/O.

Input is the result document the worker stores; docs/gcp-assessment-api.md has its fields and
docs/reports.md what both files show. The layout is in core/estate_report.py, and the words that are
only for Google Cloud are here and in core/gcp_words.py.

CLAUDE.md rule 13: without the customer's own bill as the source, and the AWS Price List for the
comparison, `build_gcp_reports` raises ReportRefusedError. There are no estimates yet, so a result
with a date of Google's list prices is refused too.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from migrateiq.core import gcp_words
from migrateiq.core.estate_report import EstateWords, build_estate_reports
from migrateiq.core.pricing import GCP_COST_SOURCE
from migrateiq.core.report import Reports

PREVIEW = (
    "These figures have not yet been checked against a real Google Cloud bill. Check them before"
    " you use them for a decision."
)
TODAY = (
    "This is the cost of last month in Google Cloud, from the bill in the file, after all"
    " lasting discounts. Tax is not in it, and one-time credits are not taken off, because they"
    " end. Costs in different currencies are never added up. The comparison is in USD, at the"
    " rate that Google used in the bill."
)
SEE_WARNINGS = "Some costs have a warning. The part about what was read from Google Cloud has them."
ONLY_COMPARED = (
    "The saving counts only items that have both a cost in Google Cloud and an AWS price for the"
    " same thing. It is not the saving of the whole bill."
)
SHARES = (
    "Compared, not compared and not analysed add up to the total, which is today's cost from above."
    " The share is the compared part of what we analysed. Commitment fees that we cannot give to a"
    " resource make it smaller. Each amount is rounded to cents, so a sum can differ by a few"
    " cents."
)
NOT_ANALYSED = (
    "These costs belong to no item in the file, or are for something that we do not compare, such"
    " as network traffic and backups. They are in today's cost, and in no saving."
)
ITEMS = (
    "The most expensive ones come first. An ID starts with that of its project, such as p1. AWS"
    " amounts are for a month."
)
HIDDEN = (
    "Projects that the person who ran the script may not see are missing here, and nothing marks"
    " them as missing. Compare these numbers with what you expect."
)
DATA_OUT = (
    "Google can charge for sending this data out. It waives that cost only for a customer"
    " who leaves and ends the agreement for the service, only on request, and only within a time"
    " limit. Ask Google before you begin."
)

_WORDS = EstateWords(
    code="gcp",
    cloud="Google Cloud",
    place="project",
    payer="billing account",
    cost_source=GCP_COST_SOURCE,
    # The place for the estimate at Google's list prices (stage 4 of docs/phase-3-plan.md), with its
    # note and its words.
    list_source=None,
    estimate_note="",
    estimate={},
    codes=gcp_words,
    data=(
        ("Disks", "disks_gb", ("disks",)),
        (
            "Databases",
            "databases_gb",
            ("sql_instances", "alloydb_clusters", "alloydb", "spanner_instances", "storage_used"),
        ),
        ("Buckets", "buckets_gb", ("buckets", "storage_used")),
    ),
    preview=PREVIEW,
    today=TODAY,
    see_warnings=SEE_WARNINGS,
    only_compared=ONLY_COMPARED,
    shares=SHARES,
    not_analysed=NOT_ANALYSED,
    items=ITEMS,
    hidden=HIDDEN,
    no_cost=(),
    data_notes=(DATA_OUT,),
)


def build_gcp_reports(
    document: Mapping[str, Any],
    *,
    generated_at: datetime,
    on_progress: Callable[[], None] = lambda: None,
    connected: bool = False,
) -> Reports:
    """Both files, or ReportRefusedError for a result that may not be shown to a customer."""
    return build_estate_reports(
        document,
        _WORDS,
        generated_at=generated_at,
        on_progress=on_progress,
        connected=connected,
    )
