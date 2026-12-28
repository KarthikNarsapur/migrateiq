"""The PDF and the CSV of an Azure to AWS assessment. Pure: no AWS, no I/O.

Input is the result document the worker stores; docs/azure-assessment-api.md has its fields and
docs/reports.md what both files show. Names in it come from the customer's file. Every text goes
through the same functions as in core/report.py, which make a hostile one harmless (CLAUDE.md
rule 6): `_pdf_literal` for the PDF and `_csv_cell` for the CSV.

CLAUDE.md rule 13: without the customer's own bill as the source, and the AWS Price List for the
comparison, `build_azure_reports` raises ReportRefusedError. The same goes for an estimate, whose
Azure side is list prices, without Microsoft's own as their source.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, NamedTuple

from migrateiq.core import azure_words as words
from migrateiq.core.account_report import (
    INCOMPLETE,
    MAX_PDF_RESOURCES,
    NOT_KNOWN,
    NOT_PRICED,
    UNREADABLE_LETTERS,
    _bullets,
    _Cells,
    _cost_table,
    _cut,
    _day,
    _figure,
    _is_zero,
    _join,
    _month,
    _section,
    _table,
    _usd,
)
from migrateiq.core.pricing import AWS_PRICE_LIST_SOURCE, AZURE_COST_SOURCE, AZURE_RETAIL_SOURCE
from migrateiq.core.regions import region_label
from migrateiq.core.report import (
    MARGIN,
    ReportRefusedError,
    Reports,
    _assemble,
    _Column,
    _csv_bytes,
    _Pages,
    _pairs,
    _paragraph,
    _with_footers,
)

KIND = "azure_estate"
MAX_PDF_NAMES = 5  # of the subscriptions with one warning
SERVERS_ONLY = "Servers only"  # a Savings Plan price

PREVIEW = (
    "These figures have not yet been checked against a real Azure bill. Check them before you use"
    " them for a decision."
)
TODAY = (
    "This is the real cost of last month in Azure, without tax, support plans and credits. Costs in"
    " different currencies are never added up."
)
HOURS = (
    "Today's cost is for a real month of 28 to 31 days. AWS prices are for a month of 730 hours,"
    " which is a little more than 30 days."
)
NO_COST = "The file has no cost, so there is no cost of today to show."
SEE_WARNINGS = "Some costs have a warning. The part about what was read from Azure has them."
ONLY_COMPARED = (
    "The saving counts only items that have both a cost in Azure and an AWS price for the same"
    " thing. It is not the saving of the whole bill."
)
NO_PLAN_TOTAL = (
    "At least one server has no Savings Plan price in our list, so there is no total with Savings"
    " Plans."
)
SAVINGS_PLAN = (
    "The figures with a Savings Plan are for one that lasts one year, with no payment at the start."
    " It is for servers only. Everything else counts at its on-demand price."
)
ALL_PRICED = (
    "These two also have items that are not compared. So never subtract them from today's cost."
)
SHARES = (
    "Compared, not compared and not analysed add up to the total. The share is the compared part of"
    " what we analysed. This total comes from another list of Azure than the one above, so it can"
    " differ a little. Each amount is rounded to cents, so a sum can differ by a few cents."
)
NOT_COMPARED = "An item with several reasons counts in each of them."
ALL_COMPARED = "Every item is compared."
NOT_ANALYSED = (
    "These costs belong to no server, disk, database or storage account in the file, or are for"
    " something that we do not compare. They are in today's cost, and in no saving."
)
ALL_ANALYSED = "There is no cost that we did not analyse."
ITEMS = (
    "The most expensive ones come first. An ID starts with that of its subscription, such as s1."
    " AWS amounts are for a month."
)
HIDDEN = (
    "Azure gives no error for what the person who ran the script may not see. If their role covers"
    " only a part of a subscription, things are missing here and nothing marks them as missing."
    " Compare these numbers with what you expect."
)
DATA = "An upper estimate for one copy: disks and databases count at their full size."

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


# ---------------------------------------------------------------------------
# Words and figures, for both files
# ---------------------------------------------------------------------------


def _say(move: Mapping[str, Any] | None, text: str) -> str:
    """The words for a bill, or those for an estimate."""
    # A result from before there were estimates does not have the field.
    if move is None or move.get("azure_prices_as_of") is None:
        return text
    return ESTIMATE.get(text, text)


def _estimate(move: Mapping[str, Any]) -> list[str]:
    """What has to stand before the figures of an estimate. Nothing for a bill."""
    if move.get("azure_prices_as_of") is None:
        return []
    return [
        "This is an estimate. The file has no cost, so the Azure side is Microsoft's public list"
        f" prices of {_day(move['azure_prices_as_of'])}, for a month of 730 hours. It is not what"
        " you pay. Discounts, reservations, savings plans, disk operations, storage requests,"
        " backups and network traffic are not in it."
    ]


def _money(currency: str, amount: str | None) -> str:
    return NOT_KNOWN if amount is None else f"{currency} {_figure(amount, NOT_KNOWN)}"


def _percent(share: str | None, compared: str | None) -> str:
    """The share is rounded down, so a zero can still be a little."""
    if share is None:
        return NOT_KNOWN
    if Decimal(share) == 0 and compared is not None and Decimal(compared) > 0:
        return "less than 1%"
    return f"{Decimal(share):.0%}"


def _when(azure: Mapping[str, Any]) -> str:
    return "" if azure["month"] is None else f", {_month(azure)}"


def _today_notes(azure: Mapping[str, Any]) -> list[str]:
    """What has to stand beside today's cost."""
    subscriptions = azure["subscriptions"]
    missing = sum(one["cost_status"] not in ("available", "no_data") for one in subscriptions)
    without = ""
    if missing and azure["cost"]:
        without = (
            f"This is without {missing:,} of {len(subscriptions):,} subscriptions, whose cost is"
            " not known."
        )
    warned = any(one["warnings"] for one in subscriptions)
    return [
        note
        for note in (
            TODAY if azure["cost"] else NO_COST,
            without,
            SEE_WARNINGS if warned else "",
            "" if azure["complete"] else INCOMPLETE,
        )
        if note
    ]


