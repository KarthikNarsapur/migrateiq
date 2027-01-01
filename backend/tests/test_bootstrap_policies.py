"""Static checks on the Terraform IAM policies in infra/bootstrap.

No terraform binary is needed: the .tf files are scanned as text. These tests guard CLAUDE.md
rule 3 (least privilege, boundary on every role) and the apigw-cloudwatch exemption conditions:
the apply role must have no path to modify or pass `migrateiq-apigw-cloudwatch`.
"""

from __future__ import annotations

import fnmatch
import json
import re
from dataclasses import dataclass
from pathlib import Path

INFRA = Path(__file__).resolve().parents[2] / "infra"
BOOTSTRAP = INFRA / "bootstrap"
PREFIX = "migrateiq"
APIGW_CW_ROLE = "migrateiq-apigw-cloudwatch"
# Roles allowed to omit permissions_boundary, per CLAUDE.md rule 3.
BOUNDARY_EXEMPT_ROLES = {"plan", "apply", "apigw_cloudwatch"}
# Services whose resources must be named after the project prefix wherever the API allows it.
PREFIX_SCOPED_SERVICES = {"sqs", "sns", "states", "lambda", "wafv2", "cloudfront", "acm"}


@dataclass
class Statement:
    document: str
    sid: str
    effect: str
    actions: list[str]
    resources: list[str]
    raw: str
    preceding: str


def _strip_comment(line: str) -> str:
    out, in_str = [], False
    for ch in line:
        if ch == '"':
            in_str = not in_str
        if ch == "#" and not in_str:
            break
        out.append(ch)
    return "".join(out)


def _block_end(text: str, open_index: int) -> int:
    """Index just past the brace closing the one at open_index, skipping strings and comments."""
    depth, i, n = 0, open_index, len(text)
    while i < n:
        ch = text[i]
        if ch == '"':
            i += 1
            while text[i] != '"':
                if text[i] == "\\":
                    i += 1
                elif text[i : i + 2] == "${":
                    i = _block_end(text, i + 1) - 1
                i += 1
        elif ch == "#":
            while i < n and text[i] != "\n":
                i += 1
            continue
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    raise AssertionError("unbalanced braces")


def _locals() -> dict[str, str]:
    found: dict[str, str] = {}
    for path in BOOTSTRAP.glob("*.tf"):
        for line in path.read_text(encoding="utf-8").splitlines():
            m = re.match(r'\s{2}(\w+)\s*=\s*"(.*)"\s*(#.*)?$', line)
            if m:
                found[m.group(1)] = m.group(2)
    return found


def _resolve(value: str, known: dict[str, str]) -> str:
    for _ in range(6):
        value = re.sub(r"\$\{local\.(\w+)\}", lambda m: known.get(m.group(1), "UNKNOWN"), value)
    value = value.replace("${var.project_prefix}", PREFIX)
    return value.replace("${local.account_id}", "ACCT")


def _strings(expr: str, known: dict[str, str]) -> list[str]:
    """String values of a list expression; bare local references are resolved too."""
    values = [_resolve(s, known) for s in re.findall(r'"((?:[^"\\]|\\.)*)"', expr)]
    for name in re.findall(r"(?<![\w\"$.])local\.(\w+)", expr):
        if name in known:
            values.append(_resolve(known[name], known))
    return values


def _attr(body: str, name: str) -> str:
    m = re.search(rf"^\s{{4}}{name}\s*=\s*(\[|\"|[\w.]+)", body, re.MULTILINE)
    if not m:
        return ""
    start = m.end() - 1
    if m.group(1) == "[":
        depth, i = 0, start
        while True:
            if body[i] == '"':
                i += 1
                while body[i] != '"':
                    i += 1
            elif body[i] == "[":
                depth += 1
            elif body[i] == "]":
                depth -= 1
                if depth == 0:
                    return body[start : i + 1]
            i += 1
    return body[m.start(1) : body.index("\n", m.start(1))]


def _statements() -> list[Statement]:
    known = _locals()
    out: list[Statement] = []
    for path in sorted(BOOTSTRAP.glob("*.tf")):
        text = path.read_text(encoding="utf-8")
        for doc in re.finditer(r'data "aws_iam_policy_document" "(\w+)" \{', text):
            end = _block_end(text, doc.end() - 1)
            body = text[doc.end() : end]
            for st in re.finditer(r"^\s{2}statement \{", body, re.MULTILINE):
                s_end = _block_end(body, st.end() - 1)
                raw = body[st.start() : s_end]
                code = "\n".join(_strip_comment(line) for line in raw.splitlines())
                before = body[: st.start()].splitlines()
                comments = []
                for line in reversed(before):
                    if line.strip().startswith("#"):
                        comments.append(line)
                    else:
                        break
                sid = re.search(r'sid\s*=\s*"(\w+)"', code)
                effect = re.search(r'effect\s*=\s*"(\w+)"', code)
                out.append(
                    Statement(
                        document=doc.group(1),
                        sid=sid.group(1) if sid else "",
                        effect=effect.group(1) if effect else "Allow",
                        actions=_strings(_attr(code, "actions"), known),
                        resources=_strings(_attr(code, "resources"), known),
                        raw=raw,
                        preceding="\n".join(comments),
                    )
                )
    return out


def _allows() -> list[Statement]:
    return [s for s in _statements() if s.effect == "Allow"]


def test_the_scanner_finds_the_policies() -> None:
    docs = {s.document for s in _statements()}
    assert {"boundary", "apply_api", "apply_observability", "apply_workflow", "apply_edge"} <= docs
    assert all(s.actions for s in _statements()), "scanner failed to read an action list"
    for s in _statements():
        if s.document in {"apply_workflow", "apply_edge", "plan_workflow_read", "plan_edge_read"}:
            assert s.resources, f"{s.document}/{s.sid}: scanner failed to read resources"


def test_no_allow_statement_uses_a_wildcard_action() -> None:
    for s in _allows():
        if s.document == "state_key":
            continue  # Key policy for human state administrators; not a pipeline role.
        for action in s.actions:
            assert "*" not in action, f"{s.document}/{s.sid}: wildcard action {action}"


