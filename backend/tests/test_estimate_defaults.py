"""Pilot estimate defaults: power state, per-service summary, licences, assumptions.

The oracles here read only the stored result document (strings in cents) and the inputs, never
core/estimate.py, so a bug there cannot be copied into the expectation.
"""

from __future__ import annotations

import json
import random
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from api_helpers import REPORTS_BUCKET, response_body
from core_helpers import csv_row, to_csv
from migrateiq.common.auth import TenantContext
from migrateiq.common.tenancy import TenantRepository
from migrateiq.core import inventory
from migrateiq.core.estimate import assumptions
from migrateiq.core.inventory import Environment, PowerState, Server
from migrateiq.core.price_snapshot import load_snapshot
from migrateiq.core.pricing import AWS_PRICE_LIST_SOURCE, JsonPricingProvider
from migrateiq.core.report import (
    ReportDataError,
    ReportRefusedError,
    build_csv,
    build_pdf,
    build_reports,
)
from migrateiq.core.sizing import SizingOptions, SizingReport, size_servers
from migrateiq.core.tco import compute_tco
from migrateiq.services.processing import result_document
from pricing_stub import StaticProvider
from report_helpers import GENERATED_AT, csv_cells, document, pdf_text, server_doc
from rvtools_builders import Vm, build_rvtools_workbook
from test_assessment_get import complete, get

ID = "0b0e8f4e-5b7a-4bd5-9a43-2f9d7f0ad002"
FIXTURE = Path(__file__).parent / "fixtures" / "pricing_fixture.json"
SNAPSHOT = (
    Path(__file__).parents[1] / "src" / "migrateiq" / "core" / "price_snapshots" / "ap-south-1.json"
)
LINUX = "Ubuntu 22.04"
RHEL = "Red Hat Enterprise Linux 8 (64-bit)"
SUSE = "SUSE Linux Enterprise 15 (64-bit)"
WINDOWS = "Microsoft Windows Server 2019 (64-bit)"
SQL_WINDOWS = "Microsoft Windows Server 2019 with SQL Server"
CENT = Decimal("0.01")


def srv(
    name: str,
    power: PowerState = PowerState.UNKNOWN,
    *,
    os: str = LINUX,
    vcpu: int = 4,
    memory_gb: float = 16,
    storage_gb: float = 100.5,
    in_use: float | None = None,
    environment: Environment = Environment.PRODUCTION,
) -> Server:
    return Server(
        name=name,
        os=os,
        vcpu=vcpu,
        memory_gb=memory_gb,
        storage_gb=storage_gb,
        cpu_utilisation_pct=None,
        memory_utilisation_pct=None,
        environment=environment,
        storage_in_use_gb=in_use,
        power_state=power,
    )


def presentable(report: SizingReport) -> SizingReport:
    """Test-only: treat a stub-priced report as the real source to exercise the report code."""
    return replace(report, pricing_source=AWS_PRICE_LIST_SOURCE, presentable=True)


def build(servers: list[Server], *, options: SizingOptions | None = None, real: bool = True):
    report = size_servers(servers, StaticProvider(), options)
    if real:
        report = presentable(report)
    tco = compute_tco(Decimal("1000.00"), report)
    return report, tco, result_document(ID, servers, report, tco)


# ---------------------------------------------------------------------------
# Parser


class TestPowerStateParsing:
    def test_rvtools_powerstate_is_read(self) -> None:
        vms = [
            Vm("a", power="poweredOn", vm_id="vm-1"),
            Vm("b", power="poweredOff", vm_id="vm-2"),
            Vm("c", power="Suspended", vm_id="vm-3"),
            Vm("d", power="something-new", vm_id="vm-4"),
        ]
        result = inventory.parse_rvtools_xlsx(build_rvtools_workbook(vms))
        assert result.ok, result.errors
        assert {s.name: s.power_state for s in result.servers} == {
            "a": PowerState.ON,
            "b": PowerState.OFF,
            "c": PowerState.SUSPENDED,
            "d": PowerState.UNKNOWN,
        }

    def test_csv_has_no_power_state(self) -> None:
        result = inventory.parse_csv(to_csv([csv_row("a")]))
        assert [s.power_state for s in result.servers] == [PowerState.UNKNOWN]

    def test_a_server_defaults_to_unknown(self) -> None:
        assert srv("x").power_state is PowerState.UNKNOWN


# ---------------------------------------------------------------------------
# Exclusion and per-service oracle


