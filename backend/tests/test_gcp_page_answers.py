"""Real answers of the API for the tests of the Google Cloud page (frontend/tests/gcp.test.tsx).

`frontend/tests/gcpAnswers.json` is what the handlers answer for the files below. After a change of
the answer, write it again: `WRITE_GCP_ANSWERS=1 pytest tests/test_gcp_page_answers.py`.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from api_helpers import response_body
from migrateiq.common.errors import ServiceUnavailableError
from migrateiq.handlers import assessment_worker
from migrateiq.services import processing
from test_aws_account_assessment import get
from test_azure_move import SIZES
from test_gcp_estate_assessment import bill, completed, estate, fresh
from test_gcp_inventory import encode, valid, without_cost
from test_gcp_move import (
    CORE,
    IDLE,
    PRICES,
    account,
    fee,
    ident,
    paid,
    sql,
    store,
    stored,
    vm,
    volume,
)

ANSWERS = Path(__file__).parents[2] / "frontend" / "tests" / "gcpAnswers.json"
ID = "3f0c1f5e-6f0e-4a53-9f0f-2f6f4c1f7a10"
NOTHING: dict[str, Any] = {"servers": [], "disks": [], "buckets": [], "commitments": []}


def files() -> dict[str, dict[str, Any]]:
    project = {"key": "p1", "name": "Main", "billing_account": "b1", "unread": []}
    other = project | {"key": "p2", "name": "Shop", "billing_account": "b2"}
    shop = ident("servers", "b").replace("p1/", "p2/")
    return {
        "complete": estate(projects=[project]),
        "every_kind": valid(),
        "large_bill": estate([bill(notes=["late_costs_missing", "small_costs_merged"])]),
        "no_bill": estate([without_cost("no_export", "b1")]),
        "denied": estate([without_cost("denied", "b1")]),
        "standard_export": estate([account(paid(None, None, CORE, "500"), status="standard_only")]),
        "only_tax": estate([account(paid(None, None, None, "90", kind="tax", project=None))]),
        "first_days_of_the_month": estate(
            [account(paid("servers", "web", CORE, "550"))], collected_at="2026-12-03T10:00:00Z"
        ),
        "two_currencies": estate(
            [
                bill(),
                account(
                    paid("servers", shop, CORE, "17000", project="p2", usd="200"),
                    fee("850", project=None, usd="10"),
                    currency="INR",
                    key="b2",
                ),
            ],
            projects=[project, other],
            servers=[vm(), vm("b", id=shop)],
        ),
        "account_not_read": estate(
            projects=[project | {"billing_account": None, "unread": ["billing_account"]}]
        ),
        "nothing_to_move": estate([account()], **NOTHING),
        "notes": estate(
            [
                account(
                    paid("servers", "web", CORE, "300"),
                    paid("disks", "data", "SSD backed PD Capacity in Mumbai", "30"),
                    paid("buckets", "images", "Nearline Storage Mumbai", "20", "Cloud Storage"),
                )
            ],
            servers=[vm(cpu=IDLE, memory=IDLE)],
            disks=[volume(type="pd-ssd", size_gib=10)],
            sql_instances=[sql(iops=9000)],
            buckets=[store(sizes=stored(NEARLINE=1000))],
        ),
    }


def answer(env: Any, file: dict[str, Any]) -> dict[str, Any]:
    found = response_body(get(completed(env, encode(file)).assessment_id))
    found["assessment_id"] = ID
    if found["gcp"]["move"]:
        found["gcp"]["move"]["prices_as_of"] = "2026-12-22"  # it is today in the tests
    assert isinstance(found, dict)
    return found


def test_the_page_is_tested_with_the_answers_of_the_api(
    api_env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(processing, "get_service_prices", lambda _region: fresh(PRICES))
    monkeypatch.setattr(assessment_worker, "get_pricing_provider", lambda _region: fresh(SIZES))
    found = {name: answer(api_env, file) for name, file in files().items()}

    def unavailable(_region: str) -> Any:
        raise ServiceUnavailableError("no prices")

    monkeypatch.setattr(processing, "get_service_prices", unavailable)
    found["no_prices"] = answer(api_env, estate())
    if os.environ.get("WRITE_GCP_ANSWERS") == "1":
        ANSWERS.write_text(json.dumps(found, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    assert json.loads(ANSWERS.read_text(encoding="utf-8")) == found
