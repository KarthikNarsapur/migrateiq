"""The key attribute names are an interface to the deployed DynamoDB table.

The repository and the Terraform table definition must agree on them. Changing a name without
changing the table (or the other way round) breaks every read and write, or worse, silently
writes under different keys. These tests make such a change impossible to miss.
"""

from __future__ import annotations

from typing import Any

from migrateiq.common.auth import TenantContext
from migrateiq.common.tenancy import PK_ATTRIBUTE, SK_ATTRIBUTE, TenantRepository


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
