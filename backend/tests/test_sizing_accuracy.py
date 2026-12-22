"""Accuracy of sizing and pricing against the committed AWS Price List snapshot.

The expected answers come from an independent oracle written here from the published rules
(docs/sizing-rules.md): it reads the raw snapshot JSON itself and never calls the code under test.
The oracle is deliberately naive (a linear scan with plain Decimal arithmetic) so a bug in the
sizing code cannot be copied into it.
"""

from __future__ import annotations

import json
import math
import random
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

import pytest

from migrateiq.core.inventory import Environment, Server
from migrateiq.core.price_snapshot import SnapshotPricingProvider, load_snapshot
from migrateiq.core.pricing import Architecture, Category
from migrateiq.core.sizing import (
    Confidence,
    SizingOptions,
    SizingStatus,
    size_server,
    size_servers,
)
from migrateiq.core.tco import compute_tco
from migrateiq.services.processing import result_document
from pricing_stub import StaticProvider
from test_sizing import server

SNAPSHOT = (
    Path(__file__).parents[1] / "src" / "migrateiq" / "core" / "price_snapshots" / "ap-south-1.json"
)
RAW: dict[str, Any] = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
HOURS = Decimal(730)
CENT = Decimal("0.01")

# What the rules say, written out independently of core/sizing.py.
PREVIOUS_GENERATION = {"c4", "m4", "r3", "r4", "t2", "x1", "x1e"}
# Older still: some Regions price them, and there they can be the cheapest of all.
RETIRED = {"t1", "m1", "m2", "m3", "c1", "c3", "u-9tb1", "u-12tb1", "u-18tb1", "u-24tb1"}
# AWS published baseline CPU per vCPU, percent, for the unlimited-mode burstable families.
BASELINE_PCT = {
    "nano": 5,
    "micro": 10,
    "small": 20,
    "medium": 20,
    "large": 30,
    "xlarge": 40,
    "2xlarge": 40,
}
BURSTABLE_FAMILIES = {"t3", "t3a", "t4g"}
# Owner decision 2026-12-21: flex types (not for sustained high CPU) only for dev and test.
NON_PRODUCTION = (Environment.DEVELOPMENT, Environment.TEST)
# Name tokens that say a commercial database runs on the VM (RVTools carries the engine only in
# free text such as the VM name, annotation or folder).
# A name token containing "sql" names SQL Server unless it is one of the free engines; a token
# starting "oracle" or "oradb" names Oracle Database unless it is the Oracle Linux OS.
FREE_SQL_ENGINES = ("sqlite", "mysql", "postgresql", "pgsql", "nosql")


def names_commercial_database(name: str, os_text: str) -> bool:
    tokens = [t for t in re.split(r"[^a-z0-9]+", name.casefold()) if t]
    for index, token in enumerate(tokens):
        if "sql" in token and not any(free in token for free in FREE_SQL_ENGINES):
            return True
        if token.startswith(("oracle", "oradb")):
            following = tokens[index + 1] if index + 1 < len(tokens) else ""
            oracle_linux = (
                "oracle linux" in os_text
                or token.startswith("oraclelinux")
                or following.startswith("linux")
            )
            rest = tokens[:index] + tokens[index + 1 :]
            marker = any(
                t in ("rac", "database")
                or (t.startswith("db") and (t[2:].isdigit() or t[2:] == ""))
                or t.startswith(("oradb", "dbs"))
                or (t.startswith("ora") and t[3:].isdigit() and t[3:] != "")
                for t in rest
            )
            if not oracle_linux or marker:
                return True
    return False


LICENCE_WORDS = ("red hat", "rhel", "suse", "sles")
FREE_LINUX = (
    "ubuntu",
    "debian",
    "centos",
    "rocky",
    "alma",
    "amazon linux",
    "oracle linux",
    "fedora",
    "linux",
)

