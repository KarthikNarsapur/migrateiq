"""The PDF and the CSV of an assessment of another cloud's estate. Pure: no AWS, no I/O.

A caller provides one `EstateWords` and calls `build_estate_reports` with the stored document. The
document has the fields of docs/azure-assessment-api.md, apart from the names that `EstateWords`
gives. core/azure_report.py is the example. A cloud can also have the fields that are new in
docs/gcp-assessment-api.md, whose words are then in its `codes`.

Names in the document come from the customer's file. Every text goes through the same functions as
in core/report.py, which make a hostile one harmless (CLAUDE.md rule 6): `_pdf_literal` for the PDF
and `_csv_cell` for the CSV. Rule 13 is in `_require_presentable`.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from types import ModuleType
from typing import Any, NamedTuple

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
from migrateiq.core.pricing import AWS_PRICE_LIST_SOURCE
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
    source_note,
)

MAX_PDF_NAMES = 5  # of the subscriptions with one warning
WITH_COST = ("available", "standard_only")  # the values of `cost_status`
SERVERS_ONLY = "Servers only"  # a Savings Plan price
HOURS = (
    "Today's cost is for a calendar month of 28 to 31 days. AWS prices are for a month of 730"
    " hours, which is a little more than 30 days."
)
# What a bill cannot show, beside a saving.
SIZE_TODAY = (
    "The bill does not show every size, so we compare last month's cost with what you have today."
    " If you made something smaller or emptied it since then, the saving looks too high."
)
MADE_SMALLER = (
    " a smaller size on AWS than today, which lowers the AWS price. The size is for the use that a"
    " server stayed below for 95 percent of the last 14 days, plus 25 percent. Short peaks are not"
    " in it, so test the size before you move."
)
NO_COST = "The file has no cost, so there is no cost of today to show."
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
NOT_COMPARED = "An item with several reasons counts in each of them."
ALL_COMPARED = "Every item is compared."
ALL_ANALYSED = "There is no cost that we did not analyse."
DATA = "An upper estimate for one copy: disks and databases count at their full size."


@dataclass(frozen=True)
class EstateWords:
    """What differs from cloud to cloud."""

    # "azure" for the kind `azure_estate`, the estate in `azure`, and the fields of an estimate,
    # `azure_prices_as_of` and `azure_pricing_source`.
    code: str
    cloud: str  # its name for a reader
    place: str  # "subscription". With an s it is the list of them in the document
    cost_source: str  # `pricing_source` of a bill
    list_source: (
        str | None
    )  # and of an estimate. None: a result with a date of list prices is refused
    codes: ModuleType  # the tables for the codes, with the names of those in core/azure_words.py
    # Label, field of `data`, and what it comes from: names in `counts` and in `unread`.
    data: tuple[tuple[str, str, tuple[str, ...]], ...]
    preview: str
    today: str
    see_warnings: str
    only_compared: str
    shares: str
    not_analysed: str
    items: str
    hidden: str
    # What follows "This is an estimate.", with {day}. Without a `list_source` it is empty.
    estimate_note: str
    # What an estimate has in place of the texts for a bill: _OF_A_BILL and three of those above.
    estimate: Mapping[str, str]
    # Who has the bill, when that is not each place: "billing account". With an s, and _ for the
    # space, it is the list of them in the document.
    payer: str = ""
    no_cost: tuple[str, ...] = ("no_data",)  # the values of `cost_status` for a cost of nothing
    data_notes: tuple[str, ...] = ()
    source: str = ""  # where the figures come from. `build_estate_reports` sets it

    def __post_init__(self) -> None:
        """No cloud can leave out what a reader must know."""
        said = [self.preview]
        if self.list_source is not None:
            bill = (*_OF_A_BILL, self.only_compared, self.shares, self.items)
            said += [self.estimate.get(text, "") for text in bill]
            said.append(self.estimate_note if "{day}" in self.estimate_note else "")
        if not all(text.strip() for text in said):
            raise ValueError("the words lack a warning")


_OF_A_BILL = (
    HOURS,
    ALL_PRICED,
    ALL_ANALYSED,
    "Today (last month, in the currency)",
    "Today (last month, USD)",
    "Today",
    "Today (USD)",
    "Their cost today",
    "Part of their cost today with an unsure AWS price",
    "Part of today's cost with an unsure AWS price",
    "Parts of today's cost",
    "Share of the cost that we analysed",
    "of today's cost",
)


# ---------------------------------------------------------------------------
# Words and figures, for both files
# ---------------------------------------------------------------------------


def _list_prices(move: Mapping[str, Any], words: EstateWords) -> str | None:
    """The day of the list prices of an estimate."""
    # A result from before there were estimates does not have the field.
    day: str | None = move.get(f"{words.code}_prices_as_of")
    return day


def _say(move: Mapping[str, Any] | None, text: str, words: EstateWords) -> str:
    """The words for a bill, or those for an estimate."""
    if move is None or _list_prices(move, words) is None:
        return text
    return words.estimate[text]


def _estimate(move: Mapping[str, Any], words: EstateWords) -> list[str]:
    """What has to stand before the figures of an estimate. Nothing for a bill."""
    day = _list_prices(move, words)
    if day is None:
        return []
    return [f"This is an estimate. {words.estimate_note.format(day=_day(day))}"]


def _money(currency: str, amount: str | None) -> str:
    return NOT_KNOWN if amount is None else f"{currency} {_figure(amount, NOT_KNOWN)}"


def _percent(share: str | None, compared: str | None) -> str:
    """The share is rounded down, so a zero can still be a little."""
    if share is None:
        return NOT_KNOWN
    if Decimal(share) == 0 and compared is not None and Decimal(compared) > 0:
        return "less than 1%"
    return f"{Decimal(share):.0%}"


def _when(estate: Mapping[str, Any]) -> str:
    return "" if estate["month"] is None else f", {_month(estate)}"


def _payers(estate: Mapping[str, Any], words: EstateWords) -> list[dict[str, Any]]:
    """Those with a `cost_status` and warnings."""
    found: list[dict[str, Any]] = estate[f"{words.payer or words.place}s".replace(" ", "_")]
    return found


def _today_notes(estate: Mapping[str, Any], words: EstateWords) -> list[str]:
    """What has to stand beside today's cost."""
    payers = _payers(estate, words)
    missing = sum(one["cost_status"] not in (*WITH_COST, *words.no_cost) for one in payers)
    without = ""
    if missing and estate["cost"]:
        without = (
            f"This is without {missing:,} of {len(payers):,} {words.payer or words.place}s, whose"
            " cost is not known."
        )
    warned = any(one["warnings"] for one in payers)
    return [
        note
        for note in (
            words.source,
            words.today if estate["cost"] else NO_COST,
            without,
            words.see_warnings if warned else "",
            "" if estate["complete"] else INCOMPLETE,
        )
        if note
    ]