def oracle(servers: list[Server], doc: dict[str, Any]) -> dict[str, Any]:
    """Expected figures from the inputs and the per-server strings of the stored document."""
    rows = list(zip(servers, doc["servers"], strict=True))
    inc = [
        (s, d)
        for s, d in rows
        if s.power_state not in (PowerState.OFF, PowerState.SUSPENDED) and d["status"] == "sized"
    ]
    exc = [
        (s, d)
        for s, d in rows
        if s.power_state in (PowerState.OFF, PowerState.SUSPENDED) and d["status"] == "sized"
    ]
    total = sum((Decimal(d["on_demand_monthly"]) for _, d in inc), Decimal(0))
    ebs = sum((Decimal(d["storage_monthly"]) for _, d in inc), Decimal(0))
    return {
        "total": total,
        "ebs": ebs,
        "ec2": total - ebs,
        "included": len(inc),
        "would_add": sum((Decimal(d["on_demand_monthly"]) for _, d in exc), Decimal(0)),
        "excluded": sum(
            1 for s, _ in rows if s.power_state in (PowerState.OFF, PowerState.SUSPENDED)
        ),
    }


def random_estate(seed: int) -> list[Server]:
    rng = random.Random(seed)  # noqa: S311 - a seeded test generator, not security
    states = list(PowerState)
    oses = [LINUX, RHEL, SUSE, WINDOWS, SQL_WINDOWS, "Solaris 11"]
    return [
        srv(
            f"s{n}",
            rng.choice(states),
            os=rng.choice(oses),
            vcpu=rng.choice([1, 2, 4, 8, 16, 2000]),  # 2000 does not fit: unsized
            memory_gb=rng.choice([2, 8, 16, 64, 500]),
            storage_gb=rng.choice([0, 1, 33.3, 100.5, 2047.9]),
        )
        for n in range(rng.randint(0, 25))
    ]