def _saving(move: Mapping[str, Any], field: str) -> str:
    """Below zero it says that AWS costs more, in words."""
    amount, today = move["comparison"][field], move["comparison"]["today_usd"]
    if amount is None:
        return NOT_KNOWN
    saving = Decimal(amount)
    if not saving:
        return "None: AWS costs the same"
    share = ""
    if today is not None and Decimal(today) > 0:
        share = f", {abs(saving) / Decimal(today):.1%} {_say(move, "of today's cost")}"
    if saving < 0:
        return f"None: AWS costs USD {-saving:,f} more{share}"
    return f"USD {saving:,f}{share}"


def _unsure(compared: Mapping[str, Any]) -> str:
    """How much of the compared cost has an AWS price with low confidence."""
    amount, today = compared["low_confidence_usd"], compared["today_usd"]
    if amount is None or today is None:
        return NOT_KNOWN
    if not Decimal(amount):
        return "None of it"
    share = f", {Decimal(amount) / Decimal(today):.1%} of it" if Decimal(today) > 0 else ""
    return f"{_usd(amount, NOT_KNOWN)}{share}"


def _no_saving(compared: Mapping[str, Any]) -> str:
    code = compared["no_saving"]
    if code is None:
        return ""
    return f"We state no saving. {words.NO_SAVING.get(code, words.OTHER_NO_SAVING)}"


def _no_move(azure: Mapping[str, Any]) -> str:
    code = azure["move_unavailable"]
    reason = words.MOVE_UNAVAILABLE.get(code, words.OTHER_MOVE_UNAVAILABLE)
    return f"There is no comparison with AWS to show. {reason}"


def _without_price(move: Mapping[str, Any]) -> str:
    if not move["not_compared"]:
        return ""
    both, count = _say(move, ALL_PRICED), move["without_aws_price"]
    if not count:
        return both
    items = "1 item has" if count == 1 else f"{count:,} items have"
    return f"{both} {items} no AWS price and {'is' if count == 1 else 'are'} not in them."