def _beside(cost: Mapping[str, Any], words: EstateWords) -> list[tuple[str, str | None]]:
    """What the bill has besides the total."""
    return [
        (words.codes.BESIDE.get(one["code"], words.codes.OTHER_BESIDE), one["amount"])
        for one in cost.get("not_in_total", ())
    ]


def _saving(move: Mapping[str, Any], field: str, words: EstateWords) -> str:
    """Below zero it says that AWS costs more, in words."""
    amount, today = move["comparison"][field], move["comparison"]["today_usd"]
    if amount is None:
        return NOT_KNOWN
    saving = Decimal(amount)
    if not saving:
        return "None: AWS costs the same"
    share = ""
    if today is not None and Decimal(today) > 0:
        share = f", {abs(saving) / Decimal(today):.1%} {_say(move, "of today's cost", words)}"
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


def _no_saving(compared: Mapping[str, Any], words: EstateWords) -> str:
    code = compared["no_saving"]
    if code is None:
        return ""
    return f"We state no saving. {words.codes.NO_SAVING.get(code, words.codes.OTHER_NO_SAVING)}"


def _size_notes(move: Mapping[str, Any], words: EstateWords) -> list[str]:
    """What makes a saving look better than it can be."""
    notes = []
    count = move.get("made_smaller")  # a result stored before this field existed has none
    if count:
        notes.append(f"{count:,} {'server gets' if count == 1 else 'servers get'}{MADE_SMALLER}")
    if move["comparison"]["no_saving"] is None and _list_prices(move, words) is None:
        notes.append(SIZE_TODAY)
    return notes


