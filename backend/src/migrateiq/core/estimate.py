"""What the estimate rests on and how it splits: per-service monthly summary, licences not in
the price, and the assumptions shown to the customer. Pure: no AWS, no I/O.

Everything here is derived from a `SizingReport`, so it can only describe what sizing did.
Powered-off and suspended servers (`ServerSizing.in_estimate` false) are in none of it.

Per-service split: a server's monthly line is compute plus storage rounded half-up to cents
(`tco.server_on_demand_monthly`). Its storage part is that storage rounded to cents and its
compute part is the line minus the storage part, so the two parts add to the line exactly. The
service totals are sums of those parts, so they add to the TCO On-Demand total to the cent, with
no further rounding.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from migrateiq.core.inventory import SkipReason
from migrateiq.core.regions import REGION_NAMES, region_label
from migrateiq.core.sizing import (
    HOURS_PER_MONTH,
    LICENCE_KINDS,
    LICENCE_ORACLE,
    LICENCE_RHEL,
    LICENCE_SQL_SERVER,
    LICENCE_SUSE,
    LICENCE_UNKNOWN_OS,
    SizingReport,
    SizingStatus,
)
from migrateiq.core.tco import CURRENCY, _cents, server_on_demand_monthly

SERVICE_EC2 = ("ec2", "Amazon EC2 (compute)")
SERVICE_EBS = ("ebs", "Amazon EBS (gp3 storage)")

LICENCE_LABELS = {
    LICENCE_RHEL: "Red Hat Enterprise Linux",
    LICENCE_SUSE: "SUSE Linux Enterprise",
    LICENCE_SQL_SERVER: "SQL Server",
    LICENCE_ORACLE: "Oracle Database",
    LICENCE_UNKNOWN_OS: "Operating system not recognised (priced as Linux)",
}

SKIP_LABELS = {
    SkipReason.TEMPLATE: ("template", "templates"),
    SkipReason.SRM_PLACEHOLDER: ("SRM placeholder", "SRM placeholders"),
    SkipReason.CLUSTER_VM: ("vSphere cluster VM (vCLS)", "vSphere cluster VMs (vCLS)"),
    SkipReason.UNREADABLE: ("unreadable entry", "unreadable entries"),
}


@dataclass(frozen=True, slots=True)
class ServiceLine:
    id: str
    service: str
    servers: int
    monthly: Decimal


def _priced_in_estimate(report: SizingReport) -> list[Any]:
    return [r for r in report.results if r.in_estimate and r.status is SizingStatus.SIZED]


def service_summary(report: SizingReport) -> tuple[ServiceLine, ...]:
    """Monthly On-Demand cost per AWS service for the servers in the estimate."""
    ec2 = ebs = Decimal(0)
    ec2_servers = ebs_servers = 0
    for result in _priced_in_estimate(report):
        line = server_on_demand_monthly(result)
        storage = _cents(result.storage_monthly)
        ec2 += line - storage
        ebs += storage
        ec2_servers += 1
        if result.storage_gb > 0:
            ebs_servers += 1
    return (
        ServiceLine(SERVICE_EC2[0], SERVICE_EC2[1], ec2_servers, _cents(ec2)),
        ServiceLine(SERVICE_EBS[0], SERVICE_EBS[1], ebs_servers, _cents(ebs)),
    )


def licences_not_included(report: SizingReport) -> dict[str, int]:
    """Servers in the total, by the kind of licence (or unrecognised OS) not in their price.

    A server can have more than one kind, so the counts may add to more than the server count.
    """
    counts = dict.fromkeys(LICENCE_KINDS, 0)
    for result in _priced_in_estimate(report):
        for kind in set(result.licence_kinds):
            counts[kind] += 1
    return counts


def _percent(value: float) -> str:
    return f"{Decimal(repr(value)).normalize():f}%"


def assumptions(report: SizingReport) -> list[dict[str, str]]:
    """The assumptions the estimate rests on: id, plain-language text (with the reason), value.

    Figures are read from the code that applies them (`SizingOptions`, the price snapshot), not
    typed here.
    """
    options = report.options
    headroom_pct = (Decimal(repr(options.headroom)) - 1) * 100
    snapshot = report.price_snapshot_date or "not recorded"
    return [
        {
            "id": "power_state",
            "text": (
                "Servers that the export shows as powered off or suspended are not in the total "
                "or the per-service summary: they are not running, so they are not a running "
                "cost today. They are listed separately with what they would cost per month "
                "if migrated. Servers whose power state is unknown (CSV files, or exports "
                "without a power state column) are treated as powered on."
            ),
            "value": "Powered off and suspended excluded; unknown treated as on",
        },
        {
            "id": "storage_basis",
            "text": (
                "Storage is priced on the provisioned disk size, rounded up to whole GiB, because "
                "that is what an EBS volume is billed on. Space in use is shown beside it where "
                "the export has it, for information only; it does not change the price."
            ),
            "value": "Provisioned size",
        },
        {
            "id": "licence_model",
            "text": (
                "Licences are bring-your-own (BYOL): the price is the base operating system rate "
                "without a Red Hat, SUSE, SQL Server or Oracle licence premium. Servers where "
                "one of these was detected are listed under Licences not included. SQL Server "
                "and Oracle are detected from the OS text or the server name, so the list may be "
                "incomplete."
            ),
            "value": "Bring your own licence (BYOL)",
        },
        {
            "id": "pricing_basis",
            "text": (
                "Prices are AWS On-Demand rates at the Linux or Windows base rate for the "
                f"region shown here, from the AWS Price List snapshot dated {snapshot}, for "
                f"{HOURS_PER_MONTH} hours a month. Data transfer, backup and support are not "
                "included."
            ),
            "value": (
                f"On-Demand, Linux/Windows base rates, {region_label(report.region)}, "
                f"snapshot {snapshot}"
            ),
        },
        {
            "id": "headroom",
            "text": (
                "Where utilisation is declared (CSV template), required vCPU and memory are the "
                "measured peak plus a safety margin, never more than allocated, so a spike does "
                "not exhaust the instance."
            ),
            "value": _percent(float(headroom_pct)),
        },
        {
            "id": "utilisation_floor",
            "text": (
                "A declared utilisation below this figure is treated as this figure, because a "
                "very low reading is rarely a safe basis for a smaller instance."
            ),
            "value": _percent(options.utilisation_floor_pct),
        },
        {
            "id": "utilisation_source",
            "text": (
                "Utilisation in an RVTools export is a single sample, not a peak, so it is not "
                "used for sizing: those servers are sized on allocated vCPU and memory, which "
                "can over-size them. Peak utilisation declared in the CSV template is used."
            ),
            "value": "RVTools utilisation not used; allocated capacity",
        },
        {
            "id": "current_cost_currency",
            "text": (
                "The current monthly cost is the figure you entered, taken as US dollars (USD), "
                "the same currency as the AWS prices, so the saving compares like with like."
            ),
            "value": CURRENCY,
        },
    ]


def rows_left_out(skipped: Mapping[SkipReason, int]) -> list[dict[str, str]]:
    """What the parser left out of the inventory, as one more assumption; empty if nothing."""
    counts = [
        f"{skipped[reason]} {one if skipped[reason] == 1 else many}"
        for reason, (one, many) in SKIP_LABELS.items()
        if skipped.get(reason)
    ]
    if not counts:
        return []
    return [
        {
            "id": "rows_left_out",
            "text": (
                "Rows of the export that are not servers to migrate are not in the inventory: "
                "templates, SRM placeholders (the real server is listed at the protected site), "
                "the small vCLS machines that vSphere runs for itself, and entries that vCenter "
                "marks inaccessible, orphaned or invalid and that have no CPU, memory or disk "
                "size. To see those entries, filter the Connection state column of your export. "
                "If one is a server you still need, repair it in vCenter and export again."
            ),
            "value": ", ".join(counts),
        }
    ]


def estimate_documents(
    report: SizingReport, skipped: Mapping[SkipReason, int] | None = None
) -> dict[str, Any]:
    """The JSON-ready blocks stored in the result document."""
    lines = service_summary(report)
    counts = licences_not_included(report)
    priced = _priced_in_estimate(report)
    return {
        # The Region whose prices were used. Absent in results stored before it was a choice.
        "pricing_region": {
            "code": report.region,
            "name": REGION_NAMES.get(report.region, report.region),
        },
        "service_summary": {
            "currency": CURRENCY,
            "servers": len(priced),
            "total_monthly": str(_cents(sum((line.monthly for line in lines), Decimal(0)))),
            "lines": [
                {
                    "id": line.id,
                    "service": line.service,
                    "servers": line.servers,
                    "monthly": str(line.monthly),
                }
                for line in lines
            ],
        },
        "licences_not_included": {
            "by_kind": [
                {"id": kind, "label": LICENCE_LABELS[kind], "servers": counts[kind]}
                for kind in LICENCE_KINDS
            ],
        },
        "assumptions": [*assumptions(report), *rows_left_out(skipped or {})],
    }