def _prices(azure: Mapping[str, Any]) -> str:
    return (
        f"AWS prices of {_day(azure['move']['prices_as_of'])} for"
        f" {region_label(azure['target_region'])}, at public list prices."
    )


def _price_notes(azure: Mapping[str, Any]) -> list[str]:
    move = azure["move"]
    compared = move["comparison"]
    notes = [_prices(azure), _say(move, HOURS), _say(move, ONLY_COMPARED)]
    if compared["items"]:
        no_plan = compared["aws_savings_plan"] is None and compared["aws_on_demand"] is not None
        notes.append(NO_PLAN_TOTAL if no_plan else SAVINGS_PLAN)
    return notes


def _target(one: Mapping[str, Any]) -> tuple[str, ...]:
    """The service, and the type if there is one."""
    service = words.AWS_SERVICE.get(one["kind"], words.OTHER_AWS_SERVICE)
    target = one["target"]
    if target is None:
        # S3 has no type, and is the match only when there is a price.
        return ("No AWS match",) if one["aws_on_demand"] is None else (service,)
    count = f"{one['count']:,} x " if one["count"] != 1 else ""
    return (service, f"{count}{target}", *(("Multi-AZ",) if one["multi_az"] else ()))


def _with_plan(one: Mapping[str, Any]) -> str | None:
    """None when it should have a price and has none."""
    amount: str | None = one["aws_savings_plan"]
    if amount is None and one["kind"] not in ("servers", "scale_sets"):
        return SERVERS_ONLY
    return amount


def _confidence(one: Mapping[str, Any]) -> str:
    """Of the AWS price, so without one there is none."""
    if one["aws_on_demand"] is None:
        return ""
    return words.CONFIDENCE.get(one["confidence"], words.OTHER_CONFIDENCE)


def _reasons(one: Mapping[str, Any]) -> str:
    # Several unknown codes have one text.
    return _join(*dict.fromkeys(words.REASON.get(c, words.OTHER_REASON) for c in one["reasons"]))


def _notes(one: Mapping[str, Any]) -> str:
    return _join(*dict.fromkeys(words.NOTE.get(c, words.OTHER_NOTE) for c in one["notes"]))


def _unread(one: Mapping[str, Any]) -> str:
    return ", ".join(
        dict.fromkeys(words.UNREAD.get(part, words.OTHER_UNREAD) for part in one["unread"])
    )


def _subscription_facts(one: Mapping[str, Any]) -> list[str]:
    """The sentences about one subscription. None when all is well."""
    facts = []
    if one["unread"]:
        facts.append(f"Not read, or only in part: {_unread(one)}.")
    if one["cost_status"] != "available":
        facts.append(words.COST_STATUS.get(one["cost_status"], words.OTHER_COST_STATUS))
    facts += [words.WARNING.get(code, words.OTHER_WARNING) for code in one["warnings"]]
    return list(dict.fromkeys(facts))


def _data_rows(azure: Mapping[str, Any]) -> list[tuple[str, str]]:
    """What was not read, or has no size, is in no amount. So a 0 is then not a known one."""
    data = azure["move"]["data"]
    unread = {part for one in azure["subscriptions"] for part in one["unread"]}

    def size(field: str, part: str) -> str:
        # The result does not say which kind the unknown sizes are of. A disk always has one.
        unsized = data["unknown_sizes"] and part != "disks" and azure["counts"][part]
        amount: str | None = data[field]
        if amount is None or ((part in unread or unsized) and _is_zero(amount)):
            return NOT_KNOWN
        return amount

    rows = [
        ("Disks", size("disks_gb", "disks")),
        ("Databases", size("databases_gb", "databases")),
        ("Blobs", size("blobs_gb", "storage_accounts")),
    ]
    total = data["total_gb"]
    incomplete = any(amount == NOT_KNOWN for _, amount in rows)
    known = total is not None and not (incomplete and _is_zero(total))
    return [*rows, ("Total", total if known else NOT_KNOWN)]


