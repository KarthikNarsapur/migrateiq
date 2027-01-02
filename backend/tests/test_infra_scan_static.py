"""Static guards on the Terraform under infra/, which needs no terraform binary.

GuardDuty enables EventBridge notifications on the uploads bucket itself through the scan role, and
Terraform must not own the detector or the bucket notification (see infra/bootstrap/scan_role.tf).
"""

from __future__ import annotations

import re
from pathlib import Path

INFRA = Path(__file__).resolve().parents[2] / "infra"
SCAN = INFRA / "modules" / "scan"


def _tf_files() -> list[Path]:
    return [p for p in INFRA.rglob("*.tf") if ".terraform" not in p.parts]


def _code(path: Path) -> str:
    """The file without comment lines, so comments may name what is forbidden."""
    lines = path.read_text(encoding="utf-8").splitlines()
    return "\n".join(line for line in lines if not line.lstrip().startswith(("#", "//")))


def _resource_types(path: Path) -> set[str]:
    return set(re.findall(r'^\s*resource\s+"([a-z0-9_]+)"', _code(path), re.MULTILINE))


def test_terraform_files_exist() -> None:
    assert _tf_files()
    assert (SCAN / "main.tf").is_file()


def test_no_guardduty_detector_resource_or_data_source_anywhere() -> None:
    for path in _tf_files():
        code = _code(path)
        assert not re.search(r'(resource|data)\s+"aws_guardduty_detector"', code), path
        assert "aws_guardduty_detector" not in code, path


def test_no_s3_bucket_notification_anywhere() -> None:
    for path in _tf_files():
        assert "aws_s3_bucket_notification" not in _code(path), path


def test_scan_module_creates_the_protection_plan_but_no_iam_role() -> None:
    types: set[str] = set()
    for path in SCAN.glob("*.tf"):
        types |= _resource_types(path)
    assert "aws_guardduty_malware_protection_plan" in types
    assert not {t for t in types if t.startswith("aws_iam_")}


def test_scan_module_scans_only_the_incoming_prefix() -> None:
    code = _code(SCAN / "main.tf")
    assert re.search(r'object_prefixes\s*=\s*\["incoming/"\]', code)
    assert re.search(r'status\s*=\s*"ENABLED"', code)


def test_scan_module_names_use_the_name_prefix() -> None:
    code = _code(SCAN / "main.tf")
    names = re.findall(r"^\s*(?:name|alarm_name)\s*=\s*(.+)$", code, re.MULTILINE)
    assert names
    assert all(n.startswith('"${var.name_prefix}-') for n in names), names


def test_every_result_of_a_scan_counts_towards_the_alarm_on_many_scans() -> None:
    many = _code(SCAN / "main.tf").split("    many = {", 1)[1].split("    }", 1)[0]
    for status in ("NO_THREATS_FOUND", "THREATS_FOUND", "UNSUPPORTED", "ACCESS_DENIED", "FAILED"):
        assert f'"{status}"' in many
    assert re.search(r"period\s*=\s*3600\b", many) and re.search(r"threshold\s*=\s*60\b", many)


def test_dev_env_wires_scan_module_without_literal_account_or_key_ids() -> None:
    code = _code(INFRA / "envs" / "dev" / "main.tf")
    assert re.search(r'source\s*=\s*"\.\./\.\./modules/scan"', code)
    assert re.search(r"required_tags\s*=", code)
    assert re.search(r"scan_role_arn\s*=", code)
    assert not re.search(r"\b[0-9]{12}\b", code)
    for path in SCAN.glob("*.tf"):
        scan_code = _code(path)
        assert not re.search(r"\b[0-9]{12}\b", scan_code), path
        assert ":kms:" not in scan_code, path
        assert "aws_sns_" not in scan_code, path