def _commitment_notes(move: Mapping[str, Any], words: EstateWords) -> list[str]:
    """What stands beside the saving, because the customer pays it also after a move."""
    found = move.get("commitments", ())
    notes = []
    if found:
        days = sorted(one["ends_at"] for one in found if one["ends_at"] is not None)
        ends = ""
        if len(found) == 1:
            count = "1 commitment"
            ends = f"It ends on {_day(days[0])}." if days else ""
        else:
            count = f"{len(found):,} commitments"
            if days and _day(days[0]) == _day(days[-1]):
                ends = f"The end date is {_day(days[0])}."
            elif days:
                ends = f"The first ends on {_day(days[0])}, the last on {_day(days[-1])}."
        unknown = len(found) - len(days)
        if unknown:
            ends = _join(ends, f"The end date of {unknown:,} is not known.")
        text = words.codes.COMMITMENTS.format(count=count)
        if move["comparison"]["no_saving"] is None:
            text = _join(text, words.codes.COMMITMENTS_AND_SAVING)
        notes.append(_join(text, ends))
    if move.get("spend_based_commitments"):
        notes.append(words.codes.SPEND_BASED_COMMITMENTS)
    return notes


def _commitment(one: Mapping[str, Any], words: EstateWords) -> tuple[str, str, str]:
    """What it is, what it is for, and when it ends."""
    months = "" if one["months"] is None else f", {one['months']} months"
    kind = words.codes.COMMITMENT.get(one["category"], words.codes.OTHER_COMMITMENT)
    parts = (
        ("vCPU", one["vcpus"]),
        ("GiB of memory", one["memory_gib"]),
        ("GPUs", one["gpus"]),
        ("GB of Local SSD", one["local_ssd_gib"]),
        ("licences", one["licences"]),
    )
    amounts = ", ".join(f"{amount:,g} {unit}" for unit, amount in parts if amount)
    end = "End not known" if one["ends_at"] is None else _day(one["ends_at"])
    return (
        f"{kind}{months}{'' if one['state'] == 'active' else ', not active yet'}",
        amounts or NOT_KNOWN,
        f"{end}, and renews itself" if one["auto_renew"] else end,
    )


def _rest(move: Mapping[str, Any], words: EstateWords) -> list[Mapping[str, Any]]:
    """What belongs to no item: the parts of the bill that have a code, then the services."""
    others = [
        one | {"category": words.codes.OTHER_COST.get(one["code"], words.codes.OTHER_OTHER_COST)}
        for one in move.get("other_costs", ())
    ]
    return [*others, *move["not_analysed"]]


def _no_move(estate: Mapping[str, Any], words: EstateWords) -> str:
    code = estate["move_unavailable"]
    reason = words.codes.MOVE_UNAVAILABLE.get(code, words.codes.OTHER_MOVE_UNAVAILABLE)
    return f"There is no comparison with AWS to show. {reason}"


def _without_price(move: Mapping[str, Any], words: EstateWords) -> str:
    if not move["not_compared"]:
        return ""
    both, count = _say(move, ALL_PRICED, words), move["without_aws_price"]
    if not count:
        return both
    items = "1 item has" if count == 1 else f"{count:,} items have"
    return f"{both} {items} no AWS price and {'is' if count == 1 else 'are'} not in them."


def _prices(estate: Mapping[str, Any]) -> str:
    return (
        f"AWS prices of {_day(estate['move']['prices_as_of'])} for"
        f" {region_label(estate['target_region'])}, at public list prices."
    )


def _price_notes(estate: Mapping[str, Any], words: EstateWords) -> list[str]:
    move = estate["move"]
    compared = move["comparison"]
    notes = [_prices(estate), _say(move, HOURS, words), _say(move, words.only_compared, words)]
    if compared["items"]:
        no_plan = compared["aws_savings_plan"] is None and compared["aws_on_demand"] is not None
        notes.append(NO_PLAN_TOTAL if no_plan else SAVINGS_PLAN)
    return notes


def _target(one: Mapping[str, Any], words: EstateWords) -> tuple[str, ...]:
    """The service, and the type if there is one."""
    service = words.codes.AWS_SERVICE.get(one["kind"], words.codes.OTHER_AWS_SERVICE)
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


def _confidence(one: Mapping[str, Any], words: EstateWords) -> str:
    """Of the AWS price, so without one there is none."""
    if one["aws_on_demand"] is None:
        return ""
    return words.codes.CONFIDENCE.get(one["confidence"], words.codes.OTHER_CONFIDENCE)


def _reasons(one: Mapping[str, Any], words: EstateWords) -> str:
    # Several unknown codes have one text.
    return _join(
        *dict.fromkeys(words.codes.REASON.get(c, words.codes.OTHER_REASON) for c in one["reasons"])
    )


def _notes(one: Mapping[str, Any], words: EstateWords) -> str:
    return _join(
        *dict.fromkeys(words.codes.NOTE.get(c, words.codes.OTHER_NOTE) for c in one["notes"])
    )


