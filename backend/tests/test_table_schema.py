"""The key attribute names are an interface to the deployed DynamoDB table.

The repository and the Terraform table definition must agree on them. Changing a name without
changing the table (or the other way round) breaks every read and write, or worse, silently
writes under different keys. These tests make such a change impossible to miss.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from migrateiq.common.auth import TenantContext
from migrateiq.common.tenancy import PK_ATTRIBUTE, SK_ATTRIBUTE, TTL_ATTRIBUTE, TenantRepository

DATA_MODULE = Path(__file__).resolve().parents[2] / "infra" / "modules" / "data" / "main.tf"


def test_key_attribute_names_are_pinned() -> None:
    """Fails if the constants change. Update the Terraform table and every stored item first."""
    assert (PK_ATTRIBUTE, SK_ATTRIBUTE) == ("pk", "sk"), (
        "The DynamoDB key attribute names changed. The deployed table's key schema cannot be "
        "altered in place: this needs a new table and a data migration, and the Terraform "
        "table definition and CLAUDE.md rule 2 must be updated together with this test."
    )


def test_fixture_table_has_exactly_the_key_schema_the_repository_uses(table: Any) -> None:
    description = table.meta.client.describe_table(TableName=table.name)["Table"]

    assert description["KeySchema"] == [
        {"AttributeName": PK_ATTRIBUTE, "KeyType": "HASH"},
        {"AttributeName": SK_ATTRIBUTE, "KeyType": "RANGE"},
    ]
    assert sorted(description["AttributeDefinitions"], key=lambda d: d["AttributeName"]) == sorted(
        [
            {"AttributeName": PK_ATTRIBUTE, "AttributeType": "S"},
            {"AttributeName": SK_ATTRIBUTE, "AttributeType": "S"},
        ],
        key=lambda d: d["AttributeName"],
    )
    # Single table with a plain composite key: no secondary indexes the repository ignores.
    assert not description.get("GlobalSecondaryIndexes")
    assert not description.get("LocalSecondaryIndexes")


def test_repository_writes_under_exactly_those_key_attributes(table: Any) -> None:
    repo = TenantRepository(table, TenantContext("tenant-a"))
    repo.put_item("ASSESSMENT#1", {"name": "first"})

    stored = table.get_item(
        Key={PK_ATTRIBUTE: "TENANT#tenant-a", SK_ATTRIBUTE: "ASSESSMENT#1"}
    ).get("Item")
    assert stored is not None
    assert set(stored) == {PK_ATTRIBUTE, SK_ATTRIBUTE, "name"}
    assert stored[PK_ATTRIBUTE] == "TENANT#tenant-a"
    assert stored[SK_ATTRIBUTE] == "ASSESSMENT#1"


def _terraform_ttl_attributes() -> list[tuple[str, str]]:
    """(attribute_name, enabled) of every ttl block in the data module, comments ignored."""
    lines = DATA_MODULE.read_text(encoding="utf-8").splitlines()
    code = "\n".join(line for line in lines if not line.lstrip().startswith(("#", "//")))
    blocks = re.findall(r"^\s*ttl\s*\{([^{}]*)\}", code, re.MULTILINE)
    found = []
    for body in blocks:
        name = re.search(r'^\s*attribute_name\s*=\s*"([^"]*)"', body, re.MULTILINE)
        enabled = re.search(r"^\s*enabled\s*=\s*(\w+)", body, re.MULTILINE)
        found.append((name.group(1) if name else "", enabled.group(1) if enabled else ""))
    return found


def test_ttl_attribute_is_pinned() -> None:
    """Fails if the constant changes. Changing TTL on a live table means disabling it, waiting
    about an hour and enabling it on the new name, and every stored item keeps the old one."""
    assert TTL_ATTRIBUTE == "expires_at"


def test_terraform_table_ttl_uses_the_repository_ttl_attribute() -> None:
    """The backend writes TTL_ATTRIBUTE; DynamoDB deletes only on the table's TTL attribute. A
    mismatch raises no error anywhere: items are simply never deleted."""
    assert _terraform_ttl_attributes() == [(TTL_ATTRIBUTE, "true")]