def _data_notes(azure: Mapping[str, Any]) -> list[str]:
    unknown = azure["move"]["data"]["unknown_sizes"]
    parts = ("disks", "databases", "storage_accounts")
    unread = {part for one in azure["subscriptions"] for part in one["unread"]}
    missing = ", ".join(words.UNREAD[part] for part in parts if part in unread)
    notes = [DATA]
    if unknown:
        notes.append(f"Without {unknown:,} {'item' if unknown == 1 else 'items'} of unknown size.")
    if missing:
        notes.append(f"Without what could not be read of: {missing}.")
    return notes


def _not_priced(move: Mapping[str, Any]) -> list[str]:
    texts = (words.NOT_PRICED.get(code, words.OTHER_NOT_PRICED) for code in move["not_priced"])
    return list(dict.fromkeys(texts))


def _counts(azure: Mapping[str, Any]) -> list[tuple[str, int]]:
    """A scale set is counted once, whatever its number of servers."""
    return [(names[1], azure["counts"][kind]) for kind, names in words.KIND.items()]


_PARTS = (
    ("Compared", "compared"),
    ("Not compared", "not_compared"),
    ("Not analysed", "not_analysed"),
)


# ---------------------------------------------------------------------------
# CSV
# ---------------------------------------------------------------------------


class _Row(NamedTuple):
    """One line of the CSV. Amounts have no thousands separator."""

    section: str
    item: str = ""
    id: str = ""
    region: str = ""
    detail: str = ""
    count: int | str = ""
    size: str = ""
    currency: str = ""
    today: str = ""
    today_usd: str = ""
    on_demand: str = ""
    plan: str = ""
    saving: str = ""
    saving_plan: str = ""
    compared: str = ""
    confidence: str = ""
    reasons: str = ""
    notes: str = ""
    resources: str = ""


CSV_COLUMNS = _Row(
    "Section",
    "Item",
    "ID",
    "Region",
    "Detail",
    "Count",
    "Size (GB)",
    "Currency",
    "Today (last month, in the currency)",
    "Today (last month, USD)",
    "AWS on demand (USD a month)",
    "AWS with Savings Plan (USD a month)",
    "Saving on demand (USD a month)",
    "Saving with Savings Plan (USD a month)",
    "Compared",
    "Confidence",
    "Why not compared",
    "Notes",
    "Azure resources",
)


def _csv_rows(azure: Mapping[str, Any], assessment_id: str, generated: str) -> Iterator[_Row]:
    move = azure["move"]
    yield CSV_COLUMNS._replace(
        today=_say(move, CSV_COLUMNS.today), today_usd=_say(move, CSV_COLUMNS.today_usd)
    )
    yield _Row("Report", "Preview", notes=PREVIEW)
    yield _Row("Report", "Assessment", assessment_id)
    yield _Row("Report", "Generated", detail=generated)
    yield _Row("Report", "Azure estate", detail=azure["label"])
    yield _Row("Report", "Read on", detail=azure["collected_at"])
    yield _Row("Report", "AWS Region to move to", detail=region_label(azure["target_region"]))
    section = "Today's cost"
    month = "" if azure["month"] is None else _month(azure)
    for one in azure["cost"]:
        yield _Row(
            section,
            "Total",
            detail=month,
            currency=one["currency"],
            today=one["total"] or NOT_KNOWN,
        )
    if not azure["cost"]:
        yield _Row(section, "Total", today=NOT_KNOWN)
    for note in _today_notes(azure):
        yield _Row(section, notes=note)
    if move:
        yield from _csv_comparison(azure)
        yield from _csv_items(move)
    else:
        yield _Row("Comparison", notes=_no_move(azure))
    yield from _csv_read(azure)
    if move:
        for label, size in _data_rows(azure):
            yield _Row("Data to move", label, size=size)
        for note in _data_notes(azure):
            yield _Row("Data to move", notes=note)
        for text in _not_priced(move):
            yield _Row("Not in any AWS price here", notes=text)
    for one in azure["cost"]:
        for service in one["by_service"]:
            yield _Row(
                "Cost by Azure service",
                service["name"],
                detail=month,
                currency=one["currency"],
                today=service["amount"] or NOT_KNOWN,
            )


