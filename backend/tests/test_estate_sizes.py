"""What the reports of Azure and of Google Cloud say about sizes beside a saving, and that the page
says the same."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from migrateiq.core import estate_move
from migrateiq.core.estate_report import MADE_SMALLER, SIZE_TODAY
from migrateiq.core.sizing import SizingOptions
from test_azure_report import build as build_azure
from test_azure_report import document as azure_document
from test_gcp_report import all_cells, text_of
from test_gcp_report import build as build_gcp
from test_gcp_report import document as gcp_document

PAGE = Path(__file__).parents[2] / "frontend" / "src" / "components" / "estateWords.ts"
CLOUDS = [("gcp", gcp_document, build_gcp), ("azure", azure_document, build_azure)]


@pytest.mark.parametrize(("code", "document", "build"), CLOUDS)
@pytest.mark.parametrize(
    ("count", "start"), [(1, "1 server gets"), (1200, "1,200 servers get"), (0, None), (None, None)]
)
def test_both_reports_say_beside_the_saving_how_many_servers_were_made_smaller(
    code: str, document: Any, build: Any, count: int | None, start: str | None
) -> None:
    made = document()
    made[code]["move"].pop("made_smaller", None)  # as in a result of before
    if count is not None:
        made[code]["move"]["made_smaller"] = count
    reports = build(made)
    for text in (text_of(reports), all_cells(reports)):
        assert (MADE_SMALLER in text) is (start is not None)
        assert start is None or start + MADE_SMALLER in text
        assert SIZE_TODAY in text


@pytest.mark.parametrize(("code", "document", "build"), CLOUDS)
def test_without_a_saving_nothing_is_said_about_it(code: str, document: Any, build: Any) -> None:
    made = document()
    made[code]["move"]["comparison"] |= {
        "no_saving": "share_too_small",
        "saving_on_demand": None,
        "saving_savings_plan": None,
    }
    reports = build(made)
    assert SIZE_TODAY not in text_of(reports) and SIZE_TODAY not in all_cells(reports)


def test_the_numbers_are_those_of_the_calculation() -> None:
    assert timedelta(days=14) == estate_move.USAGE_WINDOW and "last 14 days" in MADE_SMALLER
    assert SizingOptions().headroom == 1.25 and "plus 25 percent" in MADE_SMALLER


def test_the_page_has_the_same_sentences() -> None:
    page = PAGE.read_text(encoding="utf-8")
    assert f'"{MADE_SMALLER}"' in page and f'"{SIZE_TODAY}"' in page