class TestExclusionAndServiceSummary:
    @pytest.mark.parametrize("seed", range(40))
    def test_totals_match_the_oracle_and_add_up_exactly(self, seed: int) -> None:
        servers = random_estate(seed)
        _, tco, doc = build(servers)
        want = oracle(servers, doc)
        assert Decimal(doc["tco"]["aws_on_demand_monthly"]) == want["total"]
        assert tco.servers_priced == want["included"]
        assert tco.servers_excluded == want["excluded"]
        assert Decimal(doc["tco"]["excluded_would_add_monthly"]) == want["would_add"]
        block = doc["service_summary"]
        lines = {line["id"]: line for line in block["lines"]}
        assert Decimal(lines["ec2"]["monthly"]) == want["ec2"]
        for entry in doc["servers"]:
            if entry["included"] and entry["status"] == "sized":
                ec2_part = Decimal(entry["on_demand_monthly"]) - Decimal(entry["storage_monthly"])
                assert ec2_part >= 0
        assert Decimal(lines["ebs"]["monthly"]) == want["ebs"]
        assert lines["ec2"]["service"] == "Amazon EC2 (compute)"
        assert lines["ebs"]["service"] == "Amazon EBS (gp3 storage)"
        assert lines["ec2"]["servers"] == want["included"]
        # The invariant: the parts add to the TCO total exactly, with no rounding of their own.
        assert (
            Decimal(lines["ec2"]["monthly"]) + Decimal(lines["ebs"]["monthly"])
            == Decimal(block["total_monthly"])
            == Decimal(doc["tco"]["aws_on_demand_monthly"])
        )
        for line in block["lines"]:
            assert Decimal(line["monthly"]) == Decimal(line["monthly"]).quantize(CENT)

    def test_off_and_suspended_are_out_unknown_and_on_are_in(self) -> None:
        servers = [
            srv("on", PowerState.ON),
            srv("unk", PowerState.UNKNOWN),
            srv("off", PowerState.OFF),
            srv("sus", PowerState.SUSPENDED),
        ]
        _, tco, doc = build(servers)
        flags = {d["name"]: (d["included"], d["power_state"]) for d in doc["servers"]}
        assert flags == {
            "on": (True, "on"),
            "unk": (True, "unknown"),
            "off": (False, "off"),
            "sus": (False, "suspended"),
        }
        assert (tco.servers_total, tco.servers_priced, tco.servers_excluded) == (4, 2, 2)
        each = Decimal(doc["servers"][0]["on_demand_monthly"])
        assert Decimal(doc["tco"]["aws_on_demand_monthly"]) == each * 2
        assert Decimal(doc["tco"]["excluded_would_add_monthly"]) == each * 2

    def test_excluding_a_server_does_not_change_the_rest(self) -> None:
        kept = [srv("a", PowerState.ON), srv("b")]
        _, only, _ = build(kept)
        _, with_off, _ = build([*kept, srv("c", PowerState.OFF, vcpu=32, memory_gb=128)])
        assert only.aws_on_demand_monthly == with_off.aws_on_demand_monthly
        assert only.servers_sized_on_allocated == with_off.servers_sized_on_allocated
        assert with_off.excluded_would_add_monthly > 0

    def test_excluded_unsizable_server_has_no_would_cost(self) -> None:
        _, tco, doc = build([srv("big", PowerState.OFF, vcpu=2000), srv("a")])
        assert tco.servers_excluded == 1
        assert tco.servers_excluded_unpriced == 1
        assert tco.excluded_would_add_monthly == 0
        assert tco.is_complete is True  # an excluded server does not make the total incomplete
        assert doc["servers"][0]["on_demand_monthly"] is None

    SAVING_FIELDS = (
        "saving_on_demand_monthly",
        "saving_on_demand_pct",
        "saving_on_demand_annual",
        "cheaper_on_aws_on_demand",
        "saving_one_year_sp_monthly",
        "saving_one_year_sp_pct",
        "saving_one_year_sp_annual",
        "cheaper_on_aws_one_year_sp",
    )

    @pytest.mark.parametrize(
        "servers",
        [
            [srv("a", PowerState.OFF), srv("b", PowerState.OFF)],
            [srv("a", PowerState.SUSPENDED), srv("b", PowerState.SUSPENDED)],
            [srv("a", PowerState.OFF), srv("b", PowerState.SUSPENDED)],
            [srv("a", vcpu=2000), srv("b", vcpu=3000)],  # all unsized
            [srv("a", PowerState.OFF), srv("b", vcpu=2000)],  # off plus unsized
            [],
        ],
        ids=["all-off", "all-suspended", "off-and-suspended", "all-unsized", "mixed-none", "empty"],
    )
    def test_no_priced_server_means_no_saving(self, servers: list[Server]) -> None:
        _, tco, doc = build(servers)
        assert tco.servers_priced == 0
        assert tco.aws_on_demand_monthly == 0
        assert doc["service_summary"]["total_monthly"] == "0.00"
        assert tco.comparison_available is False
        assert doc["tco"]["comparison_unavailable_reason"] == "No running servers to compare"
        for name in self.SAVING_FIELDS:
            assert doc["tco"][name] is None, name
        # Reports say so instead of a 100 % saving.
        cells = csv_cells(build_csv(doc, generated_at=GENERATED_AT))
        row = next(r for r in cells if r and r[0].startswith("Comparison with current cost"))
        assert row[1] == "No running servers to compare"
        values = {r[0]: r[1] for r in cells if len(r) == 2}
        assert values["Monthly saving, On-Demand"] == "n/a"
        assert values["Saving, On-Demand"] == "n/a"
        assert "100" not in values["Saving, On-Demand"]
        text = pdf_lines(build_pdf(doc, generated_at=GENERATED_AT))
        assert "No running servers to compare" in text

    def test_one_priced_server_keeps_the_comparison(self) -> None:
        _, tco, doc = build([srv("a", PowerState.OFF), srv("b")])
        assert tco.comparison_available is True
        assert doc["tco"]["comparison_unavailable_reason"] is None
        assert tco.saving_on_demand_monthly == Decimal("1000.00") - tco.aws_on_demand_monthly
        assert tco.cheaper_on_aws_on_demand is True
        cells = csv_cells(build_csv(doc, generated_at=GENERATED_AT))
        assert not any(r and r[0].startswith("Comparison with current cost") for r in cells)

    def test_in_use_storage_is_information_only(self) -> None:
        small, big = srv("a", in_use=1.0), srv("a", in_use=99.0)
        _, _, doc_small = build([small])
        _, _, doc_big = build([big])
        assert doc_small["servers"][0]["storage_in_use_gb"] == 1.0
        assert doc_big["servers"][0]["storage_in_use_gb"] == 99.0
        assert (
            doc_small["servers"][0]["storage_monthly"] == doc_big["servers"][0]["storage_monthly"]
        )
        assert doc_small["tco"]["aws_on_demand_monthly"] == doc_big["tco"]["aws_on_demand_monthly"]
        assert doc_small["servers"][0]["storage_gb"] == 100.5  # priced on provisioned
        assert build([srv("n")])[2]["servers"][0]["storage_in_use_gb"] is None

    def test_rvtools_end_to_end_from_the_parser(self) -> None:
        vms = [
            Vm("on-1", power="poweredOn", vm_id="vm-1"),
            Vm("off-1", power="poweredOff", vm_id="vm-2"),
        ]
        parsed = inventory.parse_rvtools_xlsx(build_rvtools_workbook(vms))
        _, tco, doc = build(list(parsed.servers))
        assert (tco.servers_priced, tco.servers_excluded) == (1, 1)
        assert [d["included"] for d in doc["servers"]] == [True, False]


