"""SYNTHETIC test snapshot. Invented numbers, built in memory, never written under src/.

It carries the real source string because the loader requires it, so it is sealed with the
production `seal` only inside tests. A test checks that no such document is committed anywhere.
"""

from __future__ import annotations

import copy
from datetime import UTC, datetime, timedelta
from typing import Any

from migrateiq.core.price_snapshot import SCHEMA_VERSION, seal

NOW = datetime(2026, 12, 17, 12, 0, 0, tzinfo=UTC)


def stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def unsealed(generated_at: datetime = NOW - timedelta(days=1)) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "source": "aws-price-list",
        "region": "ap-south-1",
        "currency": "USD",
        "generated_at": stamp(generated_at),
        "price_list_version": "TEST-SYNTHETIC-1",
        "storage_gp3_gb_month": "0.5",
        "coverage_gaps": [{"item": "x.test", "reason": "SYNTHETIC TEST GAP"}],
        "instance_types": [
            {
                "name": "m.large",
                "family": "m",
                "category": "general",
                "architecture": "x86_64",
                "vcpu": 2,
                "memory_gb": 8,
                "prices": {
                    "linux": {"on_demand_hourly": "0.11"},
                    "windows": {"on_demand_hourly": "0.2"},
                },
            },
            {
                "name": "c.large",
                "family": "c",
                "category": "compute",
                "architecture": "arm64",
                "vcpu": 2,
                "memory_gb": 4,
                "prices": {"linux": {"on_demand_hourly": "0.07"}},
            },
        ],
    }


def sealed(**overrides: Any) -> dict[str, Any]:
    document = copy.deepcopy(unsealed())
    document.update(overrides)
    return seal(document)
