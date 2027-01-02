"""The PDF and the CSV of an Azure to AWS assessment. Pure: no AWS, no I/O.

Input is the result document the worker stores; docs/azure-assessment-api.md has its fields and
docs/reports.md what both files show. The layout is in core/estate_report.py, and the words that are
only for Azure are here and in core/azure_words.py.

CLAUDE.md rule 13: without the customer's own bill as the source, and the AWS Price List for the
comparison, `build_azure_reports` raises ReportRefusedError. The same goes for an estimate, whose
Azure side is list prices, without Microsoft's own as their source.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from migrateiq.core import azure_words, estate_report
from migrateiq.core.estate_report import (  # noqa: F401 - the tests read the rest here
    ALL_ANALYSED,
    ALL_COMPARED,
    ALL_PRICED,
    HOURS,
    INCOMPLETE,
    NO_COST,
    NO_PLAN_TOTAL,
    NOT_COMPARED,
    SAVINGS_PLAN,
    UNREADABLE_LETTERS,
    EstateWords,
    build_estate_reports,
)
from migrateiq.core.pricing import AZURE_COST_SOURCE, AZURE_RETAIL_SOURCE
from migrateiq.core.report import Reports

PREVIEW = (
    "These figures have not yet been checked against a real Azure bill. Check them before you use"
    " them for a decision."
)
TODAY = (
    "This is the cost of last month in Azure, from the bill in the file, without tax, support"
    " plans and credits. Costs in different currencies are never added up."
)
SEE_WARNINGS = "Some costs have a warning. The part about what was read from Azure has them."
ONLY_COMPARED = (
    "The saving counts only items that have both a cost in Azure and an AWS price for the same"
    " thing. It is not the saving of the whole bill."
)
SHARES = (
    "Compared, not compared and not analysed add up to the total. The share is the compared part of"
    " what we analysed. This total comes from another list of Azure than the one above, so it can"
    " differ a little. Each amount is rounded to cents, so a sum can differ by a few cents."
)
NOT_ANALYSED = (
    "These costs belong to no server, disk, database or storage account in the file, or are for"
    " something that we do not compare. They are in today's cost, and in no saving."
)
ITEMS = (
    "The most expensive ones come first. An ID starts with that of its subscription, such as s1."
    " AWS amounts are for a month."
)
HIDDEN = (
    "Azure gives no error for what the person who ran the script may not see. If their role covers"
    " only a part of a subscription, things are missing here and nothing marks them as missing."
    " Compare these numbers with what you expect."
)

ESTIMATE_NOTE = (
    "The file has no cost, so the Azure side is Microsoft's public list prices of {day}, for a"
    " month of 730 hours. It is not what you pay. Discounts, reservations, savings plans, disk"
    " operations, storage requests, backups and network traffic are not in it."
)

# The words for a bill, and what an estimate has in their place. Any other words fit both.
ESTIMATE = {
    HOURS: (
        "Azure and AWS prices are both for a month of 730 hours, which is a little more than 30"
        " days."
    ),
    ONLY_COMPARED: (
        "The saving counts only items that have both an Azure list price and an AWS price for the"
        " same thing. It is not the saving of the whole move."
    ),
    ALL_PRICED: (
        "These two also have items that are not compared. So never subtract them from the Azure"
        " list prices."
    ),
    SHARES: (
        "Compared, not compared and not analysed add up to the total. The share is the compared"
        " part of it. Items without an Azure list price are in no amount here. Each amount is"
        " rounded to cents, so a sum can differ by a few cents."
    ),
    ALL_ANALYSED: "The file has no cost, so we cannot show what you pay for anything else.",
    ITEMS: (
        "The most expensive ones come first. An ID starts with that of its subscription, such as"
        " s1. Azure amounts are list prices. All amounts are for a month."
    ),
    "Today (last month, in the currency)": "Azure list price (a month, in the currency)",
    "Today (last month, USD)": "Azure list price (USD a month)",
    "Today": "Azure list",
    "Today (USD)": "Azure (USD)",
    "Their cost today": "Their Azure list price",
    "Part of their cost today with an unsure AWS price": (
        "Part of their Azure list price with an unsure AWS price"
    ),
    "Part of today's cost with an unsure AWS price": (
        "Part of the Azure list price with an unsure AWS price"
    ),
    "Parts of today's cost": "Parts of the Azure list price",
    "Share of the cost that we analysed": "Share of the Azure list price",
    "of today's cost": "of the Azure list price",
}

# As in the file. The tests read it here.
CSV_COLUMNS = estate_report.CSV_COLUMNS._replace(resources="Azure resources")
_WORDS = EstateWords(
    code="azure",
    cloud="Azure",
    place="subscription",
    cost_source=AZURE_COST_SOURCE,
    list_source=AZURE_RETAIL_SOURCE,
    codes=azure_words,
    data=(
        ("Disks", "disks_gb", ("disks",)),
        ("Databases", "databases_gb", ("databases",)),
        ("Blobs", "blobs_gb", ("storage_accounts",)),
    ),
    preview=PREVIEW,
    today=TODAY,
    see_warnings=SEE_WARNINGS,
    only_compared=ONLY_COMPARED,
    shares=SHARES,
    not_analysed=NOT_ANALYSED,
    items=ITEMS,
    hidden=HIDDEN,
    estimate_note=ESTIMATE_NOTE,
    estimate=ESTIMATE,
)


def build_azure_reports(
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