# ---------------------------------------------------------------------------
# Licences


class TestLicencesNotIncluded:
    def test_counts_by_kind_for_servers_in_the_total_only(self) -> None:
        servers = [
            srv("r1", os=RHEL),
            srv("r2", PowerState.ON, os="Red Hat Enterprise Linux 9"),
            srv("su", os=SUSE),
            srv("sqlos", os=SQL_WINDOWS),
            srv("sqlprod01", os=WINDOWS),
            srv("PROD-ORACLE-RAC-01"),
            srv("odd", os="Solaris 11"),
            srv("plain"),
            srv("off-rhel", PowerState.OFF, os=RHEL),  # excluded: not counted
            srv("big-rhel", os=RHEL, vcpu=2000),  # unsized: not in the total, not counted
        ]
        _, tco, doc = build(servers)
        counts = {k["id"]: k["servers"] for k in doc["licences_not_included"]["by_kind"]}
        assert counts == {
            "rhel": 2,
            "suse": 1,
            "sql_server": 2,
            "oracle_database": 1,
            "unknown_os": 1,
        }
        labels = [k["label"] for k in doc["licences_not_included"]["by_kind"]]
        assert labels[:4] == [
            "Red Hat Enterprise Linux",
            "SUSE Linux Enterprise",
            "SQL Server",
            "Oracle Database",
        ]
        assert tco.servers_licence_not_priced == 6  # unchanged meaning, excluded left out

    def test_no_flags_means_all_zero(self) -> None:
        _, _, doc = build([srv("a"), srv("b")])
        assert {k["servers"] for k in doc["licences_not_included"]["by_kind"]} == {0}


# ---------------------------------------------------------------------------
# Assumptions