def _star_resource_lines(raw: str) -> list[tuple[str, str]]:
    """(line, line above) for each line of the statement that holds a "*" resource string."""
    lines = raw.splitlines()
    in_resources, found = False, []
    for i, line in enumerate(lines):
        code = _strip_comment(line)
        if re.match(r"\s{4}resources\s*=", code):
            in_resources = True
        if in_resources and re.search(r'"\*"', code):
            found.append((line, lines[i - 1] if i else ""))
        if in_resources and "]" in code:
            in_resources = False
    return found


def test_every_star_resource_is_explained_on_or_directly_above_its_line() -> None:
    for s in _allows():
        if "*" not in s.resources:
            continue
        lines = _star_resource_lines(s.raw)
        assert lines, f"{s.document}/{s.sid}: scanner could not find the * resource line"
        for line, above in lines:
            explained = "#" in line[line.index('"*"') :] or above.strip().startswith("#")
            assert explained, f"{s.document}/{s.sid}: resource * has no comment on or above it"


NEW_DOCUMENTS = {
    "apply_workflow",
    "apply_edge",
    "plan_workflow_read",
    "plan_edge_read",
    "apply_deploy",
    "plan_deploy_read",
}
TAGGED_CREATE_SERVICES = {"sqs", "states", "sns", "wafv2", "cloudfront", "acm"}
UNTAGGABLE_CLOUDFRONT = re.compile(
    r"cloudfront:Create(CachePolicy|OriginAccessControl|ResponseHeadersPolicy)"
)


def test_no_resource_tag_condition_is_satisfied_by_a_missing_tag() -> None:
    for s in _allows():
        if s.document not in NEW_DOCUMENTS:
            continue
        for cond in re.finditer(r"condition \{(.*?)\n    \}", s.raw, re.DOTALL):
            body = cond.group(1)
            test = re.search(r'test\s*=\s*"(\w+)"', body)
            var = re.search(r'variable\s*=\s*"([^"]+)"', body)
            if test and var and var.group(1).startswith("aws:ResourceTag/"):
                if s.actions == ["lambda:TagResource"] and "aws:RequestTag/Project" in s.raw:
                    continue  # Tag-on-create: the request tags are required, as for Cognito.
                assert "IfExists" not in test.group(1), f"{s.document}/{s.sid}: {body}"


def test_cloudfront_tag_resource_only_applies_to_untagged_distributions() -> None:
    for s in _allows():
        if "cloudfront:TagResource" not in s.actions:
            continue
        if "aws:RequestTag/Project" in s.raw:
            assert re.search(r'"Null"\s*variable\s*=\s*"aws:ResourceTag/Project"', s.raw), (
                f"{s.document}/{s.sid}: tagging needs a Null check on the resource Project tag"
            )
            assert not {"cloudfront:UpdateDistribution", "cloudfront:DeleteDistribution"} & set(
                s.actions
            )


def test_every_create_statement_requires_the_project_request_tag() -> None:
    for s in _allows():
        for action in s.actions:
            service, _, name = action.partition(":")
            creates = name.startswith("Create") or action == "acm:RequestCertificate"
            if service not in TAGGED_CREATE_SERVICES or not creates:
                continue
            if UNTAGGABLE_CLOUDFRONT.fullmatch(action):
                continue
            if action == "cloudfront:CreateInvalidation":
                # Acts on an existing distribution, so it is limited by its resource tags.
                assert "aws:ResourceTag/Project" in s.raw, f"{s.document}/{s.sid}"
                continue
            if s.resources and all("managedruleset" in r for r in s.resources):
                continue  # Referencing AWS's own rule groups, not creating our resource.
            assert "aws:RequestTag/Project" in s.raw, f"{s.document}/{s.sid}: {action}"
            assert "aws:RequestTag/Environment" in s.raw, f"{s.document}/{s.sid}: {action}"


def test_sns_and_sqs_key_use_is_limited_to_those_services_in_this_region() -> None:
    (stmt,) = [s for s in _allows() if s.sid == "UseDevKeysThroughSnsAndSqs"]
    assert re.search(r'"kms:ViaService"', stmt.raw)
    via = re.search(r'kms:ViaService"\s*values\s*=\s*\[([^\]]*)\]', stmt.raw)
    assert via, "kms:ViaService condition missing"
    assert re.search(r'test\s*=\s*"StringEquals"\s*variable\s*=\s*"kms:ViaService"', stmt.raw)
    assert sorted(re.findall(r'"([^"]+)"', via.group(1))) == [
        "sns.${local.region}.amazonaws.com",
        "sqs.${local.region}.amazonaws.com",
    ]
    assert "aws:ResourceTag/Project" in stmt.raw


def test_project_services_are_scoped_to_the_project_prefix() -> None:
    for s in _allows():
        for resource in s.resources:
            if resource == "*":
                continue
            m = re.match(r"arn:\$\{local\.partition\}:(\w+):|arn:[^:]*:(\w+):", resource)
            service = (m.group(1) or m.group(2)) if m else None
            if service not in PREFIX_SCOPED_SERVICES:
                continue
            if "managedruleset" in resource:
                continue  # AWS managed rule groups are not ours.
            tail = resource.split(":", 5)[-1] if resource.count(":") >= 5 else resource
            if service == "cloudfront" and re.search(
                r":(origin-access-control|response-headers-policy|cache-policy)/", resource
            ):
                continue  # These cannot be tagged; the comment in the policy says so.
            if service in {"cloudfront", "acm"}:
                # Distribution and certificate IDs are random; these are limited by tags, which
                # must then appear as a condition on the same statement.
                assert "aws:ResourceTag/Project" in s.raw or "aws:RequestTag/Project" in s.raw, (
                    f"{s.document}/{s.sid}: {resource} needs a Project tag condition"
                )
            elif service == "lambda" and "event-source-mapping" in resource:
                continue
            else:
                assert PREFIX in tail, f"{s.document}/{s.sid}: {resource} is not project scoped"


