"""RVTools utilisation is one point-in-time sample. Until sizing weighs it explicitly it must not
drive right-sizing: such a server is sized exactly as if it had no utilisation."""

from __future__ import annotations

from dataclasses import replace

import pytest

from migrateiq.core.inventory import Environment, Server, UtilisationSource
from migrateiq.core.report import NOTE_TEXT
from migrateiq.core.sizing import Confidence, size_server
from pricing_stub import StaticProvider


def _server(**kwargs: object) -> Server:
    base = Server(
        name="srv",
        os="Ubuntu Linux (64-bit)",
        vcpu=16,
        memory_gb=64,
        storage_gb=100,
        cpu_utilisation_pct=None,
        memory_utilisation_pct=None,
        environment=Environment.DEVELOPMENT,
    )
    return replace(base, **kwargs)


@pytest.mark.parametrize(("cpu", "memory"), [(5.0, 10.0), (90.0, None), (None, 3.0)])
def test_snapshot_utilisation_does_not_change_the_sizing(
    cpu: float | None, memory: float | None
) -> None:
    provider = StaticProvider()
    unmeasured = size_server(_server(), provider)
    snapshot = size_server(
        _server(
            cpu_utilisation_pct=cpu,
            memory_utilisation_pct=memory,
            utilisation_source=UtilisationSource.RVTOOLS_SNAPSHOT,
        ),
        provider,
    )
    assert replace(snapshot, notes=()) == replace(unmeasured, notes=())
    assert snapshot.sized_on_allocated_capacity
    assert snapshot.confidence is Confidence.LOW
    assert "utilisation_snapshot_not_used" in snapshot.notes
    assert "cpu_utilisation_missing" not in snapshot.notes
    assert "memory_utilisation_missing" not in snapshot.notes
    assert [n for n in snapshot.notes if n != "utilisation_snapshot_not_used"] == [
        n for n in unmeasured.notes if not n.endswith("_utilisation_missing")
    ]


def test_the_snapshot_note_has_customer_text() -> None:
    assert "utilisation_snapshot_not_used" in NOTE_TEXT
    assert "sample" in NOTE_TEXT["utilisation_snapshot_not_used"]


def test_declared_utilisation_still_right_sizes() -> None:
    provider = StaticProvider()
    unmeasured = size_server(_server(), provider)
    declared = size_server(
        _server(
            cpu_utilisation_pct=5.0,
            memory_utilisation_pct=10.0,
            utilisation_source=UtilisationSource.DECLARED,
        ),
        provider,
    )
    assert declared != unmeasured


def test_the_figures_stay_on_the_server_for_display() -> None:
    server = _server(cpu_utilisation_pct=5.0, utilisation_source=UtilisationSource.RVTOOLS_SNAPSHOT)
    size_server(server, StaticProvider())
    assert server.cpu_utilisation_pct == 5.0