def _unread(one: Mapping[str, Any], words: EstateWords) -> str:
    return ", ".join(
        dict.fromkeys(
            words.codes.UNREAD.get(part, words.codes.OTHER_UNREAD) for part in one["unread"]
        )
    )


def _place_facts(one: Mapping[str, Any], words: EstateWords) -> list[str]:
    """The sentences about one subscription, project or billing account. None when all is well."""
    facts = []
    if one.get("unread"):
        facts.append(f"Not read, or only in part: {_unread(one, words)}.")
    status = one.get("cost_status", "available")
    if status != "available":
        facts.append(words.codes.COST_STATUS.get(status, words.codes.OTHER_COST_STATUS))
    facts += [
        words.codes.WARNING.get(code, words.codes.OTHER_WARNING) for code in one.get("warnings", ())
    ]
    if one.get("other_projects"):
        facts.append(words.codes.OTHER_PROJECTS)
    return list(dict.fromkeys(facts))


def _data_rows(estate: Mapping[str, Any], words: EstateWords) -> list[tuple[str, str]]:
    """What was not read, or has no size, is in no amount. So a 0 is then not a known one."""
    data = estate["move"]["data"]
    unread = {part for one in estate[f"{words.place}s"] for part in one["unread"]}

    def size(field: str, parts: Sequence[str]) -> str:
        # The result does not say which kind the unknown sizes are of. A disk always has one.
        there = any(estate["counts"].get(part) for part in parts)
        unsized = data["unknown_sizes"] and "disks" not in parts and there
        amount: str | None = data[field]
        if amount is None or ((unread.intersection(parts) or unsized) and _is_zero(amount)):
            return NOT_KNOWN
        return amount

    rows = [(label, size(field, parts)) for label, field, parts in words.data]
    total = data["total_gb"]
    incomplete = any(amount == NOT_KNOWN for _, amount in rows)
    known = total is not None and not (incomplete and _is_zero(total))
    return [*rows, ("Total", total if known else NOT_KNOWN)]


def _data_notes(estate: Mapping[str, Any], words: EstateWords) -> list[str]:
    unknown = estate["move"]["data"]["unknown_sizes"]
    unread = {part for one in estate[f"{words.place}s"] for part in one["unread"]}
    parts = dict.fromkeys(part for _, _, parts in words.data for part in parts if part in unread)
    missing = ", ".join(words.codes.UNREAD[part] for part in parts)
    notes = [DATA]
    if unknown:
        notes.append(f"Without {unknown:,} {'item' if unknown == 1 else 'items'} of unknown size.")
    if missing:
        notes.append(f"Without what could not be read of: {missing}.")
    return [*notes, *words.data_notes]


def _not_priced(move: Mapping[str, Any], words: EstateWords) -> list[str]:
    texts = (
        words.codes.NOT_PRICED.get(code, words.codes.OTHER_NOT_PRICED)
        for code in move["not_priced"]
    )
    return list(dict.fromkeys(texts))


def _counts(estate: Mapping[str, Any], words: EstateWords) -> list[tuple[str, int]]:
    """A scale set is counted once, whatever its number of servers."""
    return [(names[1], estate["counts"][kind]) for kind, names in words.codes.KIND.items()]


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
    "Resources",
)


def _csv_rows(
    estate: Mapping[str, Any], assessment_id: str, generated: str, words: EstateWords
) -> Iterator[_Row]:
    move = estate["move"]
    yield CSV_COLUMNS._replace(
        today=_say(move, CSV_COLUMNS.today, words),
        today_usd=_say(move, CSV_COLUMNS.today_usd, words),
        resources=f"{words.cloud} resources",
    )
    yield _Row("Report", "Preview", notes=words.preview)
    yield _Row("Report", "Assessment", assessment_id)
    yield _Row("Report", "Generated", detail=generated)
    yield _Row("Report", f"{words.cloud} estate", detail=estate["label"])
    yield _Row("Report", "Read on", detail=estate["collected_at"])
    yield _Row("Report", "AWS Region to move to", detail=region_label(estate["target_region"]))
    section = "Today's cost"
    month = "" if estate["month"] is None else _month(estate)
    for one in estate["cost"]:
        yield _Row(
            section,
            "Total",
            detail=month,
            currency=one["currency"],
            today=one["total"] or NOT_KNOWN,
        )
        for label, amount in _beside(one, words):
            yield _Row(
                "Not in today's cost",
                label,
                detail=month,
                currency=one["currency"],
                today=amount or NOT_KNOWN,
            )
    if not estate["cost"]:
        yield _Row(section, "Total", today=NOT_KNOWN)
    for note in _today_notes(estate, words):
        yield _Row(section, notes=note)
    if move:
        yield from _csv_comparison(estate, words)
        yield from _csv_items(move, words)
    else:
        yield _Row("Comparison", notes=_no_move(estate, words))
    yield from _csv_read(estate, words)
    if move:
        for label, size in _data_rows(estate, words):
            yield _Row("Data to move", label, size=size)
        for note in _data_notes(estate, words):
            yield _Row("Data to move", notes=note)
        for text in _not_priced(move, words):
            yield _Row("Not in any AWS price here", notes=text)
    for one in estate["cost"]:
        for service in one["by_service"]:
            yield _Row(
                f"Cost by {words.cloud} service",
                service["name"],
                detail=month,
                currency=one["currency"],
                today=service["amount"] or NOT_KNOWN,
            )