def _csv_comparison(azure: Mapping[str, Any]) -> Iterator[_Row]:
    move = azure["move"]
    section, compared = "Comparison", move["comparison"]
    for note in _estimate(move):
        yield _Row(section, notes=note)
    if compared["items"]:
        yield _Row(
            section,
            "Compared items",
            count=compared["items"],
            today_usd=compared["today_usd"] or NOT_KNOWN,
            on_demand=compared["aws_on_demand"] or NOT_PRICED,
            plan=compared["aws_savings_plan"] or NOT_PRICED,
            saving=compared["saving_on_demand"] or NOT_KNOWN,
            saving_plan=compared["saving_savings_plan"] or NOT_KNOWN,
            notes=_no_saving(compared) or _saving_words(move),
        )
        yield _Row(
            section,
            _say(move, "Part of today's cost with an unsure AWS price"),
            today_usd=compared["low_confidence_usd"] or NOT_KNOWN,
            confidence=words.CONFIDENCE["low"],
        )
    else:
        yield _Row(section, "Compared items", count=0, notes=_no_saving(compared))
    yield _Row(
        section,
        "All items with an AWS price",
        on_demand=move["aws_on_demand"] or NOT_PRICED,
        plan=move["aws_savings_plan"] or NOT_PRICED,
        notes=_without_price(move),
    )
    for note in _price_notes(azure):
        yield _Row(section, notes=note)
    section = _say(move, "Parts of today's cost")
    for one in move["totals"]:
        currency = one["currency"]
        yield _Row(section, "Total", currency=currency, today=one["total"] or NOT_KNOWN)
        for label, field in _PARTS:
            part = _percent(one["compared_share"], one["compared"])
            share = f"{_say(move, 'Share of the cost that we analysed')}: {part}."
            yield _Row(
                section,
                label,
                currency=currency,
                today=one[field] or NOT_KNOWN,
                notes=share if field == "compared" else "",
            )
    yield _Row(section, notes=_say(move, SHARES))
    section = "Not compared, by reason"
    for one in move["not_compared"]:
        yield _Row(
            section,
            words.KIND.get(one["kind"], words.OTHER_KIND)[1],
            count=one["items"],
            reasons=words.REASON.get(one["reason"], words.OTHER_REASON),
        )
    yield _Row(section, notes=NOT_COMPARED if move["not_compared"] else ALL_COMPARED)
    section = "Not analysed"
    for one in move["not_analysed"]:
        yield _Row(
            section, one["category"], currency=one["currency"], today=one["amount"] or NOT_KNOWN
        )
    yield _Row(section, notes=NOT_ANALYSED if move["not_analysed"] else _say(move, ALL_ANALYSED))


def _csv_items(move: Mapping[str, Any]) -> Iterator[_Row]:
    section, items = "Item", move["items"]
    for one in items:
        named = one["resources"]
        more = one["resources_count"] - len(named)
        yield _Row(
            section,
            words.KIND.get(one["kind"], words.OTHER_KIND)[0],
            one["id"],
            one["region"],
            ", ".join(_target(one)),
            one["count"],
            currency=one["currency"] or "",
            today=one["today"] or NOT_KNOWN,
            today_usd=one["today_usd"] or NOT_KNOWN,
            on_demand=one["aws_on_demand"] or NOT_PRICED,
            plan=_with_plan(one) or NOT_PRICED,
            compared="No" if one["reasons"] else "Yes",
            confidence=_confidence(one),
            reasons=_reasons(one),
            notes=_join(
                _notes(one),
                f"It has {more:,} more resources, whose IDs are not here." if more else "",
            ),
            resources="; ".join(named),
        )
    left_out = move["items_count"] - len(items)
    if left_out:
        text = f"The result holds {len(items):,} of {move['items_count']:,} items. The others are"
        yield _Row(section, "More items", count=left_out, notes=f"{text} not in this file.")


