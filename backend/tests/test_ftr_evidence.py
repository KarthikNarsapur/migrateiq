"""The FTR evidence pack (docs/ftr) must point only at things that exist.

T1-6 acceptance: every row of the control table points to something that exists in the
repository. A reference is a backtick span in docs/ftr/*.md whose text starts with a repository
path (`infra/...`, `backend/...`, `frontend/...`, `docs/...`, `.github/...`, `scripts/...`,
`.claude/...`, or a root file), optionally followed by `::` and a name:

- for a .tf file, a Terraform address: `aws_type.name`, `data.aws_type.name` or `module.name`;
- for a .py file, a function, class or module-level constant (`Class::method` checks both);
- for any other file, text that must appear in it (for example a workflow job id, or the title of
  a frontend test).

A bare `test_name` span must be a test function somewhere in backend/tests. Standard library only.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
FTR = REPO / "docs" / "ftr"
TESTS = REPO / "backend" / "tests"
PACK_FILES = ("README.md", "architecture.md", "controls.md", "gaps.md")
# Dated records of live observations of the running dev account (docs/ftr/evidence/*.md).
EVIDENCE_DIR = FTR / "evidence"
E2E_EVIDENCE = "docs/ftr/evidence/e2e-dev-2026-12-21.md"
# Gaps closed only by a person observing the running account, recorded in E2E_EVIDENCE.
CLOSED_BY_LIVE_OBSERVATION = ("G-LOG-3", "G-LOG-7", "G-SCAN-3", "G-AUTH-5", "G-HOST-5", "G-HOST-6")

PATH_PREFIXES = ("infra/", "backend/", "frontend/", "docs/", ".github/", "scripts/", ".claude/")
ROOT_FILES = ("README.md", "SECURITY.md", "CLAUDE.md")
STATUSES = {"Met", "Partially met", "Gap", "Not applicable", "Needs human evidence"}
SEVERITIES = ("High", "Medium", "Low")
GAP_ID = re.compile(r"\bG-[A-Z]+-\d+\b")
BACKTICK = re.compile(r"`([^`\n]+)`")
BARE_TEST = re.compile(r"^test_[a-z0-9_]+$")

# The owner's list: controls that only a person can show from the AWS account or a process. The
# pack must keep every one of them as "Needs human evidence" and must not count them as met.
HUMAN_EVIDENCE_CONTROLS = 12
STATUS_COUNTS = {
    "Met": 49,
    "Partially met": 23,
    "Gap": 13,
    "Needs human evidence": HUMAN_EVIDENCE_CONTROLS,
    "Not applicable": 1,
}
# Proof for a Met row: a test, or a CI workflow job. A Terraform address alone is not proof.
PROOF_PATHS = ("backend/tests/", "frontend/tests/", ".github/workflows/")


def _prose(text: str) -> str:
    """The text without fenced code blocks (Mermaid diagrams), which hold no references."""
    kept: list[str] = []
    fenced = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
            continue
        if not fenced:
            kept.append(line)
    return "\n".join(kept)


def _is_path_reference(token: str) -> bool:
    head = token.split("::", 1)[0]
    return head.startswith(PATH_PREFIXES) or head in ROOT_FILES


def _references(text: str) -> list[str]:
    return [
        t for t in BACKTICK.findall(_prose(text)) if _is_path_reference(t) or BARE_TEST.match(t)
    ]


def _all_test_names() -> set[str]:
    names: set[str] = set()
    for path in TESTS.glob("*.py"):
        names.update(re.findall(r"^\s*def (test_[a-z0-9_]+)\(", path.read_text("utf-8"), re.M))
    return names


def _tf_defines(text: str, address: str) -> bool:
    parts = address.split(".")
    if len(parts) == 3 and parts[0] == "data":
        pattern = rf'^\s*data\s+"{re.escape(parts[1])}"\s+"{re.escape(parts[2])}"'
    elif len(parts) == 2 and parts[0] == "module":
        pattern = rf'^\s*module\s+"{re.escape(parts[1])}"'
    elif len(parts) == 2:
        pattern = rf'^\s*resource\s+"{re.escape(parts[0])}"\s+"{re.escape(parts[1])}"'
    else:
        return False
    return re.search(pattern, text, re.M) is not None


def _py_defines(text: str, name: str) -> bool:
    n = re.escape(name)
    pattern = rf"^\s*(?:async\s+)?(?:def|class)\s+{n}\b|^{n}\s*[:=]"
    return re.search(pattern, text, re.M) is not None


def _problem(token: str, test_names: set[str]) -> str | None:
    """Why the reference is broken, or None if it resolves."""
    if BARE_TEST.match(token):
        return None if token in test_names else f"no test named {token} in backend/tests"
    head, *names = token.split("::")
    if ".." in Path(head).parts or Path(head).is_absolute():
        return f"{token}: path must be relative and inside the repository"
    if "*" in head:
        return None if list(REPO.glob(head)) else f"{token}: glob matches nothing"
    path = REPO / head
    if not path.exists():
        return f"{token}: {head} does not exist"
    if not names:
        return None
    if path.is_dir():
        return f"{token}: a name cannot follow a directory"
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".tf":
        if len(names) != 1 or not _tf_defines(text, names[0]):
            return f"{token}: no such Terraform address in {head}"
    elif path.suffix == ".py":
        missing = [n for n in names if not _py_defines(text, n)]
        if missing:
            return f"{token}: {', '.join(missing)} not defined in {head}"
    elif any(n not in text for n in names):
        return f"{token}: text not found in {head}"
    return None


def _table_rows(text: str, columns: int) -> list[list[str]]:
    """Data rows of every Markdown table with this many columns (header and rule skipped)."""
    rows: list[list[str]] = []
    lines = _prose(text).splitlines()
    for index, line in enumerate(lines):
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) != columns or set(line) <= set("|-: "):
            continue
        next_line = lines[index + 1] if index + 1 < len(lines) else ""
        if next_line.startswith("|") and set(next_line.strip()) <= set("|-: "):
            continue  # the header row
        rows.append(cells)
    return rows


def _read(name: str) -> str:
    return (FTR / name).read_text(encoding="utf-8")


def _evidence_files() -> list[str]:
    """Names relative to docs/ftr, for example evidence/e2e-dev-2026-12-21.md."""
    return sorted(str(p.relative_to(FTR)) for p in EVIDENCE_DIR.glob("*.md"))


def _gap_sections() -> tuple[set[str], set[str]]:
    """Ids of open gaps (the 5-column tables) and of closed gaps (the closing section)."""
    open_part, closed_part = _read("gaps.md").split("## Closed since the first draft", 1)
    open_ids = {row[0] for row in _table_rows(open_part, 5)}
    closed_ids = {g for row in _table_rows(closed_part, 4) for g in GAP_ID.findall(row[0])}
    return open_ids, closed_ids


# --- The pack itself ---------------------------------------------------------------------------


def test_the_pack_files_exist() -> None:
    for name in PACK_FILES:
        assert (FTR / name).is_file(), f"docs/ftr/{name} is missing"


def test_every_reference_in_the_pack_exists() -> None:
    test_names = _all_test_names()
    problems: list[str] = []
    count = 0
    for name in (*PACK_FILES, *_evidence_files()):
        for token in _references(_read(name)):
            count += 1
            problem = _problem(token, test_names)
            if problem:
                problems.append(f"docs/ftr/{name}: {problem}")
    assert count > 250, "the pack should reference the repository heavily; was the parser broken?"
    assert not problems, "\n".join(problems)


def test_every_control_row_has_an_allowed_status_and_evidence() -> None:
    rows = _table_rows(_read("controls.md"), 4)
    assert len(rows) >= 80
    for control, status, evidence, _notes in rows:
        assert status in STATUSES, f"{control}: status {status!r} is not one of {sorted(STATUSES)}"
        refs = [t for t in BACKTICK.findall(evidence) if _is_path_reference(t)]
        assert refs, f"{control}: the evidence names nothing in the repository"


def test_controls_that_are_not_met_name_a_gap_or_what_a_person_must_provide() -> None:
    open_ids, _closed = _gap_sections()
    for control, status, _evidence, notes in _table_rows(_read("controls.md"), 4):
        if status in {"Gap", "Partially met"}:
            assert set(GAP_ID.findall(notes)) & open_ids, (
                f"{control}: a {status} row must name an open gap id in docs/ftr/gaps.md"
            )
        if status == "Needs human evidence":
            assert "provide" in notes.lower() or "decision" in notes, (
                f"{control}: say what the person has to provide"
            )


def test_every_gap_row_has_a_source_and_a_severity_and_a_unique_id() -> None:
    rows = _table_rows(_read("gaps.md"), 5)
    assert len(rows) >= 60
    seen: set[str] = set()
    for gap_id, _item, source, severity, closes_by in rows:
        assert GAP_ID.fullmatch(gap_id), f"bad gap id {gap_id!r}"
        assert gap_id not in seen, f"duplicate gap id {gap_id}"
        seen.add(gap_id)
        assert severity.startswith(SEVERITIES), f"{gap_id}: severity {severity!r}"
        assert any(_is_path_reference(t) for t in BACKTICK.findall(source)), (
            f"{gap_id}: the source names no file in the repository"
        )
        assert re.search(r"Code|Human|CloudThat|Accepted", closes_by), f"{gap_id}: closes by?"


def test_every_gap_id_used_elsewhere_is_defined_in_gaps_md() -> None:
    open_ids, closed_ids = _gap_sections()
    defined = open_ids | closed_ids
    for name in ("controls.md", "architecture.md", "README.md", *_evidence_files()):
        used = set(GAP_ID.findall(_read(name)))
        assert used <= defined, f"docs/ftr/{name} uses undefined gap ids {sorted(used - defined)}"


def test_a_met_row_cites_a_test_or_a_workflow_not_only_a_terraform_address() -> None:
    for control, status, evidence, _notes in _table_rows(_read("controls.md"), 4):
        if status != "Met":
            continue
        proofs = [
            t
            for t in BACKTICK.findall(evidence)
            if BARE_TEST.match(t) or t.split("::", 1)[0].startswith(PROOF_PATHS)
        ]
        assert proofs, f"{control}: a Met row must cite a test or a CI workflow, not only a file"


def test_the_status_counts_in_the_readme_match_the_control_table() -> None:
    from collections import Counter

    counts = Counter(r[1] for r in _table_rows(_read("controls.md"), 4))
    assert dict(counts) == STATUS_COUNTS, "update STATUS_COUNTS and docs/ftr/README.md together"
    total = sum(STATUS_COUNTS.values())
    assert (
        f"{total} controls, of which {STATUS_COUNTS['Met']} Met, "
        f"{STATUS_COUNTS['Partially met']} Partially met, {STATUS_COUNTS['Gap']} Gap"
    ) in " ".join(_read("README.md").split())


def test_the_human_evidence_controls_are_kept_and_never_counted_as_met() -> None:
    rows = _table_rows(_read("controls.md"), 4)
    human = [r[0] for r in rows if r[1] == "Needs human evidence"]
    assert len(human) == HUMAN_EVIDENCE_CONTROLS, (
        f"expected {HUMAN_EVIDENCE_CONTROLS} controls that need human evidence, found "
        f"{len(human)}; update HUMAN_EVIDENCE_CONTROLS only when the owner agrees the list changed"
    )
    text = _read("controls.md")
    for needle in ("Root user has MFA", "Account API activity logged (CloudTrail)"):
        assert needle in text, f"the human-evidence control {needle!r} was dropped"


def test_the_end_to_end_run_stays_an_open_gap_until_a_person_has_done_it() -> None:
    open_ids, closed_ids = _gap_sections()
    assert "G-PEND-4" in open_ids, "G-PEND-4 must stay open until every runbook step is recorded"
    assert "G-PEND-4" not in closed_ids
    open_part = _read("gaps.md").split("## Closed since the first draft", 1)[0]
    assert "has been run against dev by a person only in part" in open_part
    assert "docs/runbooks/e2e-dev.md" in open_part
    assert E2E_EVIDENCE in open_part
    # The steps not yet run are still named, so the gap cannot be silently emptied.
    for step in ("past TTL", "browser storage", "link expiry", "G-SCAN-4"):
        assert step in open_part, f"G-PEND-4 no longer names the open step {step!r}"


def test_gaps_closed_by_live_observation_cite_the_evidence_file() -> None:
    open_ids, closed_ids = _gap_sections()
    closed_part = _read("gaps.md").split("## Closed since the first draft", 1)[1]
    rows = {g: row for row in _table_rows(closed_part, 4) for g in GAP_ID.findall(row[0])}
    for gap_id in CLOSED_BY_LIVE_OBSERVATION:
        assert gap_id in closed_ids and gap_id not in open_ids, gap_id
        what, evidence = rows[gap_id][1], rows[gap_id][2]
        assert what.startswith("Closed by live observation"), gap_id
        assert E2E_EVIDENCE in what and E2E_EVIDENCE in evidence, gap_id


# Identifiers that must appear nowhere in the pack or the evidence files (CLAUDE.md rules 4 and 7).
_IDENTIFIERS = {
    "a 12-digit number (account ID)": re.compile(r"(?<![0-9])[0-9]{12}(?![0-9])"),
    "an ARN": re.compile(r"\barn:", re.I),
    "a UUID (user, assessment or correlation ID)": re.compile(
        r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I
    ),
    "a JWT": re.compile(r"\beyJ[A-Za-z0-9_-]{10,}"),
    # A real API host; the bare words "execute-api endpoint" are fine.
    "an API Gateway host": re.compile(r"[a-z0-9]+\.execute-api\.", re.I),
    "a Cognito user pool ID": re.compile(r"\b[a-z]{2}-[a-z]+-\d_[A-Za-z0-9]{9}\b"),
    "a tenant ID": re.compile(r"\bt-[0-9a-f]{8}"),
}
# Only for evidence files: the pack itself legitimately mentions `@` (for example `npx wrangler@`).
_EVIDENCE_ONLY_IDENTIFIERS = {
    "an @ (email address)": re.compile(r"@"),
    "an SNS unsubscribe link": re.compile(r"unsubscribe", re.I),
}


def test_evidence_files_exist_and_hold_no_identifiers() -> None:
    names = _evidence_files()
    assert f"evidence/{Path(E2E_EVIDENCE).name}" in names
    patterns = {**_IDENTIFIERS, **_EVIDENCE_ONLY_IDENTIFIERS}
    for name in names:
        text = _read(name)
        for what, pattern in patterns.items():
            assert not pattern.search(text), f"docs/ftr/{name} contains {what} (CLAUDE.md rule 4)"


def test_pack_files_hold_no_identifiers() -> None:
    for name in PACK_FILES:
        text = _read(name)
        for what, pattern in _IDENTIFIERS.items():
            assert not pattern.search(text), f"docs/ftr/{name} contains {what} (CLAUDE.md rule 4)"


def test_closed_gaps_are_not_also_listed_as_open() -> None:
    open_ids, closed_ids = _gap_sections()
    both = open_ids & closed_ids
    assert not both, f"{sorted(both)} listed as both closed and open"


def test_no_iam_user_or_access_key_resource_exists_under_infra() -> None:
    """The proof for "workloads use roles, not IAM users": no Terraform declares either."""
    offenders = [
        str(path.relative_to(REPO))
        for path in (REPO / "infra").rglob("*.tf")
        if re.search(
            r'^\s*resource\s+"aws_iam_(user|access_key|user_login_profile)"',
            path.read_text(encoding="utf-8"),
            re.M,
        )
    ]
    assert not offenders, f"IAM users or access keys are declared in {offenders}"


def test_no_vpc_or_network_attached_resources_exist_under_infra() -> None:
    """The proof for "security groups and public subnets are not applicable"."""
    pattern = re.compile(
        r'^\s*(?:resource\s+"aws_(?:vpc|subnet|security_group|instance|db_instance|'
        r'rds_cluster|nat_gateway|internet_gateway|network_interface|lb|elasticache_cluster)"'
        r"|vpc_config\s*\{)",
        re.M,
    )
    offenders = [
        str(p.relative_to(REPO))
        for p in (REPO / "infra").rglob("*.tf")
        if pattern.search(p.read_text(encoding="utf-8"))
    ]
    assert not offenders, f"network-attached resources or vpc_config in {offenders}"


# --- The checker catches what it should --------------------------------------------------------


def test_the_checker_rejects_missing_paths_addresses_symbols_and_tests() -> None:
    names = _all_test_names()
    assert _problem("infra/modules/no_such_module/main.tf", names)
    assert _problem("infra/modules/data/main.tf::aws_dynamodb_table.no_such_table", names)
    assert _problem("infra/modules/data/main.tf::data.aws_iam_policy_document.nope", names)
    assert _problem("backend/src/migrateiq/common/auth.py::no_such_function", names)
    assert _problem("backend/tests/test_auth.py::test_that_does_not_exist", names)
    assert _problem("test_that_does_not_exist_anywhere", names)
    assert _problem(".github/workflows/ci.yml::no-such-job-text", names)
    assert _problem("docs/../../etc/passwd", names)


def test_the_checker_accepts_real_references() -> None:
    names = _all_test_names()
    assert _problem("infra/modules/data/main.tf::aws_dynamodb_table.app", names) is None
    assert (
        _problem("infra/modules/data/main.tf::data.aws_iam_policy_document.db_key", names) is None
    )
    assert _problem("infra/envs/dev/main.tf::module.api", names) is None
    assert _problem("backend/src/migrateiq/common/tenancy.py::PK_ATTRIBUTE", names) is None
    assert _problem("backend/src/migrateiq/common/tenancy.py::TenantRepository", names) is None
    assert _problem("backend/tests/test_auth.py::test_empty", names) is None
    assert _problem("test_empty", names) is None
    assert _problem("backend/src/migrateiq/handlers/", names) is None


def test_the_identifier_check_catches_what_it_should() -> None:
    samples = {
        "a 12-digit number (account ID)": "account " + "0" * 12,
        "an @ (email address)": "someone" + "@" + "example.com",
        "an ARN": "arn" + ":aws:sns:region:x:topic",
        "an API Gateway host": "abcde12345" + ".execute-api." + "region.amazonaws.com",
        "a Cognito user pool ID": "ap-south-1" + "_" + "AbCdEfGh1",
        "a tenant ID": "t-" + "0a1b2c3d",
        "a UUID (user, assessment or correlation ID)": "-".join("a" * n for n in (8, 4, 4, 4, 12)),
        "a JWT": "eyJ" + "hbGciOiJSUzI1NiJ9",
        "an SNS unsubscribe link": "unsubscribe-v2.html",
    }
    patterns = {**_IDENTIFIERS, **_EVIDENCE_ONLY_IDENTIFIERS}
    for what, sample in samples.items():
        assert patterns[what].search(sample), what
    harmless = "t- plus sub, `t-<sub>`, the default `execute-api` endpoint, 932.41 USD, 81.35 %"
    assert not any(p.search(harmless) for p in patterns.values())


def test_fenced_blocks_and_ordinary_code_spans_are_not_references() -> None:
    text = "`TENANT#*` and `custom:tenant_id`\n```mermaid\n`infra/missing.tf`\n```\n"
    assert _references(text) == []