def _csv_comparison(estate: Mapping[str, Any], words: EstateWords) -> Iterator[_Row]:
    move = estate["move"]
    section, compared = "Comparison", move["comparison"]
    for note in _estimate(move, words):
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
            notes=_no_saving(compared, words) or _saving_words(move, words),
        )
        yield _Row(
            section,
            _say(move, "Part of today's cost with an unsure AWS price", words),
            today_usd=compared["low_confidence_usd"] or NOT_KNOWN,
            confidence=words.codes.CONFIDENCE["low"],
        )
    else:
        yield _Row(section, "Compared items", count=0, notes=_no_saving(compared, words))
    for note in _size_notes(move, words):
        yield _Row(section, "Sizes", notes=note)
    for note in _commitment_notes(move, words):
        yield _Row(section, "Commitments", notes=note)
    for one in move.get("commitments", ()):
        kind, amounts, end = _commitment(one, words)
        yield _Row("Commitment", kind, one["id"], one["region"], f"Ends: {end}", notes=amounts)
    yield _Row(
        section,
        "All items with an AWS price",
        on_demand=move["aws_on_demand"] or NOT_PRICED,
        plan=move["aws_savings_plan"] or NOT_PRICED,
        notes=_without_price(move, words),
    )
    for note in _price_notes(estate, words):
        yield _Row(section, notes=note)
    section = _say(move, "Parts of today's cost", words)
    for one in move["totals"]:
        currency = one["currency"]
        yield _Row(section, "Total", currency=currency, today=one["total"] or NOT_KNOWN)
        for label, field in _PARTS:
            part = _percent(one["compared_share"], one["compared"])
            share = f"{_say(move, 'Share of the cost that we analysed', words)}: {part}."
            yield _Row(
                section,
                label,
                currency=currency,
                today=one[field] or NOT_KNOWN,
                notes=share if field == "compared" else "",
            )
    yield _Row(section, notes=_say(move, words.shares, words))
    section = "Not compared, by reason"
    for one in move["not_compared"]:
        yield _Row(
            section,
            words.codes.KIND.get(one["kind"], words.codes.OTHER_KIND)[1],
            count=one["items"],
            reasons=words.codes.REASON.get(one["reason"], words.codes.OTHER_REASON),
        )
    yield _Row(section, notes=NOT_COMPARED if move["not_compared"] else ALL_COMPARED)
    section = "Not analysed"
    rest = _rest(move, words)
    for one in rest:
        yield _Row(
            section, one["category"], currency=one["currency"], today=one["amount"] or NOT_KNOWN
        )
    yield _Row(section, notes=words.not_analysed if rest else _say(move, ALL_ANALYSED, words))


def _csv_items(move: Mapping[str, Any], words: EstateWords) -> Iterator[_Row]:
    section, items = "Item", move["items"]
    for one in items:
        named = one["resources"]
        more = one["resources_count"] - len(named)
        yield _Row(
            section,
            words.codes.KIND.get(one["kind"], words.codes.OTHER_KIND)[0],
            one["id"],
            one["region"],
            ", ".join(_target(one, words)),
            one["count"],
            currency=one["currency"] or "",
            today=one["today"] or NOT_KNOWN,
            today_usd=one["today_usd"] or NOT_KNOWN,
            on_demand=one["aws_on_demand"] or NOT_PRICED,
            plan=_with_plan(one) or NOT_PRICED,
            compared="No" if one["reasons"] else "Yes",
            confidence=_confidence(one, words),
            reasons=_reasons(one, words),
            notes=_join(
                _notes(one, words),
                f"It has {more:,} more resources, whose IDs are not here." if more else "",
            ),
            resources="; ".join(named),
        )
    left_out = move["items_count"] - len(items)
    if left_out:
        text = f"The result holds {len(items):,} of {move['items_count']:,} items. The others are"
        yield _Row(section, "More items", count=left_out, notes=f"{text} not in this file.")