def test_the_pipeline_policies_say_openly_which_roles_they_reach() -> None:
    """The next test and the one for the account reader compare names, so nothing may hide a name.
    The pipeline roles do not carry the boundary, so they must not get any sts right either."""
    checked = 0
    for s in _allows():
        if not s.document.startswith(("apply", "plan")) or s.document.endswith("_trust"):
            continue
        checked += 1
        raw = "\n".join(_strip_comment(line) for line in s.raw.splitlines())
        assert "not_actions" not in raw and "not_resources" not in raw, f"{s.document}/{s.sid}"
        assert not re.search(r"\baws_iam_role\.", raw), f"{s.document}/{s.sid}: role by reference"
        assert s.actions, f"{s.document}/{s.sid}: actions not readable for these tests"
        if any(a.startswith("iam:") for a in s.actions):
            assert s.resources, f"{s.document}/{s.sid}: resources not readable for these tests"
        assert not [a for a in s.actions if a.startswith("sts:")], f"{s.document}/{s.sid}: sts"
    assert checked > 50


def test_apply_role_cannot_modify_or_pass_the_apigw_cloudwatch_role() -> None:
    for s in _allows():
        if s.document in {"boundary", "plan"}:
            continue  # The plan role only reads IAM; the boundary denies iam:*.
        if any(a.startswith("iam:") for a in s.actions):
            for resource in s.resources:
                assert resource != "*", f"{s.document}/{s.sid}: iam action on *"
                name = resource.rsplit("/", 1)[-1] if ":role/" in resource else None
                if name:
                    assert not fnmatch.fnmatchcase(APIGW_CW_ROLE, name), (
                        f"{s.document}/{s.sid}: {resource} matches {APIGW_CW_ROLE}"
                    )
            if "iam:PassRole" in s.actions:
                assert "iam:PassedToService" in s.raw, f"{s.sid}: PassRole without a service"
        assert APIGW_CW_ROLE not in " ".join(s.resources)
        if any(a.startswith("apigateway:") for a in s.actions):
            for resource in s.resources:
                assert (
                    "/restapis" in resource or "/tags/" in resource or "/usageplans" in resource
                ), (
                    f"{s.document}/{s.sid}: apigateway action outside REST APIs ({resource}); "
                    "the account setting that holds the CloudWatch role must stay out of reach"
                )


def test_pass_role_reaches_step_functions_and_lambda_only_through_dev_roles() -> None:
    (stmt,) = [s for s in _allows() if s.sid == "PassDevRolesToLambdaAndApiGateway"]
    assert stmt.resources == [f"arn:aws:iam::ACCT:role/{PREFIX}-dev-*"] or all(
        r.endswith(f":role/{PREFIX}-dev-*") for r in stmt.resources
    )
    assert "states.amazonaws.com" in stmt.raw


def test_boundary_keeps_its_denies_and_gains_the_upload_read_permissions() -> None:
    boundary = [s for s in _statements() if s.document == "boundary"]
    deny_iam = [s for s in boundary if s.effect == "Deny" and "iam:*" in s.actions]
    assert deny_iam, "the boundary must deny iam:*"
    version = [s for s in boundary if "s3:GetObjectVersion" in s.actions and s.effect == "Allow"]
    assert any(
        s.resources and all(r.endswith("/incoming/*") for r in s.resources)
        for s in version
        if "aws:PrincipalArn" not in s.raw
    ), "Lambda runtime roles need s3:GetObjectVersion on incoming/* of the uploads bucket"
    assert any("s3:GetObjectTagging" in s.actions for s in boundary if s.effect == "Allow")
    sqs = [s for s in boundary if any(a.startswith("sqs:") for a in s.actions)]
    assert sqs, "runtime roles need queue access"
    for s in sqs:
        assert s.effect == "Allow"
        assert not {"sqs:CreateQueue", "sqs:DeleteQueue", "sqs:SetQueueAttributes"} & set(s.actions)


def test_boundary_does_not_grant_pipeline_only_services() -> None:
    boundary_actions = {a for s in _allows() if s.document == "boundary" for a in s.actions}
    for prefix in ("cloudfront:", "wafv2:", "sns:", "acm:", "apigateway:", "iam:"):
        assert not any(a.startswith(prefix) for a in boundary_actions), prefix


def test_every_managed_policy_is_protected_from_the_apply_role() -> None:
    oidc = (BOOTSTRAP / "github_oidc.tf").read_text(encoding="utf-8")
    deny = oidc[oidc.index('sid    = "DenyChangesToPipelineIdentity"') :]
    deny = deny[: deny.index("\n  }\n")]
    for path in BOOTSTRAP.glob("*.tf"):
        for name in re.findall(r'resource "aws_iam_policy" "(\w+)"', path.read_text("utf-8")):
            assert f"aws_iam_policy.{name}.arn" in deny, f"{name} is not in the apply role's deny"


def test_every_module_policy_is_attached_and_within_the_attachment_limit() -> None:
    text = "\n".join(p.read_text("utf-8") for p in BOOTSTRAP.glob("*.tf"))
    for role in ("apply", "plan"):
        attached = re.findall(
            rf'resource "aws_iam_role_policy_attachment" "\w+" \{{\s*role\s*=\s*'
            rf"aws_iam_role\.{role}\.name",
            text,
        )
        assert attached, role
        assert len(attached) <= 9, "the default limit is 10 managed policies per role"
    policies = set(re.findall(r'resource "aws_iam_policy" "(\w+)"', text))
    attached_policies = set(re.findall(r"policy_arn\s*=\s*aws_iam_policy\.(\w+)\.arn", text))
    assert policies - {"boundary"} <= attached_policies


def test_every_iam_role_carries_the_boundary_unless_exempt() -> None:
    for path in INFRA.rglob("*.tf"):
        text = path.read_text("utf-8")
        for m in re.finditer(r'resource "aws_iam_role" "(\w+)" \{', text):
            body = text[m.end() : _block_end(text, m.end() - 1)]
            if m.group(1) in BOUNDARY_EXEMPT_ROLES and path.parent == BOOTSTRAP:
                continue
            assert "permissions_boundary" in body, f"{path.name}: role {m.group(1)}"


# --- T2-4: deploy workflow permissions (apply_deploy.tf) ------------------------------------------


def _by_sid(document: str) -> dict[str, Statement]:
    return {s.sid: s for s in _statements() if s.document == document}


