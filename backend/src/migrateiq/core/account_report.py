"""The PDF and the CSV of an AWS account assessment. Pure: no AWS, no I/O.

Input is the result document the worker stores; docs/aws-assessment-api.md has its fields and what
both files show. Names in it come from the customer's file. Every text goes through the same two
functions as in core/report.py, which say how a hostile one is made harmless: `_pdf_literal` for the
PDF and `_csv_cell` for the CSV (CLAUDE.md rule 6).

CLAUDE.md rule 13: without the customer's own bill as the source, and the AWS Price List for savings
and a move, `build_account_reports` raises ReportRefusedError.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, NamedTuple

from migrateiq.core import account_words as words
from migrateiq.core.pricing import AWS_PRICE_LIST_SOURCE, COST_EXPLORER_SOURCE
from migrateiq.core.regions import region_label
from migrateiq.core.report import (
    _CONTENT_WIDTH,
    MARGIN,
    ReportRefusedError,
    Reports,
    _assemble,
    _Column,
    _csv_bytes,
    _heading,
    _Pages,
    _pairs,
    _paragraph,
    _table_header,
    _table_row,
    _with_footers,
    _wrap,
    source_note,
)

# The longest table in the PDF. The CSV has every row of the result.
MAX_PDF_ROWS = 50
MAX_PDF_RESOURCES = 5  # of one blocker
MAX_BULLET_LINES = 40

NOT_KNOWN = "Not known"
NOT_PRICED = "Not priced"
NO_CHARGE = "No charge"

_NEW_TYPE = frozenset({"smaller_size", "newer_generation", "graviton"})
# Cost Explorer's own words for a cost without a Region.
_NO_REGION = {"global": "Global", "NoRegion": "No Region"}

ONLY_ADVICE = "MigrateIQ only recommends: it changes nothing in your account."
UNREADABLE_LETTERS = (
    "This PDF cuts very long names and shows letters that it cannot print as ?. The CSV file has"
    " the names in full."
)
INCOMPLETE = "These results are incomplete: what the script could not read is missing from them."
NO_BILL = "Savings then use AWS list prices, and a move has no estimate."
BY_LIST = "Estimated from AWS list prices, not your bill."
DO_NOT_ADD = (
    "Do not add these up. Many of them replace a suggestion, or each other. Check each one before"
    " you use it."
)
NO_SUGGESTION = "We found no change that we are sure enough about to put in the total."
NO_BLOCKER = (
    "We found nothing that the target Region does not offer. We compared the price lists of AWS"
    " only."
)
BLOCKERS = (
    "AWS does not list these in the target Region. Choose another type for them before you move."
    " An alternative has at least the same vCPUs and memory, but it can be an older or slower type."
)
NO_ALTERNATIVE = "We found none to suggest"
ESTIMATE = (
    "The estimate is your cost today, changed by the same ratio as the list prices. It assumes that"
    " you get the same discounts at the target. List prices count only what has a price in both"
    " Regions."
)
NO_COMMITMENT = "We found no Savings Plan or reservation in the file that is tied to the old side."
COMMITMENTS = "You may go on paying for these until they end. That cost is not in any figure here."


# ---------------------------------------------------------------------------
# Words and figures, for both files
# ---------------------------------------------------------------------------


def _figure(amount: str | None, missing: str) -> str:
    """An amount as "1,234.50", or what a missing one means. Never a zero for it."""
    return missing if amount is None else f"{Decimal(amount):,f}"


def _usd(amount: str | None, missing: str) -> str:
    return missing if amount is None else f"USD {_figure(amount, missing)}"


def _day(value: str) -> str:
    """A UTC date or time as "22 December 2026"."""
    day = date.fromisoformat(value[:10])
    return f"{day.day} {day:%B %Y}"


def _month(cost: Mapping[str, Any]) -> str:
    return f"{date.fromisoformat(cost['month'] + '-01'):%B %Y}"


def _region(region: str | None) -> str:
    return "" if region is None else _NO_REGION.get(region, region)


def _regions(regions: Iterable[str]) -> str:
    return "; ".join(map(region_label, regions))


def _counted(count: int, kind: str) -> str:
    one, several = words.RESOURCE[kind]
    return f"{count:,} {one if count == 1 else several}"


def _things(count: int) -> str:
    return f"{count:,} {'item' if count == 1 else 'items'}"


def _database(text: str) -> str:
    """ "db.r5.large, postgres, multi" with words for the last part."""
    start, comma, last = text.rpartition(", ")
    return start + comma + words.DEPLOYMENT.get(last, words.OTHER_DEPLOYMENT) if comma else text


def _resource(one: Mapping[str, Any]) -> tuple[str, str]:
    """What to call it, and its id if it has one."""
    kind, name, resource_id = one["kind"], one["name"], one["id"]
    if kind == "account":
        return "Whole account", ""
    if kind == "database_class":
        return _database(resource_id), ""
    if resource_id is None:
        return _counted(1, kind), ""
    return name or resource_id, resource_id


def _use(one: Mapping[str, Any]) -> str:
    parts = [
        f"{label} {one[field]:.1f}%"
        for label, field in (
            ("CPU peak", "cpu_p95"),
            ("highest CPU", "cpu_maximum"),
            ("highest memory", "memory_maximum"),
        )
        if one[field] is not None
    ]
    return f"Use in the last 14 days: {', '.join(parts)}." if parts else ""


def _to_check(one: Mapping[str, Any]) -> str:
    """What has to be shown with one suggestion, besides the reason of its kind."""
    database = one["resource"]["kind"] == "database" and one["kind"] in _NEW_TYPE
    upfront = one["upfront"]
    return _join(
        _use(one),
        words.CHECK_ENGINE if database else "",
        "" if upfront is None else f"{_usd(upfront, NOT_KNOWN)} is due at the start.",
        *(words.SUGGESTION_NOTE[note] for note in one["notes"]),
    )


def _join(*sentences: str) -> str:
    return " ".join(one for one in sentences if one)


def _blocker_about(one: Mapping[str, Any]) -> str:
    detail = one["detail"]
    # The system of a server is a code of AWS. The others are an engine and how it runs.
    if one["kind"] == "server_type":
        return words.SYSTEM.get(detail, words.OTHER_SYSTEM)
    return _database(detail)


def _commitment(one: Mapping[str, Any]) -> tuple[str, str]:
    """What to call it, and the rest that is known about it."""
    kind, name = one["kind"], one["description"]
    if kind == "savings_plan":
        name = words.PLAN.get(name, words.OTHER_PLAN)
    hourly = one["hourly_commitment"]
    about = [
        words.COMMITMENT[kind],
        one["product"],
        one["payment"],
        None if hourly is None else f"{_usd(hourly, NOT_KNOWN)} an hour",
    ]
    return name, ", ".join(part for part in about if part)


def _ends(one: Mapping[str, Any]) -> str:
    return NOT_KNOWN if one["ends_at"] is None else _day(one["ends_at"])


def _tied(one: Mapping[str, Any]) -> str:
    return _join(*(words.TIED_TO[code] for code in one["tied_to"]))


def _service_notes(one: Mapping[str, Any]) -> str:
    """Why there is no estimate, or what can make it wrong."""
    if one["estimated_target"] is None:
        return words.ESTIMATE_GAP[one["estimate_gap"]]
    return _join(*(words.ESTIMATE_NOTE[note] for note in one["estimate_notes"]))


def _priced(one: Mapping[str, Any]) -> str:
    return f"{one['compared']:,} of {one['compared'] + one['not_compared']:,}"


def _grouped(value: str) -> str:
    """An amount for the PDF. Words such as "Not known" stay as they are."""
    return value if value in (NOT_KNOWN, NOT_PRICED, NO_CHARGE) else _figure(value, NOT_KNOWN)


def _is_zero(amount: str | None) -> bool:
    return amount is None or not Decimal(amount)


def _unread_parts(aws: Mapping[str, Any], region: str, parts: Sequence[str]) -> list[str]:
    found = {part for one in aws["unread"] if one["region"] == region for part in one["parts"]}
    return [part for part in parts if part in found]


class _DataRow(NamedTuple):
    """What there is to move from one Region. A size or cost is an amount, or why there is none."""

    region: str
    disks: str
    databases: str
    buckets: str
    file_systems: str
    total: str
    cost: str
    notes: str
    incomplete: bool


def _data_row(aws: Mapping[str, Any], one: Mapping[str, Any]) -> _DataRow:
    """What was not read, or has no size, is in no amount. So a 0 is then not a known one."""
    parts_read = ("disks", "databases", "buckets", "file_systems")
    unread = _unread_parts(aws, one["region"], parts_read)
    unknown = one["unknown_sizes"]

    def size(part: str) -> str:
        # The result does not say which kind the unknown sizes are of. These always have one.
        sized = part in ("disks", "file_systems")
        unsized = unknown and not sized and aws["counts"][part]
        # An older file or result has nothing about file systems.
        amount: str = one.get(f"{part}_gb") or NOT_KNOWN
        if amount == NOT_KNOWN:
            return amount
        return NOT_KNOWN if (part in unread or unsized) and _is_zero(amount) else amount

    incomplete = bool(unread or unknown)
    no_size = incomplete and _is_zero(one["total_gb"])
    if one["transfer_status"] == "same_region":
        cost = NO_CHARGE
    elif no_size or (incomplete and one["transfer_cost"] and _is_zero(one["transfer_cost"])):
        cost = NOT_KNOWN
    else:
        cost = one["transfer_cost"] or NOT_PRICED
    parts = ", ".join(words.PART_TEXT[part] for part in unread)
    notes = _join(
        f"Without {_things(unknown)} of unknown size." if unknown else "",
        f"Without what could not be read: {parts}." if unread else "",
    )
    return _DataRow(
        _region(one["region"]),
        size("disks"),
        size("databases"),
        size("buckets"),
        size("file_systems"),
        NOT_KNOWN if no_size else one["total_gb"],
        cost,
        notes,
        incomplete,
    )


def _transfer_total(aws: Mapping[str, Any]) -> tuple[str, str]:
    """What the transfer leaves out, and its cost."""
    move = aws["move"]
    rows = [_data_row(aws, one) for one in move["data"]]
    if rows and all(row.cost == NO_CHARGE for row in rows):
        return "The data stays in one Region.", NO_CHARGE
    incomplete = bool(move["buckets_without_region"]) or any(row.incomplete for row in rows)
    unpriced = sum(row.cost == NOT_PRICED for row in rows)
    total: str | None = move["transfer_total"]
    if (incomplete or unpriced) and _is_zero(total):
        total = None
    regions = "Region" if unpriced == 1 else "Regions"
    note = _join(
        "For one full copy, at list price.",
        f"Without {unpriced:,} {regions} that we could not price." if unpriced and total else "",
        "Without data that could not be read, or whose size is not known." if incomplete else "",
    )
    return note, total or (NOT_KNOWN if incomplete and not unpriced else NOT_PRICED)


def _both_sides(aws: Mapping[str, Any]) -> tuple[str, str, str]:
    """Its name, what it leaves out and its cost."""
    move = aws["move"]
    both = move["both_sides"]
    days, missing, cost = both["days"], both["not_priced"], both["cost"]
    parts = ("servers", "disks", "databases", "buckets")
    unread = any(_unread_parts(aws, region, parts) for region in move["source_regions"])
    if days and (missing or unread) and _is_zero(cost):
        cost = None
    note = _join(
        "What the new side costs in that time, at list price.",
        f"Without {_things(missing)} that we could not price." if missing and cost else "",
        "Without what could not be read." if unread else "",
    )
    label = f"Both sides for {days:,} {'day' if days == 1 else 'days'}"
    return label, note, cost or (NOT_KNOWN if unread and not missing else NOT_PRICED)


def _buckets_left_out(move: Mapping[str, Any]) -> str:
    count = move["buckets_not_measured"] + move["buckets_without_region"]
    if not count:
        return ""
    return (
        f"{_counted(count, 'bucket')} {'is' if count == 1 else 'are'} not in these sizes, because"
        " the size or the Region is not known."
    )


def _move_text(move: Mapping[str, Any]) -> str:
    account = "the same" if move["account"] == "same" else "another"
    return (
        f"The move is to {region_label(move['target_region'])}, in {account} AWS account, from"
        f" {_regions(move['source_regions'])}. AWS prices of {_day(move['prices_as_of'])}."
    )


def _compared_with_today(estimate: Mapping[str, Any]) -> str:
    difference = Decimal(estimate["target"]) - Decimal(estimate["today"])
    if not difference:
        return "the same as today"
    return f"USD {abs(difference):,f} {'more' if difference > 0 else 'less'} than today"


def _discounted(cost: Mapping[str, Any]) -> str:
    return " after your discounts" if cost["net_total"] is not None else ""


def _basis(aws: Mapping[str, Any]) -> str:
    savings, cost = aws["savings"], aws["cost"]
    prices = f"AWS prices of {_day(savings['prices_as_of'])}."
    if savings["basis"] == "list":
        return f"{BY_LIST} The figures cover only what has a list price. {prices}"
    bill = f"your bill for {_month(cost)}{_discounted(cost)}"
    return f"The saving is an estimate from {bill}, before credits. {prices}"


def _unread(aws: Mapping[str, Any]) -> list[tuple[str, str]]:
    """The parts that were not read, and the Regions with exactly these: a missing permission is
    missing everywhere."""
    groups: dict[str, list[str]] = {}
    for one in aws["unread"]:
        parts = ", ".join(words.PART_TEXT[part] for part in one["parts"])
        groups.setdefault(parts, []).append(one["region"])
    return [(parts, ", ".join(regions)) for parts, regions in groups.items()]


def _warnings(aws: Mapping[str, Any]) -> list[str]:
    """Everything that has to be shown with the figures of the summary."""
    cost, savings, move = aws["cost"], aws["savings"], aws["move"]
    found = []
    if aws["unread"]:
        found.append(INCOMPLETE)
        found += [f"Not read in {regions}: {parts}." for parts, regions in _unread(aws)]
    if cost["status"] != "available":
        reason = f"Your cost is not available. {words.NO_COST[cost['status']]}"
        found.append(_join(reason, NO_BILL if savings or move else ""))
    if savings:
        found += [words.LIMIT[code] for code in savings["limits"]]
        if savings["regions_not_priced"]:
            missing = _regions(savings["regions_not_priced"])
            found.append(f"We have no AWS prices for {missing}, so we suggest nothing there.")
    if move:
        found += _move_warnings(move)
    return list(dict.fromkeys(found))


def _not_compared(move: Mapping[str, Any]) -> str:
    """The same rule and words as the page: the estimate must not look like the whole bill."""
    amount = move["bill"] and move["bill"]["not_analysed"]
    if amount is None or Decimal(amount) <= 0:
        return ""
    return f"{_usd(amount, NOT_KNOWN)} of your bill is not in this comparison."


def _move_warnings(move: Mapping[str, Any]) -> list[str]:
    estimate = move["estimate"]
    found = []
    if estimate is None:
        reason = words.ESTIMATE_UNAVAILABLE[move["estimate_unavailable"]]
        found.append(
            f"There is no estimate for the move. {reason}"
            " The table of the move by service says more."
        )
    else:
        # The notes say "this": name the figure, as they stand in a list here.
        found += [f"The move: {words.ESTIMATE_NOTE[note]}" for note in estimate["notes"]]
        missing = estimate["not_estimated"]
        if missing:
            rows = "1 row" if missing == 1 else f"{missing:,} rows"
            verb = "has" if missing == 1 else "have"
            found.append(
                f"The move: {rows} of the table by service {verb} no estimate and"
                f" {'is' if missing == 1 else 'are'} not in the estimate."
            )
        if move["not_included"]:
            found.append(
                "The move: some costs at the target and of the move are not in the estimate. They"
                " are listed below."
            )
    if _not_compared(move):
        found.append(f"The move: {_not_compared(move)}")
    unpriced = sum(one["not_compared"] for one in move["services"])
    if unpriced:
        found.append(
            f"The move: the list prices are without {_things(unpriced)} that we could not price in"
            " both Regions."
        )
    found += [
        f"The move leaves out {region_label(one['region'])}: {words.LEFT_OUT[one['reason']]}."
        for one in move["regions_left_out"]
    ]
    found += [words.BILL_WARNING[code] for code in move["bill_warnings"]]
    return found


def _item_facts(move: Mapping[str, Any]) -> list[tuple[str, int, str]]:
    """Service, number of its items and what to know about their price."""
    return [
        (one["service"], one["count"], words.NOT_PRICED[one["reason"]])
        for one in move["not_priced"]
    ] + [(one["service"], one["count"], words.ITEM_NOTE[one["note"]]) for one in move["item_notes"]]


_COUNTS = (
    ("Servers (EC2)", "servers"),
    ("Disks (EBS)", "disks"),
    ("Databases (RDS and Aurora)", "databases"),
    ("Buckets (S3)", "buckets"),
    ("Savings Plans and Reserved Instances", "commitments"),
)
# Not in a result that was made from a file before version 3.
_MORE_COUNTS = (
    ("Load balancers", "load_balancers"),
    ("NAT gateways", "nat_gateways"),
    ("Elastic IP addresses", "addresses"),
    ("Snapshots", "snapshots"),
    ("File systems (EFS)", "file_systems"),
)


def _count_rows(counts: Mapping[str, int]) -> list[tuple[str, int]]:
    known = _COUNTS + tuple(one for one in _MORE_COUNTS if one[1] in counts)
    return [(label, counts[field]) for label, field in known]


# ---------------------------------------------------------------------------
# CSV
# ---------------------------------------------------------------------------


class _Row(NamedTuple):
    """One line of the CSV. Amounts have no thousands separator, so that they can be added up."""

    section: str
    item: str = ""
    id: str = ""
    region: str = ""
    kind: str = ""
    detail: str = ""
    count: int | str = ""
    size: str = ""
    today: str = ""
    after: str = ""
    saving: str = ""
    once: str = ""
    confidence: str = ""
    notes: str = ""


CSV_COLUMNS = _Row(
    "Section",
    "Item",
    "ID",
    "Region",
    "Kind",
    "Detail",
    "Count",
    "Size (GB)",
    "Today (USD a month)",
    "After (USD a month)",
    "Saving (USD a month)",
    "Paid once (USD)",
    "Confidence",
    "Notes",
)


def _csv_rows(
    aws: Mapping[str, Any], assessment_id: str, generated: str, source: str
) -> Iterator[_Row]:
    savings, move = aws["savings"], aws["move"]
    yield CSV_COLUMNS
    yield _Row("Report", "Assessment", assessment_id)
    yield _Row("Report", "Generated", detail=generated)
    yield _Row("Report", "AWS account", detail=aws["label"])
    yield _Row("Report", "Read on", detail=aws["collected_at"], notes=ONLY_ADVICE)
    yield _Row("Summary", notes=source)
    yield from _csv_summary(aws)
    for warning in _warnings(aws):
        yield _Row("What to know", notes=warning)
    if savings:
        yield from _csv_savings(savings)
    if move:
        yield from _csv_move(aws)
    yield from _csv_account(aws)


def _csv_summary(aws: Mapping[str, Any]) -> Iterator[_Row]:
    section = "Summary"
    cost, savings, move = aws["cost"], aws["savings"], aws["move"]
    if cost["status"] == "available":
        month = _month(cost)
        yield _Row(
            section,
            "Total cost",
            detail=month,
            today=cost["total"] or NOT_KNOWN,
            notes="Before negotiated discounts, credits, refunds and taxes.",
        )
        yield _Row(
            section,
            "Total after your discounts",
            detail=month,
            today=cost["net_total"] or NOT_KNOWN,
            notes="After negotiated discounts, before credits.",
        )
        yield _Row(
            section,
            "Credits",
            detail=month,
            today=cost["credits"] or "None listed",
            notes="Not taken off the total. Credits run out.",
        )
    if savings:
        yield _Row(
            section,
            "All suggestions",
            count=savings["suggestions_count"],
            today=savings["today"] or NOT_PRICED,
            after=savings["after"] or NOT_PRICED,
            saving=savings["saving"] or NOT_PRICED,
            notes=_basis(aws),
        )
    else:
        reason = words.SAVINGS_UNAVAILABLE[aws["savings_unavailable"]]
        yield _Row(section, "All suggestions", saving=NOT_KNOWN, notes=reason)
    if move:
        estimate = move["estimate"] or {"today": NOT_KNOWN, "target": NOT_KNOWN}
        yield _Row(
            section,
            "Move, estimate",
            region=move["target_region"],
            today=estimate["today"],
            after=estimate["target"],
            notes=_join(
                "For the same things, from your bill.", _not_compared(move), _move_text(move)
            ),
        )
        yield _Row(
            section,
            "Move, AWS list prices",
            region=move["target_region"],
            today=move["list_today"] or NOT_PRICED,
            after=move["list_target"] or NOT_PRICED,
            notes="Only what has a price in both Regions.",
        )
    elif aws["move_unavailable"]:
        reason = words.MOVE_UNAVAILABLE[aws["move_unavailable"]]
        yield _Row(section, "Move, estimate", after=NOT_KNOWN, notes=reason)


def _csv_savings(savings: Mapping[str, Any]) -> Iterator[_Row]:
    for section, field, intro in (
        ("Suggestion", "suggestions", ""),
        ("Option, not in the total", "options", "Do not add up the options."),
    ):
        for one in savings[field]:
            name, resource_id = _resource(one["resource"])
            yield _Row(
                section,
                name,
                resource_id,
                _region(one["resource"]["region"]),
                words.KIND[one["kind"]],
                f"{one['current']} to {one['proposed']}",
                today=one["today"] or NOT_PRICED,
                after=one["after"] or NOT_PRICED,
                saving=one["saving"] or NOT_KNOWN,
                once=one["upfront"] or "",
                confidence=words.CONFIDENCE[one["confidence"]],
                notes=_join(intro, words.KIND_REASON[one["kind"]], _to_check(one)),
            )
        yield from _csv_cut(section, savings[field], savings[f"{field}_count"])
    if savings["no_plan"]:
        yield _Row("No Savings Plan in the total", notes=words.NO_PLAN[savings["no_plan"]])
    for one in savings["skipped"]:
        yield _Row(
            "Not decided",
            words.RESOURCE[one["resource_kind"]][1],
            count=one["count"],
            notes=words.SKIPPED[one["reason"]],
        )
    unmatched = savings["unmatched"]
    if unmatched is None:
        return
    for one in unmatched["by_reason"]:
        notes = words.UNMATCHED[one["reason"]]
        yield _Row("Cost not analysed, by reason", today=one["amount"], notes=notes)
    section = "Cost not analysed, by service"
    for one in unmatched["rows"]:
        notes = words.UNMATCHED[one["reason"]]
        region = _region(one["region"])
        yield _Row(section, one["service"], region=region, today=one["amount"], notes=notes)
    yield from _csv_cut(section, unmatched["rows"], unmatched["count"])


def _csv_cut(section: str, rows: Sequence[object], count: int) -> Iterator[_Row]:
    if count > len(rows):
        text = f"The result holds {len(rows):,} of {count:,} rows. The others are not in this file."
        yield _Row(section, "More rows", count=count - len(rows), notes=text)


def _csv_move(aws: Mapping[str, Any]) -> Iterator[_Row]:
    move = aws["move"]
    for one in move["services"]:
        item, region = words.SERVICE[one["service"]], _region(one["region"])
        yield _Row(
            "Move by service, estimate",
            item,
            region=region,
            today=one["real_today"] or NOT_KNOWN,
            after=one["estimated_target"] or NOT_KNOWN,
            notes=_service_notes(one),
        )
        yield _Row(
            "Move by service, AWS list prices",
            item,
            region=region,
            count=one["compared"],
            today=one["list_today"] or NOT_PRICED,
            after=one["list_target"] or NOT_PRICED,
            notes=f"{_priced(one)} items have a price in both Regions.",
        )
    section = "Cannot move as it is"
    for one in move["blockers"]:
        more = one["resources_count"] - len(one["resources"])
        alternative = one["alternative"]
        yield _Row(
            section,
            one["name"],
            "; ".join(one["resources"]),
            _region(one["region"]),
            words.BLOCKER[one["kind"]],
            _blocker_about(one),
            one["resources_count"],
            notes=_join(
                f"Closest alternative: {alternative}." if alternative else f"{NO_ALTERNATIVE}.",
                f"{more:,} more use it, whose IDs are not here." if more else "",
                *(words.BLOCKER_NOTE[note] for note in one["notes"]),
            ),
        )
    yield from _csv_cut(section, move["blockers"], move["blockers_count"])
    for one in move["data"]:
        row = _data_row(aws, one)
        section = "Data to move"
        yield _Row(section, "Disks", region=row.region, size=row.disks)
        yield _Row(section, "Databases", region=row.region, size=row.databases)
        yield _Row(section, "Buckets", region=row.region, size=row.buckets)
        yield _Row(section, "File systems", region=row.region, size=row.file_systems)
        yield _Row(
            "Data to move, total",
            "Disks, databases, buckets and file systems",
            region=row.region,
            size=row.total,
            once=row.cost,
            notes=row.notes,
        )
    if _buckets_left_out(move):
        yield _Row("Data to move, total", notes=_buckets_left_out(move))
    notes, cost = _transfer_total(aws)
    yield _Row("One-time cost", "Data transfer between Regions", once=cost, notes=notes)
    label, notes, cost = _both_sides(aws)
    yield _Row("One-time cost", label, once=cost, notes=notes)
    section = "Commitment that may not move"
    for one in move["commitments"]:
        name, about = _commitment(one)
        yield _Row(
            section,
            name,
            region="All Regions" if one["region"] is None else one["region"],
            kind=words.COMMITMENT[one["kind"]],
            detail=about,
            count="" if one["count"] is None else one["count"],
            notes=_join(f"Ends: {_ends(one)}.", _tied(one)),
        )
    yield from _csv_cut(section, move["commitments"], move["commitments_count"])
    bill = move["bill"]
    if bill:
        for label, amount in _bill_rows(bill):
            yield _Row("The bill and the move", label, today=amount or NOT_KNOWN)
        section = "Not compared for the move, by service"
        for one in bill["not_analysed_rows"]:
            region = _region(one["region"])
            yield _Row(section, one["service"], region=region, today=one["amount"])
        yield from _csv_cut(section, bill["not_analysed_rows"], bill["not_analysed_count"])
    for code in move["not_included"]:
        yield _Row("Also needed for the move, not in any figure", notes=words.NOT_INCLUDED[code])
    for service, count, text in _item_facts(move):
        yield _Row("Single items of the move", words.SERVICE[service], count=count, notes=text)


def _bill_rows(bill: Mapping[str, Any]) -> list[tuple[str, str | None]]:
    discounts = "after your discounts" if bill["after_discounts"] else "before any discounts"
    return [
        (f"Whole bill, {discounts}", bill["total"]),
        ("In Regions that do not move", bill["staying"]),
        ("Services that we did not compare", bill["not_analysed"]),
    ]


def _csv_account(aws: Mapping[str, Any]) -> Iterator[_Row]:
    cost, servers, counts = aws["cost"], aws["servers"], aws["counts"]
    for one in cost["by_service"]:
        yield _Row("Cost by service", one["name"], today=one["amount"] or NOT_KNOWN)
    for one in cost["by_region"]:
        name = _region(one["name"])
        yield _Row("Cost by Region", name, region=name, today=one["amount"] or NOT_KNOWN)
    for label, number in _count_rows(counts):
        yield _Row("What is in the account", label, count=number)
    for one in servers:
        average, peak = one["cpu_average"], one["cpu_p95"]
        use = "No CPU data."
        if average is not None and peak is not None:
            use = f"CPU average {average:.1f}%, peak {peak:.1f}%."
        yield _Row(
            "Server",
            one["name"] or one["id"],
            one["id"],
            one["region"],
            one["type"],
            f"{one['platform']}, {one['state']}",
            notes=use,
        )
    yield from _csv_cut("Server", servers, counts["servers"])


# ---------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------

_AMOUNT = 63.0
_SUGGESTIONS = (
    _Column("Resource", 142, lines=2),
    _Column("Change", 132, lines=5),
    _Column("Today (USD)", _AMOUNT, True, 3),
    _Column("After (USD)", _AMOUNT, True, 3),
    _Column("Saving (USD)", _AMOUNT, True, 3),
    _Column("Confidence", 52, True),
)
_SKIPPED = (_Column("Resources", 160, lines=2), _Column("Why", 355, lines=3))
_UNMATCHED = (
    _Column("Service", 170, lines=2),
    _Column("Region", 80),
    _Column("Why", 190, lines=3),
    _Column("Cost (USD)", 75, True, 3),
)
_BY_REASON = (_Column("Part of the bill", 440, lines=2), _Column("Cost (USD)", 75, True, 3))
_MOVE_SERVICES = (
    _Column("Service", 100, lines=2),
    _Column("From Region", 72),
    _Column("Today (USD)", 62, True, 3),
    _Column("Estimate (USD)", 66, True, 3),
    _Column("List today (USD)", 71, True, 3),
    _Column("List, target (USD)", 78, True, 3),
    _Column("Items priced", 66, True, 2),
)
_BLOCKERS = (
    _Column("Type today", 215, lines=2),
    _Column("Region", 80),
    _Column("Used by", 60),
    _Column("Closest alternative", 160, lines=2),
)
_DATA = (
    _Column("From Region", 75),
    _Column("Disks (GB)", 70, True, 3),
    _Column("Databases (GB)", 77, True, 3),
    _Column("Buckets (GB)", 72, True, 3),
    _Column("EFS (GB)", 71, True, 3),
    _Column("Total (GB)", 72, True, 3),
    _Column("Transfer (USD)", 78, True, 3),
)
_ONCE = (
    _Column("Paid once", 150),
    _Column("What it is", 285, lines=3),
    _Column("Cost (USD)", 80, True, 3),
)
_COMMITMENTS = (
    _Column("Commitment", 270, lines=3),
    _Column("Region", 80),
    _Column("Count", 45),
    _Column("Ends", 120),
)
_SERVICES = (_Column("Service", 400, lines=2), _Column("Cost (USD)", 115, True, 3))
_TABLE_SIZE = 7.5

type _Cells = Sequence[str | tuple[str, ...]]


def _section(pages: _Pages, title: str) -> None:
    pages.ensure(90)  # a title is never the last thing on a page
    _heading(pages, title)


def _bullets(pages: _Pages, sentences: Iterable[str]) -> None:
    size, indent = 9, 10
    for sentence in sentences:
        lines = _wrap(sentence, _CONTENT_WIDTH - indent, size, MAX_BULLET_LINES)
        for index, line in enumerate(lines):
            pages.ensure(size + 4)
            if index == 0:
                pages.text(MARGIN, b"\x95", size)  # a bullet in WinAnsi
            pages.text(MARGIN + indent, line, size)
            pages.advance(size + 4)
    pages.advance(4)


def _table(pages: _Pages, table: Sequence[_Column], rows: Iterable[tuple[_Cells, str]]) -> None:
    """Each row is its cells and the text below them."""
    pages.ensure(5 * (_TABLE_SIZE + 5))
    _table_header(pages, _TABLE_SIZE, table)
    for cells, below in rows:
        _table_row(pages, cells, _TABLE_SIZE, table=table, below=below)
    pages.advance(4)


def _cost_table(
    pages: _Pages,
    table: Sequence[_Column],
    found: Sequence[Mapping[str, Any]],
    count: int,
    cells: Callable[[Mapping[str, Any]], _Cells],
    currency: str = "USD",
) -> None:
    """Rows that round to 0.00 are counted, not listed: a small account can have dozens.

    `count` is how many rows there were before the result kept the first ones, `found`.
    """
    shown = [one for one in found if one["amount"] is None or Decimal(one["amount"])]
    small = len(found) - len(shown)
    if count > len(found) and not small:
        shown = list(_cut(pages, shown, count, "largest"))
    if shown:
        _table(pages, table, [(cells(one), "") for one in shown])
    if count > len(found) and small:
        text = f"{count - len(shown):,} more rows are not shown. They round to {currency} 0.00 or"
        text += f" are the last ones by cost. The CSV file has the first {len(found):,} rows."
        _paragraph(pages, text)
    elif small:
        rows_round = "1 more row rounds" if small == 1 else f"{small:,} more rows round"
        _paragraph(pages, f"{rows_round} to {currency} 0.00. The CSV file lists them.")


def _cut(pages: _Pages, rows: Sequence[Any], count: int, order: str) -> Sequence[Any]:
    """The rows that the PDF shows. Says how many it leaves out."""
    shown = rows[:MAX_PDF_ROWS]
    if count > len(shown):
        text = f"Showing the {order} {len(shown):,} of {count:,}. This PDF leaves out"
        text += f" {count - len(shown):,}."
        if len(rows) > len(shown):
            text += f" The CSV file has {'the first ' if count > len(rows) else ''}{len(rows):,}."
        _paragraph(pages, text)
        pages.advance(4)
    return shown


def _layout(
    aws: Mapping[str, Any], assessment_id: str, generated: str, source: str
) -> list[list[str]]:
    pages = _Pages()
    pages.text(MARGIN, b"MigrateIQ AWS account assessment", 16, bold=True)
    pages.advance(24)
    collected = aws["collected_at"]
    _pairs(
        pages,
        [
            ("AWS account", aws["label"]),
            ("Read on", f"{_day(collected)}, {collected[11:16]} UTC"),
            ("Assessment", assessment_id),
            ("Generated", generated),
        ],
    )
    pages.advance(4)
    _paragraph(pages, ONLY_ADVICE)
    _paragraph(pages, UNREADABLE_LETTERS)
    _summary(pages, aws, source)
    if aws["savings"]:
        _savings(pages, aws["savings"])
    if aws["move"]:
        _move(pages, aws)
    cost = aws["cost"]
    if cost["by_service"]:
        _section(pages, f"Cost by service, {_month(cost)}")
        found = cost["by_service"]
        _cost_table(
            pages,
            _SERVICES,
            found,
            len(found),
            lambda one: (one["name"], _figure(one["amount"], NOT_KNOWN)),
        )
    pages.ensure(110)  # most of the counts stay together
    _section(pages, "What is in the account")
    _pairs(pages, [(label, f"{number:,}") for label, number in _count_rows(aws["counts"])])
    return _with_footers(pages, assessment_id)


def _summary(pages: _Pages, aws: Mapping[str, Any], source: str) -> None:
    cost, savings, move = aws["cost"], aws["savings"], aws["move"]
    _section(pages, "Summary")
    rows, notes = [], [source]
    if cost["status"] == "available":
        rows.append(
            (
                f"Total cost, {_month(cost)}, before negotiated discounts",
                _usd(cost["total"], NOT_KNOWN),
            )
        )
        if cost["net_total"] is not None:
            rows.append(("Total after your discounts", _usd(cost["net_total"], NOT_KNOWN)))
        if cost["credits"] is not None:
            rows.append(("Credits, not taken off the total", _usd(cost["credits"], NOT_KNOWN)))
        notes.append("Totals are before credits, refunds and taxes.")
    else:
        rows.append(("Total cost", NOT_KNOWN))
    if savings:
        today, saving = savings["today"], savings["saving"]
        text = _usd(saving, NOT_PRICED)
        if today is not None and Decimal(today) > 0:
            share = Decimal(saving) / Decimal(today) * 100
            discounts = _discounted(cost) if savings["basis"] == "bill" else ""
            text += f", {share:.1f}% of {_usd(today, NOT_KNOWN)}{discounts}"
        rows.append(("You could save, a month", text))
        rows.append(("After the suggestions, a month", _usd(savings["after"], NOT_PRICED)))
        notes.append(_basis(aws))
    else:
        rows.append(("You could save, a month", NOT_KNOWN))
        reason = words.SAVINGS_UNAVAILABLE[aws["savings_unavailable"]]
        notes.append(f"There are no savings to show. {reason}")
    if move:
        estimate = move["estimate"]
        text = NOT_KNOWN
        if estimate is not None:
            text = (
                f"{_usd(estimate['target'], NOT_KNOWN)}, {_compared_with_today(estimate)}, for the"
                " same things"
            )
        rows.append(("Estimate at the target of the move, a month", text))
        text = _usd(move["list_target"], NOT_PRICED)
        text += f", {_usd(move['list_today'], NOT_PRICED)} today"
        rows.append(("AWS list price at the target, a month", text))
        notes.append(_move_text(move))
    elif aws["move_unavailable"]:
        reason = words.MOVE_UNAVAILABLE[aws["move_unavailable"]]
        notes.append(f"There is no comparison of a move to show. {reason}")
    _pairs(pages, rows)
    pages.advance(4)
    for note in notes:
        _paragraph(pages, note)
    warnings = _warnings(aws)
    if warnings:
        _section(pages, "What to know about these figures")
        _bullets(pages, warnings)


def _suggestion_row(one: Mapping[str, Any]) -> tuple[_Cells, str]:
    name, resource_id = _resource(one["resource"])
    parts = (name, resource_id, _region(one["resource"]["region"]))
    resource = tuple(part for part in dict.fromkeys(parts) if part)
    change = (words.KIND[one["kind"]], f"{one['current']} to {one['proposed']}")
    amounts = (
        _figure(one["today"], NOT_PRICED),
        _figure(one["after"], NOT_PRICED),
        _figure(one["saving"], NOT_KNOWN),
    )
    return (resource, change, *amounts, words.CONFIDENCE[one["confidence"]]), _to_check(one)


def _suggestions(pages: _Pages, rows: Sequence[Mapping[str, Any]], count: int) -> None:
    shown = _cut(pages, rows, count, "largest")
    present = {one["kind"] for one in shown}
    _bullets(
        pages,
        (
            f"{name}: {words.KIND_REASON[kind]}"
            for kind, name in words.KIND.items()
            if kind in present
        ),
    )
    _table(pages, _SUGGESTIONS, map(_suggestion_row, shown))


def _savings(pages: _Pages, savings: Mapping[str, Any]) -> None:
    _section(pages, "Suggestions, a month")
    if savings["suggestions"]:
        _suggestions(pages, savings["suggestions"], savings["suggestions_count"])
    else:
        _paragraph(pages, NO_SUGGESTION)
    if savings["no_plan"]:
        reason = words.NO_PLAN[savings["no_plan"]]
        _paragraph(pages, f"No Savings Plan is in the total. {reason}")
    if savings["options"]:
        _section(pages, "Other options, not in the total")
        _paragraph(pages, DO_NOT_ADD)
        pages.advance(4)
        _suggestions(pages, savings["options"], savings["options_count"])
    skipped, unmatched = savings["skipped"], savings["unmatched"]
    if not skipped and not (unmatched and unmatched["count"]):
        return
    _section(pages, "What we could not decide or did not analyse")
    if skipped:
        rows = [
            ((_counted(one["count"], one["resource_kind"]), words.SKIPPED[one["reason"]]), "")
            for one in skipped
        ]
        _table(pages, _SKIPPED, rows)
        if len(skipped) > 1:
            _paragraph(pages, "One resource can be in more than one row.")
    if unmatched and unmatched["count"]:
        pages.advance(4)
        _paragraph(
            pages,
            f"{_usd(unmatched['total'], NOT_KNOWN)} of your bill belongs to no server, disk,"
            " database or bucket in the file. It is in your cost today. We have only a few"
            " suggestions for it, such as things that seem unused.",
        )
        pages.advance(4)
        rows = [
            ((words.UNMATCHED[one["reason"]], _figure(one["amount"], NOT_KNOWN)), "")
            for one in unmatched["by_reason"]
        ]
        _table(pages, _BY_REASON, rows)
        pages.advance(4)
        _cost_table(
            pages,
            _UNMATCHED,
            unmatched["rows"],
            unmatched["count"],
            lambda one: (
                one["service"],
                _region(one["region"]),
                words.UNMATCHED[one["reason"]],
                _figure(one["amount"], NOT_KNOWN),
            ),
        )


def _move(pages: _Pages, aws: Mapping[str, Any]) -> None:
    move = aws["move"]
    _section(pages, "The move by service, a month")
    services = [
        (
            (
                words.SERVICE[one["service"]],
                _region(one["region"]),
                _figure(one["real_today"], NOT_KNOWN),
                _figure(one["estimated_target"], NOT_KNOWN),
                _figure(one["list_today"], NOT_PRICED),
                _figure(one["list_target"], NOT_PRICED),
                _priced(one),
            ),
            _service_notes(one),
        )
        for one in _cut(pages, move["services"], len(move["services"]), "first")
    ]
    _table(pages, _MOVE_SERVICES, services)
    _paragraph(pages, ESTIMATE)
    _blockers(pages, move)
    _data(pages, aws)
    _section(pages, "Commitments that may not move")
    if move["commitments"]:
        _paragraph(pages, COMMITMENTS)
        pages.advance(4)
        rows = []
        for one in _cut(pages, move["commitments"], move["commitments_count"], "first"):
            region = "All Regions" if one["region"] is None else one["region"]
            count = "" if one["count"] is None else f"{one['count']:,}"
            rows.append(((_commitment(one), region, count, _ends(one)), _tied(one)))
        _table(pages, _COMMITMENTS, rows)
    else:
        _paragraph(pages, NO_COMMITMENT)
    bill = move["bill"]
    if bill:
        _section(pages, "The rest of your bill")
        _pairs(pages, [(label, _usd(amount, NOT_KNOWN)) for label, amount in _bill_rows(bill)])
    _section(pages, "Also needed for the move, and not in any figure")
    _bullets(pages, (words.NOT_INCLUDED[code] for code in move["not_included"]))
    facts = _item_facts(move)
    if facts:
        _section(pages, "What to know about single items of the move")
        _table(pages, _SKIPPED, [((_counted(n, service), text), "") for service, n, text in facts])


def _blockers(pages: _Pages, move: Mapping[str, Any]) -> None:
    _section(pages, "What cannot move as it is")
    if not move["blockers"]:
        _paragraph(pages, NO_BLOCKER)
        return
    _paragraph(pages, BLOCKERS)
    pages.advance(4)
    rows = []
    for one in _cut(pages, move["blockers"], move["blockers_count"], "first"):
        about = _blocker_about(one)
        kind = words.BLOCKER[one["kind"]]
        named = one["resources"][:MAX_PDF_RESOURCES]
        more = one["resources_count"] - len(named)
        below = f"Used by {', '.join(named)}" + (f" and {more:,} more." if more else ".")
        cells: _Cells = (
            (one["name"], f"{kind}, {about}" if about else kind),
            _region(one["region"]),
            f"{one['resources_count']:,}",
            one["alternative"] or NO_ALTERNATIVE,
        )
        rows.append((cells, _join(*(words.BLOCKER_NOTE[n] for n in one["notes"]), below)))
    _table(pages, _BLOCKERS, rows)


def _data(pages: _Pages, aws: Mapping[str, Any]) -> None:
    move = aws["move"]
    _section(pages, "Data to move and one-time cost")
    _paragraph(pages, "You pay these once, not every month.")
    pages.advance(4)
    transfer = ("Data transfer between Regions", *_transfer_total(aws))
    once = [((name, note, _grouped(cost)), "") for name, note, cost in (transfer, _both_sides(aws))]
    _table(pages, _ONCE, once)
    pages.advance(4)
    if move["data"]:
        rows = []
        for one in _cut(pages, move["data"], len(move["data"]), "first"):
            row = _data_row(aws, one)
            sizes = (
                row.disks,
                row.databases,
                row.buckets,
                row.file_systems,
                row.total,
                row.cost,
            )
            rows.append(((row.region, *map(_grouped, sizes)), row.notes))
        _table(pages, _DATA, rows)
    if _buckets_left_out(move):
        _paragraph(pages, _buckets_left_out(move))


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def _require_presentable(document: Mapping[str, Any]) -> None:
    """Rule 13, checked before anything else is read."""
    aws = document["aws"]
    advice = aws["savings"] is not None or aws["move"] is not None
    if (
        document.get("customer_presentable") is not True
        or document.get("pricing_source") != COST_EXPLORER_SOURCE
        or (advice and document.get("advice_pricing_source") != AWS_PRICE_LIST_SOURCE)
    ):
        raise ReportRefusedError("not_customer_presentable")


def build_account_reports(
    document: Mapping[str, Any],
    *,
    generated_at: datetime,
    on_progress: Callable[[], None] = lambda: None,
    connected: bool = False,
) -> Reports:
    """Both files, or ReportRefusedError for a result that may not be shown to a customer.

    `connected` is True only when MigrateIQ read the account itself, and nobody uploaded a file.
    `on_progress` is called between the steps. Whatever it raises is not caught.
    """
    _require_presentable(document)
    aws, assessment_id = document["aws"], document["assessment_id"]
    generated = f"{generated_at.astimezone(UTC):%Y-%m-%d %H:%M UTC}"
    title = f"MigrateIQ AWS account assessment {assessment_id}"
    source = source_note("AWS", connected=connected)
    pdf = _assemble(_layout(aws, assessment_id, generated, source), title)
    on_progress()
    return Reports(pdf=pdf, csv=_csv_bytes(_csv_rows(aws, assessment_id, generated, source)))
