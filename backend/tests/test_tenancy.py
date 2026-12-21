from __future__ import annotations

import inspect
from typing import Any

import pytest

from migrateiq.common.auth import TenantContext
from migrateiq.common.errors import ItemExistsError, ValidationError
from migrateiq.common.tenancy import (
    MAX_ITEM_ATTRIBUTES,
    MAX_SK_LENGTH,
    PK_ATTRIBUTE,
    SK_ATTRIBUTE,
    TenantRepository,
)


@pytest.fixture
def repo(table: Any, tenant_a: TenantContext) -> TenantRepository:
    return TenantRepository(table, tenant_a)


class TestRoundTrip:
    def test_put_and_get_store_the_tenant_prefixed_partition_key(
        self, repo: TenantRepository, table: Any
    ) -> None:
        repo.put_item("ASSESSMENT#1", {"name": "first", "servers": 12})
        item = repo.get_item("ASSESSMENT#1")
        assert item is not None
        assert item["name"] == "first"
        assert item["servers"] == 12
        assert item[SK_ATTRIBUTE] == "ASSESSMENT#1"
        assert PK_ATTRIBUTE not in item  # the internal partition key is not handed to callers
        stored = table.scan()["Items"]
        assert [i[PK_ATTRIBUTE] for i in stored] == ["TENANT#tenant-a"]

    def test_missing_item_is_none(self, repo: TenantRepository) -> None:
        assert repo.get_item("ASSESSMENT#nope") is None

    def test_put_refuses_to_overwrite_by_default(self, repo: TenantRepository) -> None:
        repo.put_item("ASSESSMENT#1", {"v": 1})
        with pytest.raises(ItemExistsError):
            repo.put_item("ASSESSMENT#1", {"v": 2})
        item = repo.get_item("ASSESSMENT#1")
        assert item is not None
        assert item["v"] == 1

    def test_put_can_overwrite_when_asked(self, repo: TenantRepository) -> None:
        repo.put_item("ASSESSMENT#1", {"v": 1})
        repo.put_item("ASSESSMENT#1", {"v": 2}, overwrite=True)
        item = repo.get_item("ASSESSMENT#1")
        assert item is not None
        assert item["v"] == 2

    def test_delete(self, repo: TenantRepository) -> None:
        repo.put_item("ASSESSMENT#1", {"v": 1})
        repo.delete_item("ASSESSMENT#1")
        assert repo.get_item("ASSESSMENT#1") is None
        repo.delete_item("ASSESSMENT#never-existed")  # deleting nothing is not an error

    def test_every_stored_key_is_namespaced(self, repo: TenantRepository, table: Any) -> None:
        for n in range(5):
            repo.put_item(f"ITEM#{n}", {"n": n})
        assert all(i[PK_ATTRIBUTE].startswith("TENANT#") for i in table.scan()["Items"])


class TestQuery:
    @pytest.fixture(autouse=True)
    def _seed(self, repo: TenantRepository) -> None:
        for n in range(5):
            repo.put_item(f"ITEM#{n}", {"n": n})
        repo.put_item("OTHER#1", {"n": 99})

    def test_prefix_filters_and_orders_by_sort_key(self, repo: TenantRepository) -> None:
        page = repo.query("ITEM#")
        assert [i[SK_ATTRIBUTE] for i in page.items] == [f"ITEM#{n}" for n in range(5)]
        assert page.next_start_after_sk is None

    def test_empty_prefix_returns_everything_for_this_tenant(self, repo: TenantRepository) -> None:
        assert len(repo.query().items) == 6

    def test_limit_and_pagination_with_sort_key_token(self, repo: TenantRepository) -> None:
        first = repo.query("ITEM#", limit=2)
        assert [i[SK_ATTRIBUTE] for i in first.items] == ["ITEM#0", "ITEM#1"]
        assert first.next_start_after_sk == "ITEM#1"
        second = repo.query("ITEM#", limit=2, start_after_sk=first.next_start_after_sk)
        assert [i[SK_ATTRIBUTE] for i in second.items] == ["ITEM#2", "ITEM#3"]
        third = repo.query("ITEM#", limit=2, start_after_sk=second.next_start_after_sk)
        assert [i[SK_ATTRIBUTE] for i in third.items] == ["ITEM#4"]
        assert third.next_start_after_sk is None

    def test_token_is_only_a_sort_key(self, repo: TenantRepository) -> None:
        token = repo.query("ITEM#", limit=1).next_start_after_sk
        assert token is not None
        assert "TENANT#" not in token

    @pytest.mark.parametrize("start_after", ["OTHER#1", "ITE", "item#1", "TENANT#tenant-b#ITEM#1"])
    def test_start_after_sk_must_start_with_the_queried_prefix(
        self, repo: TenantRepository, start_after: str
    ) -> None:
        with pytest.raises(ValidationError) as excinfo:
            repo.query("ITEM#", start_after_sk=start_after)
        assert excinfo.value.reason == "start_after_sk_outside_prefix"

    def test_start_after_sk_inside_the_prefix_is_accepted(self, repo: TenantRepository) -> None:
        assert [i[SK_ATTRIBUTE] for i in repo.query("ITEM#", start_after_sk="ITEM#3").items] == [
            "ITEM#4"
        ]

    def test_start_after_sk_with_an_empty_prefix_is_accepted(self, repo: TenantRepository) -> None:
        assert repo.query("", start_after_sk="ITEM#4").items[0][SK_ATTRIBUTE] == "OTHER#1"

    @pytest.mark.parametrize("limit", [0, -1, 101, 1.5, "10", None, True])
    def test_bad_limits(self, repo: TenantRepository, limit: Any) -> None:
        with pytest.raises(ValidationError):
            repo.query("ITEM#", limit=limit)