def _csv_read(azure: Mapping[str, Any]) -> Iterator[_Row]:
    for one in azure["subscriptions"]:
        facts = _join(*_subscription_facts(one))
        yield _Row("Subscription", one["name"], one["key"], notes=facts)
    for label, count in _counts(azure):
        yield _Row("What the file holds", label, count=count)
    yield _Row("What the file holds", notes=HIDDEN)


def _saving_words(move: Mapping[str, Any]) -> str:
    """So that a figure below zero is not read as a saving."""
    return _join(
        f"On demand: {_saving(move, 'saving_on_demand')}.",
        f"With a Savings Plan: {_saving(move, 'saving_savings_plan')}.",
    )


# ---------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------

_TOTALS = (
    _Column("Currency", 55),
    _Column("Total", 95, True, 3),
    _Column("Compared", 95, True, 3),
    _Column("Not compared", 95, True, 3),
    _Column("Not analysed", 95, True, 3),
    _Column("Share compared", 80, True),
)
_NOT_COMPARED = (
    _Column("Kind", 100),
    _Column("Why", 355, lines=3),
    _Column("Items", 60, True),
)
_ITEMS = (
    _Column("Azure resource", 157, lines=4),
    _Column("AWS match", 88, lines=2),
    _Column("Today", 70, True, 2),
    _Column("Today (USD)", 62, True, 2),
    _Column("AWS (USD)", 62, True, 2),
    _Column("Savings Plan (USD)", 76, True, 2),
)
_SUBSCRIPTIONS = (
    _Column("Subscription", 225, lines=3),
    _Column("ID", 40),
    _Column("Cost", 60),
    _Column("Not read, or only in part", 190, lines=4),
)
# A title, the text below it and the first rows of its table stay on one page.
_START = 160


def _layout(azure: Mapping[str, Any], assessment_id: str, generated: str) -> list[list[str]]:
    move = azure["move"]
    pages = _Pages()
    pages.text(MARGIN, b"MigrateIQ Azure to AWS assessment", 16, bold=True)
    pages.advance(24)
    collected = azure["collected_at"]
    _pairs(
        pages,
        [
            ("Azure estate", azure["label"]),
            ("Read on", f"{_day(collected)}, {collected[11:16]} UTC"),
            ("AWS Region to move to", region_label(azure["target_region"])),
            ("Assessment", assessment_id),
            ("Generated", generated),
        ],
    )
    pages.advance(4)
    _paragraph(pages, UNREADABLE_LETTERS)
    _section(pages, "Preview")
    _paragraph(pages, PREVIEW)
    _section(pages, f"Today's cost{_when(azure)}")
    costs = [
        (f"Total in {c['currency']}", _money(c["currency"], c["total"])) for c in azure["cost"]
    ]
    _pairs(pages, costs or [("Total", NOT_KNOWN)])
    pages.advance(4)
    _bullets(pages, _today_notes(azure))
    if move:
        _comparison(pages, azure)
        _left_out(pages, move)
        _items(pages, move)
    else:
        _section(pages, "The comparison with AWS")
        _paragraph(pages, _no_move(azure))
    _read(pages, azure)
    if move:
        _section(pages, "Data to move")
        rows = _data_rows(azure)
        _pairs(pages, [(name, _gigabytes(size)) for name, size in rows])
        pages.advance(4)
        _bullets(pages, _data_notes(azure))
        _section(pages, "Not in any AWS price here")
        _bullets(pages, _not_priced(move))
    for one in azure["cost"]:
        if one["by_service"]:
            _section(pages, f"Cost by Azure service in {one['currency']}{_when(azure)}")
            _amounts(pages, "Azure service", "name", one["currency"], one["by_service"])
    return _with_footers(pages, assessment_id)


def _gigabytes(size: str) -> str:
    return size if size == NOT_KNOWN else f"{_figure(size, NOT_KNOWN)} GB"