def _csv_read(estate: Mapping[str, Any], words: EstateWords) -> Iterator[_Row]:
    for one in estate[f"{words.place}s"]:
        facts = _join(*_place_facts(one, words))
        yield _Row(words.place.capitalize(), one["name"], one["key"], notes=facts)
    if words.payer:
        for one in _payers(estate, words):
            facts = _join(*_place_facts(one, words))
            yield _Row(words.payer.capitalize(), "", one["key"], notes=facts)
    for label, count in _counts(estate, words):
        yield _Row("What the file holds", label, count=count)
    yield _Row("What the file holds", notes=words.hidden)
    counted = (estate["move"] or {}).get("counted", ())
    for one in counted:
        yield _Row("Only in the bill", one["service"], count=one["count"])
    if counted:
        yield _Row("Only in the bill", notes=words.codes.COUNTED)


def _saving_words(move: Mapping[str, Any], words: EstateWords) -> str:
    """So that a figure below zero is not read as a saving."""
    return _join(
        f"On demand: {_saving(move, 'saving_on_demand', words)}.",
        f"With a Savings Plan: {_saving(move, 'saving_savings_plan', words)}.",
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
    _Column("Resource", 157, lines=4),
    _Column("AWS match", 88, lines=2),
    _Column("Today", 70, True, 2),
    _Column("Today (USD)", 62, True, 2),
    _Column("AWS (USD)", 62, True, 2),
    _Column("Savings Plan (USD)", 76, True, 2),
)
_PLACES = (
    _Column("Place", 225, lines=3),
    _Column("ID", 40),
    _Column("Cost", 60),
    _Column("Not read, or only in part", 190, lines=4),
)
_COMMITMENTS = (
    _Column("Commitment", 185, lines=4),
    _Column("For", 180, lines=3),
    _Column("Ends", 150, lines=2),
)
_COUNTED = (_Column("Service", 400, lines=2), _Column("Resources", 115, True))
# A title, the text below it and the first rows of its table stay on one page.
_START = 160


def _layout(
    estate: Mapping[str, Any], assessment_id: str, generated: str, words: EstateWords
) -> list[list[str]]:
    move = estate["move"]
    pages = _Pages()
    pages.text(MARGIN, f"MigrateIQ {words.cloud} to AWS assessment".encode(), 16, bold=True)
    pages.advance(24)
    collected = estate["collected_at"]
    _pairs(
        pages,
        [
            (f"{words.cloud} estate", estate["label"]),
            ("Read on", f"{_day(collected)}, {collected[11:16]} UTC"),
            ("AWS Region to move to", region_label(estate["target_region"])),
            ("Assessment", assessment_id),
            ("Generated", generated),
        ],
    )
    pages.advance(4)
    _paragraph(pages, UNREADABLE_LETTERS)
    _section(pages, "Preview")
    _paragraph(pages, words.preview)
    _section(pages, f"Today's cost{_when(estate)}")
    costs = []
    for c in estate["cost"]:
        costs.append((f"Total in {c['currency']}", _money(c["currency"], c["total"])))
        costs += [
            (f"Not in this total: {label}", _money(c["currency"], amount))
            for label, amount in _beside(c, words)
        ]
    _pairs(pages, costs or [("Total", NOT_KNOWN)])
    pages.advance(4)
    _bullets(pages, _today_notes(estate, words))
    if move:
        _comparison(pages, estate, words)
        _left_out(pages, move, words)
        _items(pages, move, words)
    else:
        _section(pages, "The comparison with AWS")
        _paragraph(pages, _no_move(estate, words))
    _read(pages, estate, words)
    if move:
        _section(pages, "Data to move")
        rows = _data_rows(estate, words)
        _pairs(pages, [(name, _gigabytes(size)) for name, size in rows])
        pages.advance(4)
        _bullets(pages, _data_notes(estate, words))
        _section(pages, "Not in any AWS price here")
        _bullets(pages, _not_priced(move, words))
    for one in estate["cost"]:
        if one["by_service"]:
            _section(pages, f"Cost by {words.cloud} service in {one['currency']}{_when(estate)}")
            _amounts(pages, f"{words.cloud} service", "name", one["currency"], one["by_service"])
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