def test_apply_role_package_access_is_limited_to_the_lambda_prefix_without_delete() -> None:
    st = _by_sid("apply_deploy")
    for sid in ("UploadLambdaPackages", "ReadLambdaPackages"):
        (resource,) = st[sid].resources
        assert resource.startswith("arn:UNKNOWN:s3:::migrateiq-dev-artifacts-"), resource
        assert resource.endswith("/lambda/*"), resource
        assert "*" not in resource[: -len("/lambda/*")], "the bucket name is exact"
    assert st["UploadLambdaPackages"].actions == ["s3:PutObject"]
    assert set(st["ReadLambdaPackages"].actions) == {"s3:GetObject", "s3:GetObjectVersion"}
    actions = {a for s in st.values() for a in s.actions}
    assert "s3:DeleteObjectVersion" not in actions
    assert not {
        a
        for a in actions
        if a.startswith("s3:Put") and a not in {"s3:PutObject", "s3:PutBucketCORS"}
    }
    # Delete is only for the web bucket, never the artifact bucket.
    for s in st.values():
        if "s3:DeleteObject" in s.actions:
            assert all("-web-" in r for r in s.resources), s.sid


def test_apply_role_cannot_reach_state_or_log_buckets_through_deploy_policy() -> None:
    for s in _by_sid("apply_deploy").values():
        for r in s.resources:
            assert "tfstate" not in r and "-logs-" not in r, (s.sid, r)
            if r.startswith("arn:aws:s3:::"):
                assert r.startswith("arn:aws:s3:::migrateiq-dev-"), (s.sid, r)


def test_deploy_key_use_is_through_s3_and_tag_scoped() -> None:
    s = _by_sid("apply_deploy")["UseDevKeysThroughS3"]
    assert "kms:ViaService" in s.raw and "s3.${local.region}.amazonaws.com" in s.raw
    assert "aws:ResourceTag/Project" in s.raw and "aws:ResourceTag/Environment" in s.raw
    assert not {a for a in s.actions if a.startswith(("kms:Create", "kms:Put", "kms:Schedule"))}


def test_event_source_mappings_are_limited_to_dev_functions_and_tags() -> None:
    st = _by_sid("apply_deploy")
    create = st["CreateDevEventSourceMapping"]
    assert "lambda:FunctionArn" in create.raw and "local.dev_function_arn" in create.raw
    assert "aws:RequestTag/Project" in create.raw
    assert "aws:ResourceTag/Project" in st["ManageTaggedEventSourceMappings"].raw
    assert "lambda:ListEventSourceMappings" in st["ListEventSourceMappings"].actions


def test_concurrency_usage_plans_and_logging_stay_scoped() -> None:
    st = _by_sid("apply_deploy")
    assert all(
        r.endswith(f":function:{PREFIX}-dev-*")
        for r in st["ManageDevFunctionConcurrency"].resources
    )
    for sid in ("ManageUsagePlansInDevAccount",):
        for r in st[sid].resources:
            assert r.endswith(("::/usageplans", "::/usageplans/*")), r
    for r in st["EncryptDevLogGroups"].resources:
        assert PREFIX + "-dev-" in r
    for r in st["ManageDevWebAclLogging"].resources:
        assert "webacl/" + PREFIX + "-dev-" in r
    # Account-wide log delivery actions are deliberately not granted.
    actions = {a for s in st.values() for a in s.actions}
    assert not {"logs:PutResourcePolicy", "logs:CreateLogDelivery"} & actions


def test_plan_deploy_policy_is_read_only_and_has_no_object_access() -> None:
    for s in _by_sid("plan_deploy_read").values():
        for a in s.actions:
            _, _, name = a.partition(":")
            assert name.startswith(("Get", "List", "GET", "Describe")), (s.sid, a)
        assert not any(a.startswith(("s3:", "kms:", "cloudfront:")) for a in s.actions)


def test_log_and_alarm_actions_for_metric_filters_are_already_granted() -> None:
    """T2-6 relies on these; they must stay on dev log groups and alarms only."""
    allows = _allows()
    for action in ("logs:PutMetricFilter", "logs:DeleteMetricFilter", "logs:DescribeMetricFilters"):
        hits = [s for s in allows if action in s.actions]
        assert hits, action
        for s in hits:
            assert all(PREFIX + "-dev-" in r for r in s.resources), (s.sid, s.resources)
    alarms = [s for s in allows if "cloudwatch:DescribeAlarms" in s.actions]
    assert alarms and all("alarm:" + PREFIX + "-dev-*" in r for s in alarms for r in s.resources)


def test_tag_resource_on_id_scoped_resources_cannot_retag_foreign_resources() -> None:
    """A TagResource statement on a resource with a random ID must check the resource's tags too.

    Without it the role could add the project tags to a resource that belongs to someone else and
    so bring it into scope of the tag-scoped Manage* statements.
    """
    checked = 0
    for s in _allows():
        if not any(a.endswith(":TagResource") for a in s.actions) or "principals" in s.raw:
            continue  # Key policies (resource-based) are not pipeline role policies.
        if s.resources != ["*"] and all(PREFIX in r for r in s.resources):
            continue  # Named after the project: scoped by name.
        checked += 1
        assert "aws:ResourceTag/Project" in s.raw, f"{s.document}/{s.sid}: no Project tag check"
        assert "aws:ResourceTag/Environment" in s.raw or '"Null"' in s.raw, (
            f"{s.document}/{s.sid}: no Environment tag check"
        )
    assert checked >= 5, "the scan found too few tag statements to be trusted"


def test_deploy_object_arns_name_the_bucket_exactly() -> None:
    text = (BOOTSTRAP / "apply_deploy.tf").read_text(encoding="utf-8")
    assert "-artifacts-${local.account_id}-${local.region}/lambda/*" in text
    assert "-web-${local.account_id}-${local.region}/*" in text


def test_user_pool_domain_actions_are_tag_scoped_and_describe_is_read_only() -> None:
    st = _by_sid("apply_deploy")
    manage = st["ManageTaggedUserPoolDomains"]
    assert set(manage.actions) == {
        "cognito-idp:CreateUserPoolDomain",
        "cognito-idp:DeleteUserPoolDomain",
        "cognito-idp:UpdateUserPoolDomain",
    }
    assert "aws:ResourceTag/Project" in manage.raw and "aws:ResourceTag/Environment" in manage.raw
    assert all(":userpool/" in r for r in manage.resources)
    assert st["DescribeUserPoolDomains"].actions == ["cognito-idp:DescribeUserPoolDomain"]
    plan = _by_sid("plan_deploy_read")["DescribeUserPoolDomains"]
    assert plan.actions == ["cognito-idp:DescribeUserPoolDomain"]