def _amounts(
    pages: _Pages, title: str, field: str, currency: str, rows: Sequence[Mapping[str, Any]]
) -> None:
    """A list of costs in one currency. The result has at most 50, and the rest as one."""
    table = (_Column(title, 400, lines=2), _Column(f"Cost ({currency})", 115, True, 3))
    _cost_table(
        pages,
        table,
        rows,
        len(rows),
        lambda one: (one[field], _figure(one["amount"], NOT_KNOWN)),
        currency,
    )


def _comparison(pages: _Pages, azure: Mapping[str, Any]) -> None:
    move = azure["move"]
    compared = move["comparison"]
    _section(pages, "The comparison with AWS, a month")
    for note in _estimate(move):
        _paragraph(pages, note)
        pages.advance(4)
    if _no_saving(compared):
        _paragraph(pages, _no_saving(compared))
        pages.advance(4)
    if compared["items"]:
        rows = [
            ("Items that we compared", f"{compared['items']:,}"),
            (_say(move, "Their cost today"), _usd(compared["today_usd"], NOT_KNOWN)),
            ("The same on AWS, on demand", _usd(compared["aws_on_demand"], NOT_PRICED)),
            ("The same on AWS, with Savings Plans", _usd(compared["aws_savings_plan"], NOT_PRICED)),
        ]
        if compared["no_saving"] is None:
            rows += [
                ("Saving, on demand", _saving(move, "saving_on_demand")),
                ("Saving, with Savings Plans", _saving(move, "saving_savings_plan")),
            ]
        unsure = _say(move, "Part of their cost today with an unsure AWS price")
        rows.append((unsure, _unsure(compared)))
        _pairs(pages, rows)
        pages.advance(4)
    if move["totals"]:
        table = [
            (
                (
                    one["currency"],
                    *(_figure(one[f], NOT_KNOWN) for f in ("total", *(f for _, f in _PARTS))),
                    _percent(one["compared_share"], one["compared"]),
                ),
                "",
            )
            for one in _cut(pages, move["totals"], len(move["totals"]), "first")
        ]
        _table(pages, _TOTALS, table)
        _paragraph(pages, _say(move, SHARES))
        pages.advance(4)
    _bullets(pages, _price_notes(azure))
    _pairs(
        pages,
        [
            ("All items with an AWS price, on demand", _usd(move["aws_on_demand"], NOT_PRICED)),
            (
                "All items with an AWS price, with Savings Plans",
                _usd(move["aws_savings_plan"], NOT_PRICED),
            ),
        ],
    )
    pages.advance(4)
    _paragraph(pages, _without_price(move))


def _left_out(pages: _Pages, move: Mapping[str, Any]) -> None:
    pages.ensure(_START)
    _section(pages, "What is not compared, and why")
    found = move["not_compared"]
    if found:
        _paragraph(pages, NOT_COMPARED)
        pages.advance(4)
        rows = [
            (
                (
                    words.KIND.get(one["kind"], words.OTHER_KIND)[1],
                    words.REASON.get(one["reason"], words.OTHER_REASON),
                    f"{one['items']:,}",
                ),
                "",
            )
            for one in _cut(pages, found, len(found), "first")
        ]
        _table(pages, _NOT_COMPARED, rows)
    else:
        _paragraph(pages, ALL_COMPARED)
    pages.ensure(_START)
    _section(pages, "What we did not analyse")
    by_currency: dict[str, list[Mapping[str, Any]]] = {}
    for one in move["not_analysed"]:
        by_currency.setdefault(one["currency"], []).append(one)
    _paragraph(pages, NOT_ANALYSED if by_currency else _say(move, ALL_ANALYSED))
    for currency, costs in by_currency.items():
        pages.advance(4)
        _amounts(pages, "Azure category", "category", currency, costs)


