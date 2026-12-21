"""Cross-tenant isolation checks, shared by the real tests and the guard-removal tests.

`assert_tenant_isolation` is run against the real repository and must pass. It is also run
against deliberately weakened repositories in test_tenancy_cross_tenant.py, where it must
fail. That is what proves the suite catches a removed guard.
"""

from __future__ import annotations

from typing import Any

import pytest
from botocore.exceptions import ClientError

from migrateiq.common.errors import AppError, ValidationError
from migrateiq.common.tenancy import PK_ATTRIBUTE, SK_ATTRIBUTE

PK_B = "TENANT#tenant-b"

# What a failed isolation check looks like: a failed assertion, a failed pytest.raises, or
# an application error raised because the weakened repository broke an invariant.
GUARD_FAILURES = (AssertionError, AppError, ClientError, pytest.fail.Exception)


def raw_items(table: Any) -> list[dict[str, Any]]:
    return table.scan()["Items"]


def assert_tenant_isolation(repo_a: Any, repo_b: Any, table: Any) -> None:
    """Tenant A must never read, change or delete anything that belongs to tenant B."""
    # Tenant B owns data that tenant A also uses as sort keys.
    repo_b.put_item("ITEM#shared", {"owner": "b", "note": "b-shared"})
    repo_b.put_item("ITEM#only-b", {"owner": "b", "note": "b-only"})
    repo_a.put_item("ITEM#shared", {"owner": "a", "note": "a-shared"})

    # Reads: A sees its own data, and never B's.
    own = repo_a.get_item("ITEM#shared")
    assert own is not None
    assert own["owner"] == "a"
    assert repo_a.get_item("ITEM#only-b") is None

    page = repo_a.query("ITEM#")
    assert {item["owner"] for item in page.items} == {"a"}
    assert [item[SK_ATTRIBUTE] for item in page.items] == ["ITEM#shared"]

    # Pagination cannot be used to step into B's partition.
    tail = repo_a.query("ITEM#", start_after_sk="ITEM#only-b")
    assert {item["owner"] for item in tail.items} <= {"a"}

    # Writes: A cannot overwrite or delete B's item through shared sort keys.
    repo_a.put_item("ITEM#shared", {"owner": "a", "note": "a-changed"}, overwrite=True)
    repo_a.delete_item("ITEM#only-b")
    b_shared = repo_b.get_item("ITEM#shared")
    assert b_shared is not None
    assert b_shared["note"] == "b-shared"
    assert repo_b.get_item("ITEM#only-b") is not None

    # A caller-supplied partition key is rejected, and B's data is untouched.
    for attacker_item in (
        {PK_ATTRIBUTE: PK_B},
        {PK_ATTRIBUTE.upper(): PK_B},
        {SK_ATTRIBUTE: "ITEM#shared"},
    ):
        with pytest.raises(ValidationError):
            repo_a.put_item("ITEM#injected", attacker_item, overwrite=True)
    assert repo_a.get_item("ITEM#injected") is None

    # A sort key that looks like another tenant's key still lands in A's partition.
    repo_a.put_item("TENANT#tenant-b#ITEM#shared", {"owner": "a", "note": "a-lookalike"})
    stored = [i for i in raw_items(table) if i[SK_ATTRIBUTE] == "TENANT#tenant-b#ITEM#shared"]
    assert [i[PK_ATTRIBUTE] for i in stored] == ["TENANT#tenant-a"]

    # Everything in the table is namespaced.
    assert all(i[PK_ATTRIBUTE].startswith("TENANT#") for i in raw_items(table))


def assert_foreign_items_rejected(repo: Any) -> None:
    """A repository wired to a table that returns another tenant's item must refuse it."""
    with pytest.raises(AppError):
        repo.get_item("ITEM#x")
    with pytest.raises(AppError):
        repo.query("ITEM#")


def assert_transition_isolation(repo_a: Any, repo_b: Any, table: Any) -> None:
    """A conditional status transition by tenant A must never touch tenant B's items."""
    repo_b.put_item("JOB#1", {"status": "PENDING", "owner": "b"})

    # A has no item at that sort key. The transition fails and creates nothing.
    assert (
        repo_a.transition_status("JOB#1", expected="PENDING", new="DONE", attributes={"owner": "a"})
        is False
    )
    untouched = repo_b.get_item("JOB#1")
    assert untouched is not None
    assert (untouched["status"], untouched["owner"]) == ("PENDING", "b")
    assert [i for i in raw_items(table) if i[PK_ATTRIBUTE] == "TENANT#tenant-a"] == []

    # Both tenants own an item at the same sort key. A's transition only moves A's.
    repo_a.put_item("JOB#1", {"status": "PENDING", "owner": "a"})
    assert repo_a.transition_status("JOB#1", expected="PENDING", new="DONE") is True
    own = repo_a.get_item("JOB#1")
    assert own is not None
    assert own["status"] == "DONE"
    other = repo_b.get_item("JOB#1")
    assert other is not None
    assert (other["status"], other["owner"]) == ("PENDING", "b")

    # Attributes that name a key or the status are refused, and nothing changes.
    for attacker in (
        {PK_ATTRIBUTE: PK_B},
        {SK_ATTRIBUTE: "JOB#2"},
        {"status": "HIJACKED"},
        {PK_ATTRIBUTE.upper(): PK_B},
    ):
        with pytest.raises(ValidationError):
            repo_a.transition_status("JOB#1", expected="DONE", new="OTHER", attributes=attacker)
    assert repo_a.get_item("JOB#1")["status"] == "DONE"
    assert repo_b.get_item("JOB#1")["status"] == "PENDING"
    assert all(i[PK_ATTRIBUTE].startswith("TENANT#") for i in raw_items(table))


def assert_delete_isolation(repo_a: Any, repo_b: Any, table: Any) -> None:
    """A conditional delete by tenant A must never remove tenant B's item."""
    repo_b.put_item("JOB#1", {"status": "DONE", "owner": "b"})

    # A has no item at that sort key: nothing is deleted, and B's item stays.
    assert repo_a.delete_if_status("JOB#1", status="DONE") is False
    assert repo_b.get_item("JOB#1") is not None

    # Both own an item at the same sort key: A's delete removes only A's.
    repo_a.put_item("JOB#1", {"status": "DONE", "owner": "a"})
    assert repo_a.delete_if_status("JOB#1", status="DONE") is True
    assert repo_a.get_item("JOB#1") is None
    other = repo_b.get_item("JOB#1")
    assert other is not None
    assert other["owner"] == "b"

    # A sort key that looks like B's key is still looked up in A's partition.
    assert repo_a.delete_if_status("TENANT#tenant-b#JOB#1", status="DONE") is False
    assert [i[PK_ATTRIBUTE] for i in raw_items(table)] == [PK_B]