def _assert_dev_pool_tags(s: Statement) -> None:
    """The statement matches only pools that carry this project's tag and Environment=dev."""
    raw = re.sub(r"\s+", " ", s.raw)
    for key, value in (("Project", "[var.project_prefix]"), ("Environment", '["dev"]')):
        condition = f'test = "StringEquals" variable = "aws:ResourceTag/{key}" values = {value}'
        assert condition in raw, f"{s.document}/{s.sid}: no exact {key} tag condition"


def test_login_branding_actions_are_scoped_to_tagged_pools_and_plan_only_reads() -> None:
    reads = {
        "cognito-idp:DescribeManagedLoginBranding",
        "cognito-idp:DescribeManagedLoginBrandingByClient",
    }
    writes = {
        "cognito-idp:CreateManagedLoginBranding",
        "cognito-idp:DeleteManagedLoginBranding",
        "cognito-idp:UpdateManagedLoginBranding",
    }
    granted: dict[str, set[str]] = {}
    for s in _allows():
        branding = {a for a in s.actions if "ManagedLoginBranding" in a}
        if not branding:
            continue
        granted.setdefault(s.document, set()).update(branding)
        assert all(":userpool/" in r for r in s.resources), f"{s.document}/{s.sid}"
        _assert_dev_pool_tags(s)
    assert granted == {"apply_auth": reads | writes, "plan_dev_read": reads}
    # The provider lists the pool's clients whenever it reads a style.
    listing = [s for s in _allows() if "cognito-idp:ListUserPoolClients" in s.actions]
    assert {s.document for s in listing} == {"apply_auth", "plan_dev_read"}
    for s in listing:
        assert all(":userpool/" in r for r in s.resources)
        _assert_dev_pool_tags(s)


def test_uploads_bucket_cors_is_write_scoped_to_that_one_bucket() -> None:
    st = _by_sid("apply_deploy")["ManageUploadsBucketCors"]
    assert st.actions == ["s3:PutBucketCORS"]
    (resource,) = st.resources
    assert "-uploads-ACCT-" in resource.replace("UNKNOWN", "").replace(
        "-uploads--", "-uploads-ACCT-"
    )
    assert "*" not in resource
    text = (BOOTSTRAP / "apply_deploy.tf").read_text(encoding="utf-8")
    assert "-uploads-${local.account_id}-${local.region}" in text
    # Reading CORS was already allowed on dev buckets for both roles.
    for path in ("apply_modules.tf", "github_oidc.tf"):
        assert "s3:GetBucketCORS" in (BOOTSTRAP / path).read_text(encoding="utf-8")


def test_the_boundary_has_no_cognito_or_s3_bucket_configuration_actions() -> None:
    actions = {a for s in _allows() if s.document == "boundary" for a in s.actions}
    assert not any(a.startswith("cognito-idp:") for a in actions)
    assert not {a for a in actions if a.startswith("s3:") and "Bucket" in a} - {
        "s3:GetBucketNotification",
        "s3:PutBucketNotification",  # GuardDuty scan role only, by PrincipalArn.
        "s3:ListBucket",
    }


# --- WAF managed rule group references ------------------------------------------------------------

# AWS evaluates a managed rule group reference in CreateWebACL and UpdateWebACL against a
# managedruleset ARN in the caller's own account whose name and id are both literally "*". The
# first dev deploy was denied on exactly these resources (account number replaced):
#   arn:aws:wafv2:ap-south-1:<ACCOUNT>:regional/managedruleset/*/*
#   arn:aws:wafv2:us-east-1:<ACCOUNT>:global/managedruleset/*/*
# A pattern with a "*" account or a name prefix such as AWSManagedRules* never matches them.
MANAGED_RULE_SET_ARNS = {
    "waf_managed_rule_set_arn": (
        "${local.arn_base}:wafv2:${local.region}:${local.account_id}:regional/managedruleset/*/*"
    ),
    "waf_global_managed_rule_set_arn": (
        "${local.arn_base}:wafv2:${local.edge_region}:${local.account_id}:global/managedruleset/*/*"
    ),
}


def test_managed_rule_set_arns_use_the_form_aws_evaluates() -> None:
    known = _locals()
    for name, expected in MANAGED_RULE_SET_ARNS.items():
        assert known[name] == expected, name
    assert known["edge_region"] == "us-east-1"
    # No wafv2 ARN in the stack has a wildcard account segment. local.arn_base is
    # "arn:<partition>", so the account is the fourth colon-separated part here.
    for name, value in known.items():
        if ":wafv2:" in value:
            assert value.split(":")[3] == "${local.account_id}", name


def test_managed_rule_set_statements_allow_only_web_acl_create_and_update() -> None:
    expected = {
        ("apply_api", "ReferenceAwsManagedRuleSets"): "waf_managed_rule_set_arn",
        ("apply_edge", "ReferenceGlobalAwsManagedRuleSets"): "waf_global_managed_rule_set_arn",
    }
    found = {}
    for s in _statements():
        if "managedruleset" in " ".join(s.resources) or "managed_rule_set_arn" in s.raw:
            found[(s.document, s.sid)] = s
    assert set(found) == set(expected)
    for key, local_name in expected.items():
        s = found[key]
        assert s.effect == "Allow"
        assert s.actions == ["wafv2:CreateWebACL", "wafv2:UpdateWebACL"]
        assert re.search(rf"resources\s*=\s*\[local\.{local_name}\]", s.raw), key


def test_tagged_web_acl_creates_keep_their_tag_conditions() -> None:
    for document, sid in (
        ("apply_api", "CreateTaggedDevWebAcl"),
        ("apply_edge", "CreateTaggedDevGlobalWebAcl"),
    ):
        s = _by_sid(document)[sid]
        assert s.actions == ["wafv2:CreateWebACL"]
        assert all("/webacl/migrateiq-dev-*/*" in r for r in s.resources)
        assert "aws:RequestTag/Project" in s.raw and "aws:RequestTag/Environment" in s.raw