class TestInputValidation:
    @pytest.mark.parametrize(
        "sk",
        [
            "",
            "x" * (MAX_SK_LENGTH + 1),
            "with space",
            "tab\there",
            "new\nline",
            "nul\x00",
            "é",
            7,
            None,
        ],
    )
    def test_bad_sort_keys(self, repo: TenantRepository, sk: Any) -> None:
        with pytest.raises(ValidationError):
            repo.put_item(sk, {"v": 1})
        with pytest.raises(ValidationError):
            repo.get_item(sk)
        with pytest.raises(ValidationError):
            repo.delete_item(sk)

    def test_longest_valid_sort_key(self, repo: TenantRepository) -> None:
        sk = "k" * MAX_SK_LENGTH
        repo.put_item(sk, {"v": 1})
        assert repo.get_item(sk) is not None

    @pytest.mark.parametrize(
        "name", [PK_ATTRIBUTE, SK_ATTRIBUTE, PK_ATTRIBUTE.upper(), SK_ATTRIBUTE.capitalize()]
    )
    def test_reserved_attribute_names(self, repo: TenantRepository, name: str) -> None:
        with pytest.raises(ValidationError):
            repo.put_item("ITEM#1", {name: "x"})

    def test_item_must_be_a_mapping_with_string_keys(self, repo: TenantRepository) -> None:
        with pytest.raises(ValidationError):
            repo.put_item("ITEM#1", ["not", "a", "dict"])  # type: ignore[arg-type]
        with pytest.raises(ValidationError):
            repo.put_item("ITEM#1", {1: "x"})  # type: ignore[dict-item]
        with pytest.raises(ValidationError):
            repo.put_item("ITEM#1", {"": "x"})

    def test_attribute_count_is_capped(self, repo: TenantRepository) -> None:
        repo.put_item("ITEM#ok", {f"a{n}": n for n in range(MAX_ITEM_ATTRIBUTES)})
        with pytest.raises(ValidationError):
            repo.put_item("ITEM#too-many", {f"a{n}": n for n in range(MAX_ITEM_ATTRIBUTES + 1)})

    def test_failed_validation_writes_nothing(self, repo: TenantRepository, table: Any) -> None:
        with pytest.raises(ValidationError):
            repo.put_item("ITEM#1", {PK_ATTRIBUTE: "x"})
        assert table.scan()["Items"] == []


class TestTheTenantMustBeATenantContext:
    @pytest.mark.parametrize(
        "bad",
        ["tenant-a", {"tenant_id": "tenant-a"}, None, 7, ("tenant-a",)],
    )
    def test_plain_values_are_rejected(self, table: Any, bad: Any) -> None:
        with pytest.raises(TypeError):
            TenantRepository(table, bad)

    def test_duck_typed_objects_are_rejected(self, table: Any) -> None:
        class Impostor:
            tenant_id = "tenant-a"

        with pytest.raises(TypeError):
            TenantRepository(table, Impostor())

    def test_a_context_with_a_bad_id_cannot_be_built(self) -> None:
        with pytest.raises(Exception):  # noqa: B017 - any AppError is acceptable here
            TenantContext("a#b")


class TestSurfaceIsNarrow:
    def test_no_method_takes_a_tenant_or_partition_key(self) -> None:
        forbidden = {"tenant", "tenant_id", "tenant_pk", "pk", "partition_key", "key", "keys"}
        for name, member in inspect.getmembers(TenantRepository, inspect.isfunction):
            if name.startswith("_") and name != "__init__":
                continue
            params = set(inspect.signature(member).parameters) - {"self"}
            if name == "__init__":
                assert "tenant" in params  # the context object, validated as TenantContext
                params -= {"tenant"}
            assert not params & forbidden, f"{name} accepts {params & forbidden}"

    def test_no_scan_and_no_public_table_access(self, repo: TenantRepository) -> None:
        public = {n for n in dir(repo) if not n.startswith("_")}
        assert "scan" not in public
        assert "table" not in public
        assert public == {
            "put_item",
            "get_item",
            "query",
            "delete_item",
            "transition_status",
            "replace_attribute_if",
            "delete_if_status",
        }
