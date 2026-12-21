"""The runtime_versions record: boto3 comes from the Lambda runtime, so each cold start logs the
versions it actually got, to compare with the tested pin (G-SUP-1)."""

from __future__ import annotations

import json
import re
import uuid

import boto3
import botocore
import pytest

from conftest import LogCapture
from migrateiq.common import logging as mlogging

VERSION = re.compile(r"[0-9A-Za-z.+-]{1,32}")


@pytest.fixture
def fresh_process(monkeypatch: pytest.MonkeyPatch) -> None:
    """Act as if no runtime_versions record was written yet in this process."""
    monkeypatch.setattr(mlogging, "_runtime_versions_logged", False)


def test_versions_are_the_installed_ones_and_nothing_else() -> None:
    versions = mlogging.runtime_versions()
    assert set(versions) == {"boto3_version", "botocore_version", "python_version"}
    assert versions["boto3_version"] == boto3.__version__
    assert versions["botocore_version"] == botocore.__version__
    for value in versions.values():
        assert VERSION.fullmatch(value)


def test_a_missing_module_reads_as_unknown() -> None:
    assert mlogging._module_version(f"no_such_module_{uuid.uuid4().hex}") == "unknown"


def test_written_once_per_process(fresh_process: None, log_capture: LogCapture) -> None:
    assert mlogging.log_runtime_versions_once(log_capture.logger) is True
    assert mlogging.log_runtime_versions_once(log_capture.logger) is False
    other = LogCapture()
    assert mlogging.log_runtime_versions_once(other.logger) is False

    (record,) = log_capture.records
    assert record["message"] == "runtime_versions"
    assert record["boto3_version"] == boto3.__version__
    assert record["botocore_version"] == botocore.__version__
    assert other.records == []


def test_stdout_logger_reports_on_creation_only_once(
    fresh_process: None, capsys: pytest.CaptureFixture[str]
) -> None:
    mlogging.get_logger(f"test-{uuid.uuid4().hex}")
    mlogging.get_logger(f"test-{uuid.uuid4().hex}")
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert [r["message"] for r in records] == ["runtime_versions"]


def test_a_logger_with_its_own_stream_never_reports(
    fresh_process: None, capsys: pytest.CaptureFixture[str]
) -> None:
    capture = LogCapture()
    assert capture.records == []
    assert capsys.readouterr().out == ""
    assert mlogging._runtime_versions_logged is False