def test_web_acl_association_covers_the_acl_and_the_api_stage_only() -> None:
    st = _by_sid("apply_api")
    assoc = st["AssociateDevWebAclsWithApiStages"]
    assert assoc.effect == "Allow"
    assert assoc.actions == ["wafv2:AssociateWebACL", "wafv2:DisassociateWebACL"]
    assert re.search(
        r"resources\s*=\s*\[local\.dev_web_acl_arn,\s*local\.rest_api_stage_arn\]", assoc.raw
    )
    assert _locals()["rest_api_stage_arn"] == (
        "${local.arn_base}:apigateway:${local.region}::/restapis/*/stages/*"
    )
    # No other statement grants the association actions, and SetWebACL stays on the stage only.
    for s in _allows():
        if s.sid != assoc.sid:
            assert not {"wafv2:AssociateWebACL", "wafv2:DisassociateWebACL"} & set(s.actions)
    set_acl = st["AttachWebAclToApiStage"]
    assert set_acl.actions == ["apigateway:SetWebACL"]
    assert re.search(r"resources\s*=\s*\[local\.rest_api_stage_arn\]", set_acl.raw)
    # The remaining web ACL actions stay on the dev web ACL ARN.
    assert re.search(r"resources\s*=\s*\[local\.dev_web_acl_arn\]", st["ManageDevWebAcls"].raw)


def test_cognito_may_be_granted_invoke_on_the_pre_token_function_only() -> None:
    """AddPermission for a non-API-Gateway principal must stay pinned to one function."""
    text = (BOOTSTRAP / "apply_modules.tf").read_text()
    index = text.index('sid       = "AllowCognitoToInvokePreTokenFunction"')
    block = text[index : text.index("\n  }\n", text.index("condition {", index))]
    assert 'actions   = ["lambda:AddPermission", "lambda:RemovePermission"]' in block
    assert 'function:${local.dev_prefix}-pre-token"]' in block
    assert 'values   = ["cognito-idp.amazonaws.com"]' in block
    assert "dev_function_arn" not in block
    assert text.count("cognito-idp.amazonaws.com") == 1


def test_boundary_allows_object_deletion_only_on_the_assessment_prefixes() -> None:
    boundary = [s for s in _allows() if s.document == "boundary"]
    deleting = [s for s in boundary if any(a.startswith("s3:Delete") for a in s.actions)]
    assert [s.sid for s in deleting] == ["DeleteAssessmentObjects"]
    (stmt,) = deleting
    assert stmt.actions == ["s3:DeleteObject"]
    # Data-source parts (partition, account, region) resolve to UNKNOWN here.
    assert sorted(r.split(":::", 1)[1] for r in stmt.resources) == [
        f"{PREFIX}-dev-reports-UNKNOWN-UNKNOWN/results/*",
        f"{PREFIX}-dev-uploads-UNKNOWN-UNKNOWN/incoming/*",
    ]
    assert not any("DeleteObjectVersion" in a or a == "s3:*" for s in boundary for a in s.actions)


def test_tagged_dev_keys_can_lose_their_alias_and_the_state_key_stays_protected() -> None:
    (stmt,) = [s for s in _allows() if s.sid == "ManageTaggedKeys"]
    assert {"kms:CreateAlias", "kms:DeleteAlias", "kms:UpdateAlias"} <= set(stmt.actions)
    assert "aws:ResourceTag/Project" in stmt.raw and "aws:ResourceTag/Environment" in stmt.raw
    (deny,) = [s for s in _statements() if s.sid == "DenyStateKeyManagement"]
    assert deny.effect == "Deny"
    assert {"kms:DeleteAlias", "kms:ScheduleKeyDeletion", "kms:PutKeyPolicy"} <= set(deny.actions)
    assert "aws_kms_alias.state.arn" in deny.raw and "aws_kms_key.state.arn" in deny.raw


# --- Managed policy sizes -------------------------------------------------------------------------

# IAM counts a managed policy without whitespace and refuses more than this.
MANAGED_POLICY_LIMIT = 6144
# Values that the text scan cannot read. The account is a placeholder of the right length.
_ACCOUNT = "0" * 12
_STATE_BUCKET = f"arn:aws:s3:::{PREFIX}-tfstate-{_ACCOUNT}-ap-south-1"
_KNOWN_REFERENCES = {
    "var.project_prefix": PREFIX,
    "var.aws_region": "ap-south-1",
    "local.partition": "aws",
    "local.account_id": _ACCOUNT,
    "aws_s3_bucket.state.arn": _STATE_BUCKET,
    "aws_s3_bucket.logs.arn": _STATE_BUCKET.replace("-tfstate-", "-tfstate-logs-"),
    "aws_kms_alias.state.name": f"alias/{PREFIX}-tfstate",
}


def _bootstrap_code() -> str:
    lines: list[str] = []
    for path in sorted(BOOTSTRAP.glob("*.tf")):
        lines += [_strip_comment(line) for line in path.read_text(encoding="utf-8").splitlines()]
    return "\n".join(lines)


def _values(expr: str, code: str) -> list[str]:
    """Every string of a Terraform list or string expression, with its references filled in.

    A reference that is not known raises, so a size can never be too small without notice.
    """

    def reference(name: str) -> list[str]:
        if name in _KNOWN_REFERENCES:
            return [_KNOWN_REFERENCES[name]]
        assert name.startswith("local."), f"unknown reference {name}"
        definition = re.search(
            rf"^  {name.removeprefix('local.')}\s*=\s*(\[.*?^  \]|.*?$)", code, re.M | re.S
        )
        assert definition, f"unknown reference {name}"
        return _values(definition.group(1), code)

    out: list[str] = []
    for quoted, name in re.findall(r'"([^"]*)"|((?:local|var|aws_\w+)\.[\w.]+)', expr):
        if name:
            out += reference(name)
        else:
            out.append(re.sub(r"\$\{([\w.]+)\}", lambda m: reference(m.group(1))[0], quoted))
    return out