class TestAssumptions:
    def test_ids_and_shape(self) -> None:
        _, _, doc = build([srv("a")])
        items = doc["assumptions"]
        assert [i["id"] for i in items] == [
            "power_state",
            "storage_basis",
            "licence_model",
            "pricing_basis",
            "headroom",
            "utilisation_floor",
            "utilisation_source",
            "current_cost_currency",
        ]
        for item in items:
            assert set(item) == {"id", "text", "value"}
            assert item["text"].strip() and item["value"].strip()
        values = {i["id"]: i["value"] for i in items}
        assert values["current_cost_currency"] == "USD"
        assert "BYOL" in values["licence_model"]
        assert values["storage_basis"] == "Provisioned size"

    def test_figures_follow_the_sizing_options_not_a_copy(self) -> None:
        defaults = SizingOptions()
        _, _, doc = build([srv("a")])
        values = {i["id"]: i["value"] for i in doc["assumptions"]}
        assert values["headroom"] == "25%" and defaults.headroom == 1.25
        assert values["utilisation_floor"] == "10%" and defaults.utilisation_floor_pct == 10.0
        _, _, other = build(
            [srv("a")], options=SizingOptions(headroom=1.5, utilisation_floor_pct=20)
        )
        values = {i["id"]: i["value"] for i in other["assumptions"]}
        assert values["headroom"] == "50%"
        assert values["utilisation_floor"] == "20%"

    def test_pricing_basis_names_region_and_snapshot_date(self) -> None:
        raw = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
        moment = datetime.strptime(raw["generated_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        snapshot = load_snapshot(SNAPSHOT, now=moment + timedelta(days=1))
        report = size_servers([srv("a")], snapshot)
        value = {i["id"]: i["value"] for i in assumptions(report)}["pricing_basis"]
        assert report.price_snapshot_date == snapshot.generated_at.strftime("%Y-%m-%d")
        assert report.price_snapshot_date in value
        assert snapshot.region in value and "On-Demand" in value
        stub = {
            i["id"]: i["value"] for i in assumptions(size_servers([srv("a")], StaticProvider()))
        }
        assert "snapshot not recorded" in stub["pricing_basis"]


# ---------------------------------------------------------------------------
# Reports


def pdf_lines(data: bytes) -> str:
    return "\n".join(pdf_text(data))


class TestReports:
    def servers(self) -> list[Server]:
        return [
            srv("live-01", PowerState.ON),
            srv("rhel-01", os=RHEL),
            srv("off-01", PowerState.OFF, vcpu=8, memory_gb=32, in_use=12.5),
        ]

    def test_csv_shows_the_new_sections(self) -> None:
        _, tco, doc = build(self.servers())
        cells = csv_cells(build_csv(doc, generated_at=GENERATED_AT))
        flat = [" | ".join(r) for r in cells]
        assert any(r.startswith("Monthly cost by AWS service, On-Demand") for r in flat)
        ec2 = next(r for r in cells if r and r[0] == "Amazon EC2 (compute)")
        ebs = next(r for r in cells if r and r[0] == "Amazon EBS (gp3 storage)")
        total = next(r for r in cells if r and r[0].startswith("Total (equals AWS On-Demand"))
        assert ec2[1] == ebs[1] == "2"
        assert total[2] == f"{tco.aws_on_demand_monthly} USD"
        assert Decimal(ec2[2].split()[0]) + Decimal(ebs[2].split()[0]) == tco.aws_on_demand_monthly
        header = next(i for i, r in enumerate(cells) if r and r[0].startswith("Servers left out"))
        row = next(r for r in cells[header:] if r and r[0] == "off-01")
        assert row[1] == "Powered off" and row[2] == "8"
        assert row[5].endswith("USD") and row[5] != "not priced"
        licence = next(r for r in cells if r and r[0] == "Red Hat Enterprise Linux")
        assert licence[1] == "1"
        assumptions_start = next(i for i, r in enumerate(cells) if r == ["Assumption", "Value"])
        assert any("Provisioned size" in r for r in cells[assumptions_start:])
        names = [r[0] for r in cells if len(r) > 15]
        assert "off-01" not in names  # the server table lists servers in the total only
        assert next(r for r in cells if r and r[0] == "Server" and len(r) > 15)[-2:] == [
            "Power state",
            "Storage in use GiB (information only)",
        ]
        assert any(
            r[:2] == ["Servers left out: powered off or suspended", "1 (not in any total above)"]
            for r in cells
        )

    def test_pdf_shows_the_new_sections(self) -> None:
        _, tco, doc = build(self.servers())
        text = pdf_lines(build_pdf(doc, generated_at=GENERATED_AT))
        for want in (
            "Monthly cost by AWS service, On-Demand",
            "Amazon EC2 (compute)",
            "Amazon EBS (gp3 storage)",
            "Servers left out of the total: powered off or suspended",
            "off-01",
            "Powered off",
            "Licences not included in the total",
            "Red Hat Enterprise Linux",
            "Assumptions",
            "Provisioned size",
            f"{tco.aws_on_demand_monthly} USD",
        ):
            assert want in text, want
        # The sizing table and the findings leave the excluded server out.
        assert text.count("off-01") == 1

    def test_the_region_of_the_prices_is_named_above_the_totals(self) -> None:
        _, _, doc = build([srv("a")])
        assert doc["pricing_region"] == {"code": "ap-south-1", "name": "Asia Pacific (Mumbai)"}
        doc["pricing_region"] = {"code": "sa-east-1", "name": "South America (Sao Paulo)"}
        reports = build_reports(doc, generated_at=GENERATED_AT)
        label, region = "AWS Region of the prices", "South America (Sao Paulo), sa-east-1"
        first = [r[0] for r in csv_cells(reports.csv) if r]
        assert [label, region] in csv_cells(reports.csv)
        assert first.index(label) < first.index("Current monthly cost")
        text = pdf_lines(reports.pdf)
        assert text.index(label) < text.index(region) < text.index("Current monthly cost")

    @pytest.mark.parametrize("bad", ["ap-south-1", [], {"code": 1, "name": "x"}, {"code": "x"}])
    def test_a_malformed_region_is_refused_not_guessed(self, bad: object) -> None:
        _, _, doc = build([srv("a")])
        with pytest.raises(ReportDataError):
            build_csv({**doc, "pricing_region": bad}, generated_at=GENERATED_AT)

    def test_a_cell_in_the_excluded_table_is_neutralised(self) -> None:
        _, _, doc = build([srv("a"), srv("=HYPERLINK(1)", PowerState.OFF)])
        cells = csv_cells(build_csv(doc, generated_at=GENERATED_AT))
        assert [r[0:1] for r in cells if r and "HYPERLINK" in r[0]][0] == ["'=HYPERLINK(1)"]

    def test_a_result_stored_before_these_keys_still_renders(self) -> None:
        old = document([server_doc("old-01"), server_doc("old-02")])
        for key in ("pricing_region", "service_summary", "licences_not_included", "assumptions"):
            assert key not in old
        for name in ("servers_excluded", "excluded_would_add_monthly"):
            assert name not in old["tco"]
        reports = build_reports(old, generated_at=GENERATED_AT)
        text = pdf_lines(reports.pdf)
        assert "old-01" in text
        assert "Assumptions" not in text and "Servers left out" not in text
        assert "Licences not included" not in text
        assert "AWS Region of the prices" not in text
        flat = [" | ".join(r) for r in csv_cells(reports.csv)]
        assert not any(r.startswith("Assumption") or "Servers left out" in r for r in flat)
        assert any(r.startswith("old-01") for r in flat)

    def test_fixture_derived_results_are_still_refused(self) -> None:
        provider = JsonPricingProvider.from_path(FIXTURE)
        servers = [srv("a"), srv("b", PowerState.OFF)]
        report = size_servers(servers, provider)
        tco = compute_tco(Decimal("1000.00"), report)
        doc = result_document(ID, servers, report, tco)
        assert doc["tco"]["customer_presentable"] is False
        assert doc["tco"]["pricing_source"] != AWS_PRICE_LIST_SOURCE
        assert "service_summary" in doc  # present in the stored form, but never reportable
        for builder in (build_pdf, build_csv, build_reports):
            with pytest.raises(ReportRefusedError):
                builder(doc, generated_at=GENERATED_AT)
        # Flipping only one of the two guards is not enough either.
        for tweak in ({"customer_presentable": True}, {"pricing_source": AWS_PRICE_LIST_SOURCE}):
            forged = {**doc, "tco": {**doc["tco"], **tweak}}
            with pytest.raises(ReportRefusedError):
                build_csv(forged, generated_at=GENERATED_AT)


# ---------------------------------------------------------------------------
# API result shape


class TestApiResult:
    def test_new_blocks_are_returned_for_a_presentable_result(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assessment = complete(api_env, monkeypatch, servers=2)
        body = response_body(get("tenant-a", assessment.assessment_id))
        assert [line["id"] for line in body["service_summary"]["lines"]] == ["ec2", "ebs"]
        assert body["service_summary"]["total_monthly"] == body["tco"]["aws_on_demand_monthly"]
        assert len(body["licences_not_included"]["by_kind"]) == 5
        assert body["assumptions"][0]["id"] == "power_state"
        assert body["pricing_region"] == {"code": "ap-south-1", "name": "Asia Pacific (Mumbai)"}
        assert body["tco"]["servers_excluded"] == 0
        assert body["summary"]["servers_excluded"] == 0
        assert all(s["included"] is True and s["power_state"] == "unknown" for s in body["servers"])

    def test_an_older_stored_result_is_returned_without_the_blocks(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assessment = complete(api_env, monkeypatch, servers=2)
        item = TenantRepository(api_env.table, TenantContext("tenant-a")).get_item(assessment.sk)
        assert item is not None
        stored = api_env.s3.get_object(Bucket=REPORTS_BUCKET, Key=item["result_key"])["Body"].read()
        stored_doc = json.loads(stored)
        for key in ("pricing_region", "service_summary", "licences_not_included", "assumptions"):
            stored_doc.pop(key)
        api_env.s3.put_object(
            Bucket=REPORTS_BUCKET, Key=item["result_key"], Body=json.dumps(stored_doc).encode()
        )
        response = get("tenant-a", assessment.assessment_id)
        assert response["statusCode"] == 200
        body = response_body(response)
        assert "service_summary" not in body and "assumptions" not in body
        assert "pricing_region" not in body
        assert body["tco"]["aws_on_demand_monthly"]

    def test_the_fixture_source_is_still_refused_with_the_new_blocks(
        self, api_env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assessment = complete(api_env, monkeypatch, source="fixture")
        response = get("tenant-a", assessment.assessment_id)
        assert response["statusCode"] == 503
        assert "service_summary" not in response["body"]
        assert "aws_on_demand_monthly" not in response["body"]