WINDOWS = "Microsoft Windows Server 2019 (64-bit)"
WINDOWS_SQL = "Windows Server 2019 with SQL Server 2019 Enterprise"
UBUNTU = "Ubuntu Linux (64-bit)"
RHEL = "Red Hat Enterprise Linux 8 (64-bit)"
SUSE = "SUSE Linux Enterprise 15 (64-bit)"
UNKNOWN = ("Other (64-bit)", "", "FreeBSD 13 (64-bit)", "Oracle Solaris 11 (64-bit)")


@pytest.fixture(scope="module")
def snapshot() -> SnapshotPricingProvider:
    generated = RAW["generated_at"]
    moment = datetime.strptime(generated, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    return load_snapshot(SNAPSHOT, now=moment + timedelta(days=1))


def d(value: float | int) -> Decimal:
    return Decimal(str(value))


def oracle_required(allocated: Decimal, util: float | None) -> Decimal:
    if util is None:
        return allocated
    return min(allocated, allocated * max(d(util), Decimal(10)) / 100 * Decimal("1.25"))


@dataclass(frozen=True)
class Expected:
    name: str | None
    hourly: Decimal | None
    line: Decimal | None  # compute + storage, rounded to cents, as a report shows it
    low_confidence: bool


def oracle(s: Server, raw: dict[str, Any] = RAW) -> Expected:
    os_text = s.os.casefold()
    os_key = "windows" if "windows" in os_text else "linux"
    unpriced_licence = (
        ("sql" in os_text and os_key == "windows")
        or (os_key == "linux" and any(w in os_text for w in LICENCE_WORDS))
        or (os_key == "linux" and not any(w in os_text for w in FREE_LINUX + LICENCE_WORDS))
        or names_commercial_database(s.name, os_text)
    )
    need_v = oracle_required(Decimal(s.vcpu), s.cpu_utilisation_pct)
    need_m = oracle_required(d(s.memory_gb), s.memory_utilisation_pct)
    low = s.cpu_utilisation_pct is None or s.memory_utilisation_pct is None or unpriced_licence
    may_burst = (
        s.environment in NON_PRODUCTION
        and s.cpu_utilisation_pct is not None
        and s.cpu_utilisation_pct <= 20
    )
    best: tuple[Decimal, str] | None = None
    for entry in raw["instance_types"]:
        if entry["architecture"] != "x86_64" or entry["family"] in PREVIOUS_GENERATION:
            continue
        if entry["family"].endswith("-flex") and s.environment not in NON_PRODUCTION:
            continue
        if d(entry["vcpu"]) < need_v or d(entry["memory_gb"]) < need_m:
            continue
        if entry["category"] == "burstable":
            size = entry["name"].split(".", 1)[1]
            if not may_burst or entry["family"] not in BURSTABLE_FAMILIES:
                continue
            if size not in BASELINE_PCT or s.cpu_utilisation_pct is None:
                continue
            sustained = Decimal(s.vcpu) * max(d(s.cpu_utilisation_pct), Decimal(10)) / 100
            if sustained > Decimal(entry["vcpu"]) * BASELINE_PCT[size] / 100:
                continue
        price = entry["prices"].get(os_key)
        if price is None:
            continue
        candidate = (Decimal(price["on_demand_hourly"]), entry["name"])
        if best is None or candidate < best:
            best = candidate
    if best is None:
        return Expected(None, None, None, low)
    storage = Decimal(math.ceil(d(s.storage_gb))) * Decimal(raw["storage_gp3_gb_month"])
    line = (best[0] * HOURS + storage).quantize(CENT, rounding=ROUND_HALF_UP)
    return Expected(best[1], best[0], line, low)


def vm(
    vcpu: int,
    memory_gb: float,
    *,
    os: str = UBUNTU,
    cpu: float | None = None,
    memory: float | None = None,
    environment: Environment = Environment.PRODUCTION,
    storage_gb: float = 100,
    name: str = "vm",
) -> Server:
    return Server(name, os, vcpu, memory_gb, storage_gb, cpu, memory, environment)


# ---------------------------------------------------------------------------


class TestCheapestFitAcrossFamilies:
    """A fixed ratio-to-family table over-costs the commonest VMware shapes. AWS families are
    2, 4 and 8 GiB per vCPU, so a 4 vCPU / 12 GiB VM must not be put on an 8 vCPU compute type."""

    @pytest.mark.parametrize(
        ("vcpu", "memory_gb"),
        [(2, 6), (4, 12), (8, 24), (16, 40), (16, 48), (4, 20), (8, 40), (16, 96), (2, 64)],
    )
    @pytest.mark.parametrize("os", [UBUNTU, WINDOWS])
    def test_matches_the_independent_oracle(
        self, snapshot: SnapshotPricingProvider, vcpu: int, memory_gb: float, os: str
    ) -> None:
        result = size_server(vm(vcpu, memory_gb, os=os), snapshot)
        expected = oracle(vm(vcpu, memory_gb, os=os))
        assert (result.instance_type, result.on_demand_hourly) == (expected.name, expected.hourly)

    def test_hand_computed_stub_case(self) -> None:
        # Stub rates per vCPU-hour: compute 0.040, general 0.048, memory 0.063.
        # 4 vCPU / 12 GiB at 100%: c.2xlarge (8 vCPU) = 0.320, m.xlarge (4 / 16) = 0.192.
        result = size_server(server(4, 12, 100, 100), StaticProvider())
        assert result.instance_type == "m.xlarge"
        assert result.on_demand_hourly == Decimal("0.192")
        assert result.compute_on_demand_monthly == Decimal("140.160")

    def test_hand_computed_memory_case(self) -> None:
        # 4 vCPU / 24 GiB: m.2xlarge = 0.384, r.xlarge (4 / 32) = 0.252.
        result = size_server(server(4, 24, 100, 100), StaticProvider())
        assert result.instance_type == "r.xlarge"
        assert result.on_demand_hourly == Decimal("0.252")


class TestPreviousGenerationIsNeverRecommended:
    def test_on_a_grid_of_shapes(self, snapshot: SnapshotPricingProvider) -> None:
        for vcpu in (1, 2, 4, 8, 16, 32, 64, 128):
            for memory_gb in (0.5, 1, 4, 16, 64, 256, 976, 1952, 3904):
                for os in (UBUNTU, WINDOWS):
                    result = size_server(vm(vcpu, memory_gb, os=os), snapshot)
                    if result.instance_type is not None:
                        family = result.instance_type.split(".")[0]
                        assert family not in PREVIOUS_GENERATION, result.instance_type

    def test_a_cheaper_previous_generation_type_loses(self) -> None:
        provider = StaticProvider(
            extra=[
                ("m4.2xlarge", Category.GENERAL, Architecture.X86_64, 8, 32, Decimal("0.001")),
            ]
        )
        assert size_server(server(8, 32, 50, 50), provider).instance_type == "m.2xlarge"


class TestBurstableBaseline:
    """A burstable instance is only cheaper while the load stays under its baseline. Above it,
    unlimited mode bills surplus CPU credits that the On-Demand rate does not include."""

    def test_load_above_the_baseline_is_not_sized_as_burstable(
        self, snapshot: SnapshotPricingProvider
    ) -> None:
        # 8 vCPU at 20%: sustained 1.6 vCPU. Required 2 vCPU / 5 GiB. A 2 vCPU t3 offers at
        # most 0.6 vCPU of baseline (large, 30%), so it must not be chosen.
        dev = vm(8, 8, cpu=20, memory=50, environment=Environment.DEVELOPMENT)
        result = size_server(dev, snapshot)
        assert result.category is not None and result.category.value != "burstable"
        assert result.instance_type == oracle(dev).name

    def test_light_load_is_sized_as_burstable(self, snapshot: SnapshotPricingProvider) -> None:
        # 2 vCPU at 10%: sustained 0.2 vCPU; required 0.25 vCPU / 2.5 GiB -> a 4 GiB t3 type
        # (medium, 2 x 20% = 0.4 vCPU of baseline).
        dev = vm(2, 4, cpu=10, memory=50, environment=Environment.DEVELOPMENT)
        result = size_server(dev, snapshot)
        expected = oracle(dev)
        assert result.instance_type == expected.name
        assert expected.name is not None and expected.name.endswith(".medium")
        assert "burstable_for_light_non_production" in result.notes

    def test_stub_baseline_boundary(self) -> None:
        provider = StaticProvider()
        # 4 vCPU at 15%: sustained 0.6 vCPU = t3.large baseline (2 x 30%), so it is allowed.
        at = server(4, 16, 15, 25, environment=Environment.DEVELOPMENT)
        assert size_server(at, provider).instance_type == "t3.large"
        # 4 vCPU at 16%: sustained 0.64 vCPU > 0.6. Needs 0.8 vCPU / 5 GiB; t3.xlarge (4 x 40%)
        # covers it at 0.084 against m.large (2 / 8) at 0.096.
        over = server(4, 16, 16, 25, environment=Environment.DEVELOPMENT)
        assert size_server(over, provider).instance_type == "t3.xlarge"


class TestFlexOnlyForNonProduction:
    def test_flex_is_never_chosen_outside_dev_and_test(
        self, snapshot: SnapshotPricingProvider
    ) -> None:
        for environment in Environment:
            for vcpu, memory_gb in ((2, 8), (4, 16), (8, 32), (16, 64), (2, 4), (8, 64)):
                s = vm(vcpu, memory_gb, cpu=60, memory=60, environment=environment)
                result = size_server(s, snapshot)
                assert result.instance_type == oracle(s).name
                family = (result.instance_type or "").split(".")[0]
                if environment not in NON_PRODUCTION:
                    assert not family.endswith("-flex"), (environment, result.instance_type)

    def test_dev_may_use_flex_when_it_is_cheapest(self) -> None:
        provider = StaticProvider(
            extra=[
                ("m7i-flex.2xlarge", Category.GENERAL, Architecture.X86_64, 8, 32, Decimal("0.1"))
            ]
        )
        dev = server(8, 32, 50, 50, environment=Environment.DEVELOPMENT)
        prod = server(8, 32, 50, 50, environment=Environment.PRODUCTION)
        assert size_server(dev, provider).instance_type == "m7i-flex.2xlarge"
        assert size_server(prod, provider).instance_type == "m.2xlarge"


class TestLicencesAreNotSilentlyUnderCosted:
    @pytest.mark.parametrize("os", [RHEL, SUSE, WINDOWS_SQL, *UNKNOWN])
    def test_low_confidence_and_counted(self, snapshot: SnapshotPricingProvider, os: str) -> None:
        servers = [vm(4, 16, os=os, cpu=50, memory=50, name="licensed")]
        report = size_servers(servers, snapshot)
        assert report.results[0].status is SizingStatus.SIZED
        assert report.results[0].confidence is Confidence.LOW
        tco = compute_tco("1000", report)
        assert tco.low_confidence is True
        assert tco.servers_licence_not_priced + tco.servers_os_unrecognised == 1

    def test_an_unsized_licensed_server_does_not_make_the_total_low_confidence(
        self, snapshot: SnapshotPricingProvider
    ) -> None:
        servers = [
            vm(4, 16, os=UBUNTU, cpu=50, memory=50, name="a"),
            vm(4, 24576, os=RHEL, cpu=50, memory=100, name="too-big"),
        ]
        report = size_servers(servers, snapshot)
        assert report.results[1].status is SizingStatus.NO_FIT
        tco = compute_tco("1000", report)
        assert tco.low_confidence is False
        assert tco.servers_licence_not_priced == 0

    def test_plain_linux_and_windows_stay_normal(self, snapshot: SnapshotPricingProvider) -> None:
        servers = [
            vm(4, 16, os=UBUNTU, cpu=50, memory=50, name="a"),
            vm(4, 16, os=WINDOWS, cpu=50, memory=50, name="b"),
        ]
        report = size_servers(servers, snapshot)
        assert all(r.confidence is Confidence.NORMAL for r in report.results)
        tco = compute_tco("1000", report)
        assert tco.low_confidence is False
        assert (tco.servers_licence_not_priced, tco.servers_os_unrecognised) == (0, 0)

    def test_graviton_is_never_chosen_for_windows_or_unknown(self) -> None:
        options = SizingOptions(prefer_graviton=True)
        for os in (WINDOWS, WINDOWS_SQL, *UNKNOWN):
            result = size_server(server(8, 32, 100, 100, os=os), StaticProvider(), options)
            assert result.architecture is not None and result.architecture.value == "x86_64"


class TestDatabaseLicenceFromName:
    """The stress inventory's PROD-MSSQL-* VMs report only "Windows Server" as the OS."""

    @pytest.mark.parametrize(
        "name",
        [
            "PROD-MSSQL-STD-01",
            "prod-sql-02",
            "SQLSRV01",
            "db_sql_server_7",
            "PROD-ORACLE-RAC-01",
            "sqlprod01",
            "SQLDB01",
            "sqlclus01",
            "prodsql01",
            "websql",
            "dbsql01",
            "oradb-02",
            "oracle-linux-db-01",
        ],
    )
    def test_flagged(self, snapshot: SnapshotPricingProvider, name: str) -> None:
        result = size_server(vm(4, 32, os=WINDOWS, name=name), snapshot)
        assert "database_licence_not_priced" in result.notes
        assert result.confidence is Confidence.LOW
        tco = compute_tco("0", size_servers([vm(4, 32, os=WINDOWS, name=name)], snapshot))
        assert tco.servers_licence_not_priced == 1

    @pytest.mark.parametrize(
        "name",
        [
            "PROD-MYSQL-01",
            "mysqldb01",
            "prodmysql01",
            "pg-postgresql-02",
            "pgsql-01",
            "PROD-DB-01",
            "web-01",
            "sqlite-cache",
            "sqlite3-01",
            "nosql-cluster",
            "oraclelinux-web-01",
            "oracle-linux-app-02",
        ],
    )
    def test_not_flagged(self, snapshot: SnapshotPricingProvider, name: str) -> None:
        result = size_server(vm(4, 32, os=WINDOWS, name=name, cpu=50, memory=50), snapshot)
        assert "database_licence_not_priced" not in result.notes

    def test_oracle_in_the_name_of_an_oracle_linux_vm_is_the_os(
        self, snapshot: SnapshotPricingProvider
    ) -> None:
        linux = vm(
            4, 32, os="Oracle Linux 8 (64-bit)", name="PROD-ORACLE-APP-01", cpu=50, memory=50
        )
        assert "database_licence_not_priced" not in size_server(linux, snapshot).notes
        windows = vm(4, 32, os=WINDOWS, name="PROD-ORACLE-APP-01", cpu=50, memory=50)
        assert "database_licence_not_priced" in size_server(windows, snapshot).notes

    @pytest.mark.parametrize(
        ("name", "flagged"),
        [
            ("PROD-ORACLE-RAC-01", True),  # the stress file's Oracle RAC node
            ("oracle-db-01", True),
            ("oracle-db02", True),
            ("ORACLE-ORADB-PRIMARY", True),
            ("oracle-database-03", True),
            ("oracle-dbsrv-01", True),
            ("oracle-ora19-prod", True),
            ("oracle-linux-db-01", True),
            ("oraclelinux-web-01", False),
            ("oracle-linux-app-02", False),
            ("PROD-ORACLE-APP-01", False),
            ("oracle-dbx-01", False),
            ("oracle-orange-01", False),
        ],
    )
    def test_on_oracle_linux_a_database_marker_still_flags(
        self, snapshot: SnapshotPricingProvider, name: str, flagged: bool
    ) -> None:
        s = vm(4, 32, os="Oracle Linux 8 (64-bit)", name=name, cpu=50, memory=50)
        result = size_server(s, snapshot)
        assert ("database_licence_not_priced" in result.notes) is flagged
        assert (result.confidence is Confidence.LOW) is flagged
        assert oracle(s).low_confidence is flagged

    def test_one_vcpu_sixteen_gib_is_not_put_on_high_memory(
        self, snapshot: SnapshotPricingProvider
    ) -> None:
        # Stress file DEV-VM-0005: was x8i.large (high memory); r6a.large (2 / 16) covers it.
        for os in (UBUNTU, WINDOWS):
            result = size_server(vm(1, 16, os=os, name="DEV-VM-0005"), snapshot)
            assert result.instance_type == oracle(vm(1, 16, os=os)).name
            assert result.category is not None and result.category.value == "memory"


class TestStorage:
    def test_billed_in_whole_gib(self, snapshot: SnapshotPricingProvider) -> None:
        result = size_server(vm(2, 4, storage_gb=40.25), snapshot)
        assert result.storage_gb == Decimal(41)
        assert result.storage_monthly == Decimal(41) * Decimal(RAW["storage_gp3_gb_month"])

    def test_zero_disk_is_zero(self, snapshot: SnapshotPricingProvider) -> None:
        result = size_server(vm(2, 4, storage_gb=0), snapshot)
        assert result.storage_monthly == 0


class TestTotalsEqualTheLines:
    def test_half_cents_do_not_drift(self) -> None:
        # One server at 0.000013 per hour: 730 h = 0.00949 -> each line rounds to 0.01.
        provider = StaticProvider(
            catalogue=[],
            extra=[("m.tiny", Category.GENERAL, Architecture.X86_64, 2, 8, Decimal("0.000013"))],
        )
        servers = [server(2, 8, 50, 50, storage_gb=0, name=f"s{n}") for n in range(10)]
        tco = compute_tco("0", size_servers(servers, provider))
        assert tco.aws_on_demand_monthly == Decimal("0.10")  # 10 lines of 0.01, not 0.09


# ---------------------------------------------------------------------------
# Complex estate


def complex_estate(count: int = 200, seed: int = 20261221) -> list[Server]:
    rng = random.Random(seed)  # noqa: S311 - deterministic synthetic data, not security
    operating_systems = [UBUNTU, WINDOWS, WINDOWS_SQL, RHEL, SUSE, *UNKNOWN, "CentOS 7 (64-bit)"]
    vcpus = [1, 2, 4, 6, 8, 12, 16, 24, 32, 48, 64, 96, 128]
    memories = [
        0.5,
        1,
        2,
        3.5,
        4,
        6,
        8,
        12,
        16,
        24,
        32,
        48,
        64,
        96,
        128,
        256,
        512,
        1024,
        2048,
        4096,
    ]
    environments = list(Environment)
    estate: list[Server] = []
    for n in range(count):
        measured = rng.random() < 0.5
        kind = (
            "poweredoff"
            if n % 17 == 0
            else "tmpl"
            if n % 23 == 0
            else "PROD-MSSQL"
            if n % 29 == 0
            else "ora-oracle"
            if n % 31 == 0
            else "vm"
        )
        # Multi-disk VMs arrive as the sum of their disks, often not a whole GiB.
        disks = [rng.choice([0, 0.5, 16, 40.25, 60, 100, 250.75, 500, 2048]) for _ in range(3)]
        estate.append(
            Server(
                name=f"{kind}-{n:03d}",
                os=rng.choice(operating_systems),
                vcpu=rng.choice(vcpus),
                memory_gb=float(rng.choice(memories)),
                storage_gb=float(sum(disks[: 1 + n % 3])),
                cpu_utilisation_pct=float(rng.choice([1, 5, 10, 15, 20, 35, 60, 90, 100]))
                if measured
                else None,
                memory_utilisation_pct=float(rng.choice([5, 20, 45, 70, 100]))
                if measured
                else None,
                environment=rng.choice(environments),
            )
        )
    # Edges: beyond the largest instance, and the smallest VM the parser accepts.
    estate.append(vm(1024, 64, name="huge-cpu"))
    estate.append(vm(64, 24576, name="huge-memory"))
    estate.append(vm(1, 0.25, storage_gb=0, name="tiny"))
    return estate


@pytest.fixture(scope="module")
def estate() -> list[Server]:
    return complex_estate()


class TestComplexEstate:
    def test_every_server_matches_the_oracle(
        self, snapshot: SnapshotPricingProvider, estate: list[Server]
    ) -> None:
        report = size_servers(estate, snapshot)
        assert len(report.results) == len(estate)
        for s, result in zip(estate, report.results, strict=True):
            expected = oracle(s)
            assert result.instance_type == expected.name, s
            assert result.on_demand_hourly == expected.hourly, s
            assert (result.confidence is Confidence.LOW) is expected.low_confidence, s

    def test_invariants(self, snapshot: SnapshotPricingProvider, estate: list[Server]) -> None:
        report = size_servers(estate, snapshot)
        types = {t.name: t for t in snapshot.instance_types()}
        statuses = set()
        for s, result in zip(estate, report.results, strict=True):
            statuses.add(result.status)
            # Every server has a status, and a non-sized one says why.
            assert result.status in set(SizingStatus)
            if result.status is not SizingStatus.SIZED:
                assert result.instance_type is None and result.compute_on_demand_monthly is None
                assert {"exceeds_largest_instance", "no_price_for_os"} & set(result.notes)
                continue
            chosen = types[result.instance_type or ""]
            assert chosen.family not in PREVIOUS_GENERATION
            if "windows" in s.os.casefold() or result.os_family.value == "windows":
                assert chosen.architecture.value == "x86_64"
            assert result.architecture is not None and result.architecture.value == "x86_64"
            assert chosen.vcpu >= result.required_vcpu
            assert Decimal(str(chosen.memory_gb)) >= result.required_memory_gb
        assert SizingStatus.SIZED in statuses and SizingStatus.NO_FIT in statuses

    def test_totals_are_the_sum_of_the_lines_to_the_cent(
        self, snapshot: SnapshotPricingProvider, estate: list[Server]
    ) -> None:
        report = size_servers(estate, snapshot)
        tco = compute_tco("250000", report)
        document = result_document("00000000-0000-4000-8000-000000000000", estate, report, tco)
        lines = [
            Decimal(row["on_demand_monthly"])
            for row in document["servers"]
            if row["on_demand_monthly"]
        ]
        assert sum(lines, Decimal(0)) == tco.aws_on_demand_monthly
        # And both equal the independent oracle's lines.
        expected = [e.line for e in map(oracle, estate) if e.line is not None]
        assert sum(expected, Decimal(0)) == tco.aws_on_demand_monthly
        # No unpriced server is silently counted.
        unsized = sum(1 for r in report.results if r.status is not SizingStatus.SIZED)
        assert tco.servers_priced == len(lines) == len(expected)
        assert tco.servers_unsized == unsized > 0
        assert tco.servers_priced + tco.servers_unsized == tco.servers_total == len(estate)
        assert tco.is_complete is False
        # The snapshot has no Savings Plan rates, so the figure is withheld, never guessed.
        assert tco.savings_plan_available is False and tco.aws_one_year_sp_monthly is None
        assert tco.low_confidence is True
        flagged = sum(1 for r in report.results if r.confidence is Confidence.LOW)
        assert flagged > 0


# ---------------------------------------------------------------------------
# Other Regions

SNAPSHOTS = SNAPSHOT.parent
ALL_REGIONS = sorted(path.stem for path in SNAPSHOTS.glob("*.json"))


def regional(region: str) -> tuple[dict[str, Any], SnapshotPricingProvider]:
    path = SNAPSHOTS / f"{region}.json"
    raw: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    moment = datetime.fromisoformat(raw["generated_at"])
    return raw, load_snapshot(path, now=moment + timedelta(days=1))


class TestOtherRegions:
    # The largest catalogue, two with old types, and two small ones without many families.
    @pytest.mark.parametrize(
        "region", ["us-east-1", "eu-central-1", "sa-east-1", "ap-southeast-6", "me-south-1"]
    )
    def test_the_complex_estate_matches_the_oracle_on_that_regions_prices(
        self, region: str, estate: list[Server]
    ) -> None:
        raw, provider = regional(region)
        assert raw["region"] == provider.region == region
        report = size_servers(estate, provider)
        for s, result in zip(estate, report.results, strict=True):
            expected = oracle(s, raw)
            assert result.instance_type == expected.name, s
            assert result.on_demand_hourly == expected.hourly, s
        lines = [e.line for e in (oracle(s, raw) for s in estate) if e.line is not None]
        tco = compute_tco("250000", report)
        assert tco.aws_on_demand_monthly == sum(lines, Decimal(0))
        assert tco.aws_on_demand_monthly != compute_tco(
            "250000", size_servers(estate, regional("ap-south-1")[1])
        ).aws_on_demand_monthly  # fmt: skip

    def test_a_region_without_the_family_gets_its_own_cheapest_type(self) -> None:
        """Mumbai's answer must not leak into a Region that does not sell that type."""
        mumbai = regional("ap-south-1")[1]
        moved = 0
        for region in ("ap-southeast-6", "me-south-1", "sa-west-1"):
            raw, provider = regional(region)
            sold = {entry["name"] for entry in raw["instance_types"]}
            families = {entry["family"] for entry in raw["instance_types"]}
            for vcpu, memory_gb in ((2, 4), (2, 8), (4, 16), (4, 32), (8, 16), (16, 64), (32, 256)):
                s = vm(vcpu, memory_gb)
                here = size_server(s, provider)
                assert here.instance_type == oracle(s, raw).name
                assert here.instance_type in sold
                there = size_server(s, mumbai).instance_type or ""
                moved += there.split(".")[0] not in families
        assert moved > 0  # the case this test is about really occurs

    def test_a_server_too_large_for_a_region_is_no_fit_there(self) -> None:
        s = vm(200, 4096)
        assert size_server(s, regional("ap-south-1")[1]).status is SizingStatus.SIZED
        small = size_server(s, regional("me-south-1")[1])
        assert small.status is SizingStatus.NO_FIT
        assert "exceeds_largest_instance" in small.notes

    @pytest.mark.parametrize("region", ALL_REGIONS)
    def test_no_region_recommends_a_previous_generation(self, region: str) -> None:
        raw, provider = regional(region)
        assert not RETIRED & {entry["family"] for entry in raw["instance_types"]}
        for vcpu, memory_gb in (
            (1, 0.5),
            (1, 1.7),
            (1, 3.75),
            (2, 7.5),
            (8, 7),
            (4, 30.5),
            (64, 9000),
        ):
            for os in (UBUNTU, WINDOWS):
                s = vm(vcpu, memory_gb, os=os)
                result = size_server(s, provider)
                assert result.instance_type == oracle(s, raw).name
                family = (result.instance_type or "").split(".")[0]
                assert family not in PREVIOUS_GENERATION | RETIRED


class TestHighMemoryNames:
    """`u-6tb1.56xlarge`: the names with a hyphen before the digits (backlog T5-11)."""

    def test_the_type_is_read_and_chosen_only_for_very_large_servers(
        self, snapshot: SnapshotPricingProvider
    ) -> None:
        (entry,) = [t for t in RAW["instance_types"] if t["name"] == "u-6tb1.56xlarge"]
        assert (entry["family"], entry["category"]) == ("u-6tb1", "high_memory")
        assert (entry["vcpu"], entry["memory_gb"], entry["architecture"]) == (224, 6144, "x86_64")
        s = vm(224, 6144)
        assert size_server(s, snapshot).instance_type == oracle(s).name == "u-6tb1.56xlarge"
        for vcpu, memory_gb in ((2, 8), (16, 128), (128, 1024), (128, 2048)):
            chosen = size_server(vm(vcpu, memory_gb), snapshot).instance_type or ""
            assert not chosen.startswith("u-")
