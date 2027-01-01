"""What core/estate_report.py asks of every cloud, and the same check in the answer of the API."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from migrateiq.common.errors import ServiceUnavailableError
from migrateiq.core import azure_report
from migrateiq.core.estate_report import build_estate_reports
from migrateiq.core.report import ReportRefusedError
from migrateiq.services import results
from report_helpers import GENERATED_AT, csv_cells, pdf_text
from test_azure_report import build, document, estimate, text_of

WORDS = azure_report._WORDS
GOOGLE = replace(
    WORDS, code="gcp", cloud="Google Cloud", place="project", cost_source="bill", list_source="list"
)


def google(made: dict[str, Any]) -> dict[str, Any]:
    """The same result as if it were of Google Cloud."""
    estate = dict(made.pop("azure"))
    estate["projects"] = estate.pop("subscriptions")
    made |= {"kind": "gcp_estate", "pricing_source": "bill", "gcp": estate}
    if made.pop("azure_pricing_source", None):
        made["gcp_pricing_source"] = "list"
        estate["move"]["gcp_prices_as_of"] = estate["move"].pop("azure_prices_as_of")
    return made


def reports(made: dict[str, Any]) -> Any:
    return build_estate_reports(made, GOOGLE, generated_at=GENERATED_AT, on_progress=lambda: None)


def unmarked(change: str) -> dict[str, Any]:
    """An estimate that does not say so."""
    made = estimate()
    if change == "null":
        made["azure"]["move"]["azure_prices_as_of"] = None
    else:
        del made["azure"]["move"]["azure_prices_as_of"]
    if change == "nor a source":
        del made["azure_pricing_source"]
    return made


@pytest.mark.parametrize("change", ["null", "missing", "nor a source"])
def test_an_estimate_is_never_shown_as_a_bill(change: str) -> None:
    results._azure_estate(estimate())
    with pytest.raises(ReportRefusedError):
        build(unmarked(change))
    with pytest.raises(ServiceUnavailableError):
        results._azure_estate(unmarked(change))


def test_the_date_under_the_name_of_another_cloud_is_refused() -> None:
    made = google(estimate())
    reports(made)
    made["gcp"]["move"]["azure_prices_as_of"] = made["gcp"]["move"].pop("gcp_prices_as_of")
    with pytest.raises(ReportRefusedError):
        reports(made)
    made["azure_pricing_source"] = made.pop("gcp_pricing_source")
    with pytest.raises(ReportRefusedError):
        reports(made)


@pytest.mark.parametrize(
    "changes",
    [
        {"preview": ""},
        {"preview": " "},
        {"estimate_note": ""},
        {"estimate_note": "The figures are list prices."},
        {"only_compared": "Another sentence, which ESTIMATE does not have."},
        *(
            {"estimate": {one: text for one, text in WORDS.estimate.items() if one != missing}}
            for missing in WORDS.estimate
        ),
        {"estimate": {**WORDS.estimate, azure_report.HOURS: ""}},
    ],
)
def test_no_cloud_can_leave_out_a_warning(changes: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="words"):
        replace(WORDS, **changes)


def test_the_estimate_is_named_for_every_cloud() -> None:
    words = replace(GOOGLE, estimate_note="Prices of {day}.")
    made = build_estate_reports(
        google(estimate()), words, generated_at=GENERATED_AT, on_progress=lambda: None
    )
    assert "This is an estimate. Prices of 28 December 2026." in " ".join(pdf_text(made.pdf))


def test_the_compared_cost_of_an_estimate_is_called_a_list_price() -> None:
    text = text_of(build(estimate()))
    assert "Their Azure list price USD 95.00" in text and "Their cost today" not in text
    assert "Their cost today USD 95.00" in text_of(build(document()))


def test_the_name_of_the_cloud_is_in_the_header_of_the_csv() -> None:
    assert csv_cells(reports(google(document())).csv)[0][-1] == "Google Cloud resources"