def _item_row(one: Mapping[str, Any]) -> tuple[_Cells, str]:
    today = NOT_KNOWN if one["today"] is None else _money(one["currency"] or "", one["today"])
    plan = _with_plan(one)
    confidence = _confidence(one)
    cells: _Cells = (
        (words.KIND.get(one["kind"], words.OTHER_KIND)[0], one["id"], one["region"]),
        (*_target(one), *((f"Confidence: {confidence.lower()}",) if confidence else ())),
        today,
        _figure(one["today_usd"], NOT_KNOWN),
        _figure(one["aws_on_demand"], NOT_PRICED),
        plan if plan == SERVERS_ONLY else _figure(plan, NOT_PRICED),
    )
    named, count = one["resources"][:MAX_PDF_RESOURCES], one["resources_count"]
    more = f" and {count - len(named):,} more" if count > len(named) else ""
    reasons = _reasons(one)
    below = _join(
        f"Not compared: {reasons}" if reasons else "",
        _notes(one),
        f"It stands for {count:,} resources: {', '.join(named)}{more}." if count > 1 else "",
    )
    return cells, below


def _items(pages: _Pages, move: Mapping[str, Any]) -> None:
    pages.ensure(_START)
    _section(pages, "The items")
    _paragraph(pages, _say(move, ITEMS))
    pages.advance(4)
    shown = _cut(pages, move["items"], move["items_count"], "first")
    table = [replace(column, title=_say(move, column.title)) for column in _ITEMS]
    _table(pages, table, map(_item_row, shown))


def _read(pages: _Pages, azure: Mapping[str, Any]) -> None:
    subscriptions = azure["subscriptions"]
    _section(pages, "What was read from Azure")
    _pairs(pages, [(label, f"{count:,}") for label, count in _counts(azure)])
    pages.advance(4)
    _paragraph(pages, HIDDEN)
    pages.advance(4)
    concerned: dict[str, list[str]] = {}
    for one in subscriptions:
        for fact in _subscription_facts(one):
            concerned.setdefault(fact, []).append(f"{one['name']} ({one['key']})")
    _bullets(pages, (f"{fact} {_named(names)}" for fact, names in concerned.items()))
    # Those with something to know come first, because the PDF can leave out the last ones.
    ordered = sorted(subscriptions, key=lambda one: not _subscription_facts(one))
    pages.ensure(_START / 2)
    rows = [
        (
            (
                one["name"],
                one["key"],
                "Read" if one["cost_status"] == "available" else NOT_KNOWN,
                _unread(one) or "Nothing",
            ),
            "",
        )
        for one in _cut(pages, ordered, len(ordered), "first")
    ]
    _table(pages, _SUBSCRIPTIONS, rows)


def _named(names: Sequence[str]) -> str:
    more = len(names) - MAX_PDF_NAMES
    text = ", ".join(names[:MAX_PDF_NAMES]) + (f" and {more:,} more" if more > 0 else "")
    return f"This is about {text}."


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def _require_presentable(document: Mapping[str, Any]) -> None:
    """Rule 13, checked before anything else is read."""
    if (
        document.get("kind") != KIND
        or document.get("customer_presentable") is not True
        or document.get("pricing_source") != AZURE_COST_SOURCE
        or (
            (move := document["azure"]["move"]) is not None
            and document.get("advice_pricing_source") != AWS_PRICE_LIST_SOURCE
        )
        or (
            move is not None
            and move.get("azure_prices_as_of") is not None
            and document.get("azure_pricing_source") != AZURE_RETAIL_SOURCE
        )
    ):
        raise ReportRefusedError("not_customer_presentable")


def build_azure_reports(
    document: Mapping[str, Any],
    *,
    generated_at: datetime,
    on_progress: Callable[[], None] = lambda: None,
) -> Reports:
    """Both files, or ReportRefusedError for a result that may not be shown to a customer.

    `on_progress` is called between the steps. Whatever it raises is not caught.
    """
    _require_presentable(document)
    azure, assessment_id = document["azure"], document["assessment_id"]
    generated = f"{generated_at.astimezone(UTC):%Y-%m-%d %H:%M UTC}"
    title = f"MigrateIQ Azure to AWS assessment {assessment_id}"
    pdf = _assemble(_layout(azure, assessment_id, generated), title)
    on_progress()
    return Reports(pdf=pdf, csv=_csv_bytes(_csv_rows(azure, assessment_id, generated)))