def _rendered(document: str) -> dict[str, object]:
    """The policy JSON as the AWS provider writes it: a list of one value becomes a string."""

    def compact(values: list[str]) -> object:
        return values[0] if len(values) == 1 else values

    code = _bootstrap_code()
    statements = []
    for s in _by_sid(document).values():
        raw = "\n".join(_strip_comment(line) for line in s.raw.splitlines())
        rendered: dict[str, object] = {
            "Sid": s.sid,
            "Effect": s.effect,
            "Action": compact(_values(_attr(raw, "actions"), code)),
            "Resource": compact(_values(_attr(raw, "resources"), code)),
        }
        condition: dict[str, dict[str, object]] = {}
        for block in re.findall(r"condition \{(.*?)\n    \}", raw, re.DOTALL):
            test, variable = (
                re.search(rf'{key}\s*=\s*"([^"]+)"', block)[1]  # type: ignore[index]
                for key in ("test", "variable")
            )
            condition.setdefault(test, {})[variable] = compact(
                _values(block[block.index("values") :], code)
            )
        if condition:
            rendered["Condition"] = condition
        statements.append(rendered)
    return {"Version": "2012-10-17", "Statement": statements}


def _size(document: str) -> int:
    return len(json.dumps(_rendered(document), separators=(",", ":")))


def test_every_managed_policy_fits_the_aws_size_limit() -> None:
    documents = re.findall(
        r'resource "aws_iam_policy" "\w+" \{.*?data\.aws_iam_policy_document\.(\w+)\.json',
        _bootstrap_code(),
        re.DOTALL,
    )
    assert {"boundary", "apply_api", "apply_deploy", "apply_edge"} <= set(documents)
    sizes = {document: _size(document) for document in documents}
    assert not {d: n for d, n in sizes.items() if n > MANAGED_POLICY_LIMIT}, sizes


# --- Stage 4: the account reader role (account_reader_role.tf) ------------------------------------

READER_ROLE = f"{PREFIX}-account-reader-dev"
READER_ROLE_ARN = f"arn:aws:iam::{_ACCOUNT}:role/{READER_ROLE}"
CUSTOMER_ROLES = "arn:aws:iam::*:role/MigrateIQReadOnly"
OWN_ACCOUNT_ROLES = f"arn:aws:iam::{_ACCOUNT}:role/*"


def _rendered_by_sid(document: str) -> dict[str, dict[str, object]]:
    statements = _rendered(document)["Statement"]
    assert isinstance(statements, list)
    return {s["Sid"]: {k: v for k, v in s.items() if k != "Sid"} for s in statements}


def _as_list(value: object) -> list[str]:
    return value if isinstance(value, list) else [str(value)]


def _arn(service: str, rest: str) -> str:
    return f"arn:aws:{service}:ap-south-1:{_ACCOUNT}:{rest}"


def _key_use(actions: object, alias: str, service: str) -> dict[str, object]:
    return {
        "Effect": "Allow",
        "Action": actions,
        "Resource": _arn("kms", "key/*"),
        "Condition": {
            "ForAnyValue:StringEquals": {"kms:ResourceAliases": f"alias/{PREFIX}-dev-{alias}"},
            "StringEquals": {"kms:ViaService": f"{service}.ap-south-1.amazonaws.com"},
        },
    }


def test_the_account_reader_policy_is_exactly_this() -> None:
    assert _rendered_by_sid("account_reader") == {
        "SignInToCustomerRole": {
            "Effect": "Allow",
            "Action": "sts:AssumeRole",
            "Resource": CUSTOMER_ROLES,
            # Without "IfExists": a request that names no function is refused.
            "Condition": {
                "ArnEquals": {
                    "lambda:SourceFunctionArn": [
                        _arn("lambda", f"function:{PREFIX}-dev-account-reader"),
                        _arn("lambda", f"function:{PREFIX}-dev-connection-test"),
                    ]
                }
            },
        },
        "DenyRolesOfOwnAccount": {
            "Effect": "Deny",
            "Action": "sts:AssumeRole",
            "Resource": OWN_ACCOUNT_ROLES,
        },
        "ReadAndUpdateItems": {
            "Effect": "Allow",
            "Action": ["dynamodb:GetItem", "dynamodb:UpdateItem"],
            "Resource": _arn("dynamodb", f"table/{PREFIX}-dev-app"),
            "Condition": {"ForAllValues:StringLike": {"dynamodb:LeadingKeys": "TENANT#*"}},
        },
        "ConsumeOwnQueues": {
            "Effect": "Allow",
            "Action": ["sqs:DeleteMessage", "sqs:GetQueueAttributes", "sqs:ReceiveMessage"],
            "Resource": [
                _arn("sqs", f"{PREFIX}-dev-account-reads"),
                _arn("sqs", f"{PREFIX}-dev-connection-tests"),
            ],
        },
        "WriteInventoryToIncoming": {
            "Effect": "Allow",
            "Action": "s3:PutObject",
            "Resource": f"arn:aws:s3:::{PREFIX}-dev-uploads-{_ACCOUNT}-ap-south-1/incoming/*",
        },
        "UseTableKeyThroughDynamoDb": _key_use(
            ["kms:Decrypt", "kms:DescribeKey", "kms:GenerateDataKey"], "db", "dynamodb"
        ),
        "UseUploadsKeyThroughS3": _key_use("kms:GenerateDataKey", "data", "s3"),
        "UseQueueKeyThroughSqs": _key_use("kms:Decrypt", "queue", "sqs"),
        "WriteOwnLogs": {
            "Effect": "Allow",
            "Action": ["logs:CreateLogStream", "logs:PutLogEvents"],
            "Resource": [
                _arn("logs", f"log-group:/aws/lambda/{PREFIX}-dev-account-reader:*"),
                _arn("logs", f"log-group:/aws/lambda/{PREFIX}-dev-connection-test:*"),
            ],
        },
        "WriteXRayTraces": {
            "Effect": "Allow",
            "Action": ["xray:PutTelemetryRecords", "xray:PutTraceSegments"],
            "Resource": "*",
        },
    }


def test_the_names_the_reader_policy_uses_are_those_of_the_modules() -> None:
    modules = {
        "data": ['name         = "${var.name_prefix}-app"', '"alias/${var.name_prefix}-db"'],
        "storage": [
            'bucket = "${var.name_prefix}-${each.key}-${local.account_id}-${local.region}"',
            '"alias/${var.name_prefix}-data"',
        ],
        "api": ['"alias/${var.name_prefix}-queue"'],
    }
    for module, names in modules.items():
        text = "\n".join(p.read_text("utf-8") for p in (INFRA / "modules" / module).glob("*.tf"))
        for name in names:
            assert name in text, f"{module}: {name}"
    # The functions that may sign in to customers are exactly the two that have the role.
    reader = (INFRA / "modules" / "api" / "reader.tf").read_text("utf-8")
    functions = reader[reader.index("account_functions = {") : reader.index("account_queues = {")]
    assert re.findall(r"^    (\w+) = \{", functions, re.M) == ["account_reader", "connection_test"]
    assert '"${var.name_prefix}-${replace(key, "_", "-")}"' in functions