def _comparison(pages: _Pages, estate: Mapping[str, Any], words: EstateWords) -> None:
    move = estate["move"]
    compared = move["comparison"]
    _section(pages, "The comparison with AWS, a month")
    for note in _estimate(move, words):
        _paragraph(pages, note)
        pages.advance(4)
    if _no_saving(compared, words):
        _paragraph(pages, _no_saving(compared, words))
        pages.advance(4)
    if compared["items"]:
        rows = [
            ("Items that we compared", f"{compared['items']:,}"),
            (_say(move, "Their cost today", words), _usd(compared["today_usd"], NOT_KNOWN)),
            ("The same on AWS, on demand", _usd(compared["aws_on_demand"], NOT_PRICED)),
            ("The same on AWS, with Savings Plans", _usd(compared["aws_savings_plan"], NOT_PRICED)),
        ]
        if compared["no_saving"] is None:
            rows += [
                ("Saving, on demand", _saving(move, "saving_on_demand", words)),
                ("Saving, with Savings Plans", _saving(move, "saving_savings_plan", words)),
            ]
        unsure = _say(move, "Part of their cost today with an unsure AWS price", words)
        rows.append((unsure, _unsure(compared)))
        _pairs(pages, rows)
        pages.advance(4)
    _bullets(pages, _size_notes(move, words))
    _commitments(pages, move, words)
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
        _paragraph(pages, _say(move, words.shares, words))
        pages.advance(4)
    _bullets(pages, _price_notes(estate, words))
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
    _paragraph(pages, _without_price(move, words))


def _commitments(pages: _Pages, move: Mapping[str, Any], words: EstateWords) -> None:
    """Directly below the saving, which does not take them off."""
    notes = _commitment_notes(move, words)
    if notes:
        _bullets(pages, notes)
    found = move.get("commitments", ())
    if found:
        rows = []
        for one in _cut(pages, found, len(found), "first"):
            kind, amounts, end = _commitment(one, words)
            rows.append((((kind, one["id"]), amounts, end), ""))
        _table(pages, _COMMITMENTS, rows)
        pages.advance(4)