def _reader_role_block() -> str:
    code = _bootstrap_code()
    start = re.search(r'resource "aws_iam_role" "account_reader" \{', code)
    assert start, "the account reader role is missing"
    return re.sub(r"[ \t]+", " ", code[start.end() : _block_end(code, start.end() - 1)])


def test_the_account_reader_role_is_bounded_kept_and_outside_the_pipeline_names() -> None:
    block = _reader_role_block()
    assert "name = local.account_reader_role_name\n" in block
    assert _values("local.account_reader_role_name", _bootstrap_code()) == [READER_ROLE]
    assert _values("local.account_reader_role_arn", _bootstrap_code()) == [READER_ROLE_ARN]
    assert not fnmatch.fnmatchcase(READER_ROLE, f"{PREFIX}-dev-*")
    assert "permissions_boundary = aws_iam_policy.boundary.arn\n" in block
    assert "assume_role_policy = data.aws_iam_policy_document.account_reader_trust.json\n" in block
    assert "max_session_duration = 3600\n" in block
    assert re.search(r"lifecycle \{\s*prevent_destroy = true\s*\}", block)


def test_the_account_reader_role_has_one_inline_policy_and_nothing_attached() -> None:
    code = _bootstrap_code()
    uses = re.findall(
        r'resource "(aws_iam_\w+)" "(\w+)" \{[^}]*?aws_iam_role\.account_reader\b', code
    )
    assert uses == [("aws_iam_role_policy", "account_reader")]
    assert re.search(r"policy\s*=\s*data\.aws_iam_policy_document\.account_reader\.json", code)
    # Nor by name: the name is only in its definition, in the ARN and in the role itself.
    assert len(re.findall(r"\baccount_reader_role_name\b", code)) == 3
    assert code.count("-account-reader-dev") == 1


def test_only_lambda_in_this_account_can_assume_the_account_reader_role() -> None:
    (trust,) = [s for s in _statements() if s.document == "account_reader_trust"]
    raw = re.sub(r"\s+", " ", "\n".join(_strip_comment(line) for line in trust.raw.splitlines()))
    assert trust.effect == "Allow"
    assert trust.actions == ["sts:AssumeRole"]
    assert raw.count("principals {") == 1
    assert 'type = "Service" identifiers = ["lambda.amazonaws.com"] }' in raw
    assert 'test = "StringEquals" variable = "aws:SourceAccount" values = [local.account_id]' in raw


def test_the_boundary_allows_every_right_of_the_account_reader() -> None:
    """A right that the boundary does not hold would be denied only at runtime."""
    ceiling = [
        s
        for s in _rendered_by_sid("boundary").values()
        if s["Effect"] == "Allow" and "scan-dev" not in json.dumps(s.get("Condition", ""))
    ]
    for sid, statement in _rendered_by_sid("account_reader").items():
        if statement["Effect"] == "Deny":
            continue
        for action in _as_list(statement["Action"]):
            for resource in _as_list(statement["Resource"]):
                assert any(
                    action in _as_list(s["Action"])
                    and any(fnmatch.fnmatchcase(resource, r) for r in _as_list(s["Resource"]))
                    for s in ceiling
                ), f"{sid}: the boundary does not allow {action} on {resource}"
    # Conditions are not compared above. The keys are the case where one could shut the role out.
    keys = _rendered_by_sid("boundary")["UseProjectKeys"]
    assert f"alias/{PREFIX}-*" in json.dumps(keys["Condition"])


def test_the_boundary_lets_only_the_account_reader_sign_in_and_only_to_customers() -> None:
    sts = {
        sid: s
        for sid, s in _rendered_by_sid("boundary").items()
        if any(a.startswith(("sts:", "*")) for a in _as_list(s["Action"]))
    }
    assert sts == {
        "AccountReaderSignsInToCustomers": {
            "Effect": "Allow",
            "Action": "sts:AssumeRole",
            "Resource": CUSTOMER_ROLES,
            "Condition": {"ArnEquals": {"aws:PrincipalArn": READER_ROLE_ARN}},
        },
        "DenyRolesOfOwnAccount": {
            "Effect": "Deny",
            "Action": "sts:AssumeRole",
            "Resource": OWN_ACCOUNT_ROLES,
        },
    }


def test_the_apply_role_can_only_pass_the_account_reader_role_and_only_to_lambda() -> None:
    passing, reaching = {}, set()
    for s in _allows():
        if not s.document.startswith("apply") or s.document.endswith("_trust"):
            continue
        iam = [a for a in s.actions if a.startswith("iam:")]
        if "iam:PassRole" in iam:
            passing[s.sid] = _rendered_by_sid(s.document)[s.sid]
        for resource in s.resources:
            role = resource.rsplit(":role/", 1)[-1]
            if iam and (resource == "*" or fnmatch.fnmatchcase(READER_ROLE, role)):
                reaching |= {(s.sid, a) for a in iam}
    assert set(passing) == {
        "PassAccountReaderRoleToLambda",
        "PassDevRolesToLambdaAndApiGateway",
        "PassScanRoleToGuardDuty",
    }
    assert passing["PassAccountReaderRoleToLambda"] == {
        "Effect": "Allow",
        "Action": "iam:PassRole",
        "Resource": READER_ROLE_ARN,
        "Condition": {"StringEquals": {"iam:PassedToService": "lambda.amazonaws.com"}},
    }
    # Nothing else reaches this role: the pipeline cannot change, tag or delete it.
    assert reaching == {("PassAccountReaderRoleToLambda", "iam:PassRole")}


def test_the_account_reader_role_arn_is_an_output() -> None:
    outputs = (BOOTSTRAP / "outputs.tf").read_text(encoding="utf-8")
    assert re.search(
        r'output "account_reader_role_arn" \{[^}]*value\s*=\s*aws_iam_role\.account_reader\.arn\n',
        outputs,
    )