def _left_out(pages: _Pages, move: Mapping[str, Any], words: EstateWords) -> None:
    pages.ensure(_START)
    _section(pages, "What is not compared, and why")
    found = move["not_compared"]
    if found:
        _paragraph(pages, NOT_COMPARED)
        pages.advance(4)
        rows = [
            (
                (
                    words.codes.KIND.get(one["kind"], words.codes.OTHER_KIND)[1],
                    words.codes.REASON.get(one["reason"], words.codes.OTHER_REASON),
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
    for one in _rest(move, words):
        by_currency.setdefault(one["currency"], []).append(one)
    _paragraph(pages, words.not_analysed if by_currency else _say(move, ALL_ANALYSED, words))
    for currency, costs in by_currency.items():
        pages.advance(4)
        _amounts(pages, f"{words.cloud} category", "category", currency, costs)


def _item_row(one: Mapping[str, Any], words: EstateWords) -> tuple[_Cells, str]:
    today = NOT_KNOWN if one["today"] is None else _money(one["currency"] or "", one["today"])
    plan = _with_plan(one)
    confidence = _confidence(one, words)
    cells: _Cells = (
        (words.codes.KIND.get(one["kind"], words.codes.OTHER_KIND)[0], one["id"], one["region"]),
        (*_target(one, words), *((f"Confidence: {confidence.lower()}",) if confidence else ())),
        today,
        _figure(one["today_usd"], NOT_KNOWN),
        _figure(one["aws_on_demand"], NOT_PRICED),
        plan if plan == SERVERS_ONLY else _figure(plan, NOT_PRICED),
    )
    named, count = one["resources"][:MAX_PDF_RESOURCES], one["resources_count"]
    more = f" and {count - len(named):,} more" if count > len(named) else ""
    reasons = _reasons(one, words)
    below = _join(
        f"Not compared: {reasons}" if reasons else "",
        _notes(one, words),
        f"It stands for {count:,} resources: {', '.join(named)}{more}." if count > 1 else "",
    )
    return cells, below


def _items(pages: _Pages, move: Mapping[str, Any], words: EstateWords) -> None:
    pages.ensure(_START)
    _section(pages, "The items")
    _paragraph(pages, _say(move, words.items, words))
    pages.advance(4)
    shown = _cut(pages, move["items"], move["items_count"], "first")
    table = [replace(_ITEMS[0], title=f"{words.cloud} resource")]
    for one in _ITEMS[1:]:
        title = _say(move, one.title, words) if one.title in _OF_A_BILL else one.title
        table.append(replace(one, title=title))
    _table(pages, table, (_item_row(one, words) for one in shown))


def _read(pages: _Pages, estate: Mapping[str, Any], words: EstateWords) -> None:
    places = estate[f"{words.place}s"]
    _section(pages, f"What was read from {words.cloud}")
    _pairs(pages, [(label, f"{count:,}") for label, count in _counts(estate, words)])
    pages.advance(4)
    _paragraph(pages, words.hidden)
    pages.advance(4)
    concerned: dict[str, list[str]] = {}
    payers = _payers(estate, words) if words.payer else []
    for one in (*places, *payers):
        name = f"{one['name']} ({one['key']})" if "name" in one else f"{words.payer} {one['key']}"
        for fact in _place_facts(one, words):
            concerned.setdefault(fact, []).append(name)
    _bullets(pages, (f"{fact} {_named(names)}" for fact, names in concerned.items()))
    # Those with something to know come first, because the PDF can leave out the last ones.
    ordered = sorted(places, key=lambda one: not _place_facts(one, words))
    status = {one["key"]: one["cost_status"] for one in payers}
    pages.ensure(_START / 2)
    rows = [
        (
            (
                one["name"],
                one["key"],
                "Read"
                if (status.get(one["billing_account"]) if words.payer else one["cost_status"])
                in WITH_COST
                else NOT_KNOWN,
                _unread(one, words) or "Nothing",
            ),
            "",
        )
        for one in _cut(pages, ordered, len(ordered), "first")
    ]
    first = replace(_PLACES[0], title=words.place.capitalize())
    _table(pages, (first, *_PLACES[1:]), rows)
    counted = (estate["move"] or {}).get("counted", ())
    if counted:
        pages.ensure(_START)
        _section(pages, "Only in the bill")
        _paragraph(pages, words.codes.COUNTED)
        pages.advance(4)
        # At most 50, and the rest as one.
        _table(pages, _COUNTED, (((one["service"], f"{one['count']:,}"), "") for one in counted))


def _named(names: Sequence[str]) -> str:
    more = len(names) - MAX_PDF_NAMES
    text = ", ".join(names[:MAX_PDF_NAMES]) + (f" and {more:,} more" if more > 0 else "")
    return f"This is about {text}."


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def _require_presentable(document: Mapping[str, Any], words: EstateWords) -> None:
    """Rule 13, checked before anything else is read. An estimate must say that it is one: it has a
    date and a source, or neither, and without a month of a bill there are no totals of one."""
    if (
        document.get("kind") != f"{words.code}_estate"
        or document.get("customer_presentable") is not True
        or document.get("pricing_source") != words.cost_source
        or (
            (move := document[words.code]["move"]) is not None
            and document.get("advice_pricing_source") != AWS_PRICE_LIST_SOURCE
        )
        or (
            move is not None
            and document.get(f"{words.code}_pricing_source")
            != (None if _list_prices(move, words) is None else words.list_source)
        )
        or (
            move is not None and words.list_source is None and _list_prices(move, words) is not None
        )
        or (
            move is not None
            and _list_prices(move, words) is None
            and document[words.code]["month"] is None
            and any(one["total"] is not None for one in move["totals"])
        )
    ):
        raise ReportRefusedError("not_customer_presentable")


def build_estate_reports(
    document: Mapping[str, Any],
    words: EstateWords,
    *,
    generated_at: datetime,
    on_progress: Callable[[], None],
    connected: bool = False,
) -> Reports:
    """Both files, or ReportRefusedError for a result that may not be shown to a customer.

    `connected` is True only when MigrateIQ read the estate itself, and nobody uploaded a file.
    `on_progress` is called between the steps. Whatever it raises is not caught.
    """
    _require_presentable(document, words)
    words = replace(words, source=source_note(words.cloud, connected=connected))
    estate, assessment_id = document[words.code], document["assessment_id"]
    generated = f"{generated_at.astimezone(UTC):%Y-%m-%d %H:%M UTC}"
    title = f"MigrateIQ {words.cloud} to AWS assessment {assessment_id}"
    pdf = _assemble(_layout(estate, assessment_id, generated, words), title)
    on_progress()
    return Reports(pdf=pdf, csv=_csv_bytes(_csv_rows(estate, assessment_id, generated, words)))
