"""Static rules for the request-facing code.

Handlers and services must never read a tenant or user identity from the request body, query
string, path or headers: the tenant comes only from common.auth. The checks are on exact string
literals and on how `event` is used, not on substrings, and the checker is itself tested on
violating snippets so that it cannot quietly stop working.
"""

from __future__ import annotations

import ast
import re
import textwrap
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src" / "migrateiq"
HANDLERS = [p for p in sorted((SRC / "handlers").glob("*.py")) if p.name != "__init__.py"]
SERVICES = [p for p in sorted((SRC / "services").glob("*.py")) if p.name != "__init__.py"]
HTTP_MODULE = SRC / "common" / "http.py"

FORBIDDEN_IDENTITY_LITERALS = {
    "tenant_id",
    "custom:tenant_id",
    "sub",
    "username",
    "user_id",
    "cognito:username",
}
# Request parts handlers and services have no business reading. "body" and "pathParameters" are
# allowed, and only through common.http.
FORBIDDEN_REQUEST_LITERALS = {
    "requestContext",
    "queryStringParameters",
    "multiValueQueryStringParameters",
    "multiValueHeaders",
    "headers",
    "authorizer",
    "claims",
}
FORBIDDEN_DIRECT_IMPORTS = {"boto3", "botocore"}
# Handlers for non-API events (an SQS event source mapping) have no authorizer claims. They are
# listed by name, not by pattern, so a new handler cannot opt out by accident. Every one of them
# must read its records and tenant only through common.queue_message, which validates the tenant
# with the same rules as the JWT claim; all the other handler rules above still apply to them.
QUEUE_HANDLERS = {"account_reader.py", "assessment_worker.py"}
# Cognito trigger handlers run inside sign-in, before any token exists, so there are no authorizer
# claims to read: they produce the claim instead. Listed by name for the same reason. They read the
# trigger event only through common.cognito_trigger (which validates it and the tenant with the
# common.auth rules) and every other handler rule above still applies to them.
TRIGGER_HANDLERS = {"pre_token_generation.py"}
NON_API_HANDLERS = QUEUE_HANDLERS | TRIGGER_HANDLERS


def _docstring_ids(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            first = node.body[0] if node.body else None
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                ids.add(id(first.value))
    return ids


def _import_problems(node: ast.AST, kind: str) -> list[str]:
    if isinstance(node, ast.Import) and kind in {"handler", "service"}:
        return [
            f"line {node.lineno}: imports {alias.name}"
            for alias in node.names
            if alias.name.split(".")[0] in FORBIDDEN_DIRECT_IMPORTS
        ]
    if isinstance(node, ast.ImportFrom) and node.module:
        root = node.module.split(".")[0]
        if kind == "handler" and root in FORBIDDEN_DIRECT_IMPORTS:
            return [f"line {node.lineno}: imports from {node.module}"]
        only_exceptions = node.module == "botocore.exceptions"
        if kind == "service" and root in FORBIDDEN_DIRECT_IMPORTS and not only_exceptions:
            return [f"line {node.lineno}: imports from {node.module}"]
    return []


def _event_problems(tree: ast.AST) -> list[str]:
    parents: dict[int, ast.AST] = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[id(child)] = parent
    problems: list[str] = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Name) and node.id == "event"):
            continue
        parent = parents.get(id(node))
        passed_to_a_call = isinstance(parent, ast.Call) and node in parent.args
        if not passed_to_a_call:
            problems.append(f"line {node.lineno}: event used other than as a call argument")
            continue
        target = parent.func if isinstance(parent, ast.Call) else None
        on_logger = (
            isinstance(target, ast.Attribute)
            and isinstance(target.value, ast.Name)
            and target.value.id == "logger"
        )
        if on_logger:
            problems.append(f"line {node.lineno}: event passed to the logger")
    return problems


def find_violations(source: str, *, kind: str) -> list[str]:
    """kind is "handler", "service" or "http" (common/http.py)."""
    tree = ast.parse(source)
    docstrings = _docstring_ids(tree)
    problems: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if id(node) in docstrings:
                continue
            text = node.value
            if text.casefold() in FORBIDDEN_IDENTITY_LITERALS:
                problems.append(f"line {node.lineno}: identity literal {text!r}")
            forbidden_requests = FORBIDDEN_REQUEST_LITERALS
            if kind == "http":
                forbidden_requests = forbidden_requests - {"headers"}  # response headers
            if text in forbidden_requests:
                problems.append(f"line {node.lineno}: request literal {text!r}")
        problems.extend(_import_problems(node, kind))
    if kind == "handler":
        problems.extend(_event_problems(tree))
    return problems


@pytest.mark.parametrize("path", HANDLERS, ids=lambda p: p.name)
def test_handlers_obey_the_rules(path: Path) -> None:
    assert find_violations(path.read_text(encoding="utf-8"), kind="handler") == []


@pytest.mark.parametrize("path", SERVICES, ids=lambda p: p.name)
def test_services_obey_the_rules(path: Path) -> None:
    assert find_violations(path.read_text(encoding="utf-8"), kind="service") == []


def test_http_module_obeys_the_rules() -> None:
    assert find_violations(HTTP_MODULE.read_text(encoding="utf-8"), kind="http") == []


def test_the_expected_handlers_exist_and_expose_a_handler_function() -> None:
    assert {p.name for p in HANDLERS} >= {
        "upload_url.py",
        "assessment_start.py",
        "assessment_get.py",
        "assessment_list.py",
        "assessment_worker.py",
        "report_url.py",
        "assessment_delete.py",
        "connections.py",
    }
    for name in (
        "upload_url",
        "assessment_start",
        "assessment_get",
        "assessment_list",
        "assessment_worker",
        "report_url",
        "assessment_delete",
        "connections",
    ):
        tree = ast.parse((SRC / "handlers" / f"{name}.py").read_text(encoding="utf-8"))
        functions = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
        assert "handler" in functions
        assert [a.arg for a in functions["handler"].args.args] == ["event", "context"]


@pytest.mark.parametrize(
    "path", [p for p in HANDLERS if p.name not in NON_API_HANDLERS], ids=lambda p: p.name
)
def test_every_handler_takes_the_tenant_from_common_auth(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    assert "from migrateiq.common.auth import get_tenant_context" in text
    assert "get_tenant_context(event)" in text


def trigger_handler_problems(source: str) -> list[str]:
    """AST check: calls add_tenant_claim; never uses get_tenant_context or the body helpers."""
    tree = ast.parse(source)
    called: set[str] = set()
    problems: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            called.add(func.id if isinstance(func, ast.Name) else getattr(func, "attr", ""))
        if isinstance(node, ast.Name | ast.Attribute):
            ident = node.id if isinstance(node, ast.Name) else node.attr
            if ident in {"get_tenant_context", "parse_json_body", "path_parameter"}:
                problems.append(f"line {node.lineno}: uses {ident}")
    if "add_tenant_claim" not in called:
        problems.append("no call to add_tenant_claim")
    return problems


@pytest.mark.parametrize(
    "path", [p for p in HANDLERS if p.name in TRIGGER_HANDLERS], ids=lambda p: p.name
)
def test_trigger_handlers_delegate_to_the_trigger_module(path: Path) -> None:
    assert trigger_handler_problems(path.read_text(encoding="utf-8")) == []


def test_the_trigger_handler_checker_fails_on_bad_snippets() -> None:
    assert trigger_handler_problems("def handler(event, context):\n    return event\n")
    assert trigger_handler_problems(
        "def handler(event, context):\n    add_tenant_claim(event)\n"
        "    return get_tenant_context(event)\n"
    )


def test_the_trigger_handler_list_names_only_files_that_exist() -> None:
    assert {p.name for p in HANDLERS} >= TRIGGER_HANDLERS


def queue_handler_problems(source: str) -> list[str]:
    """AST check: a Call to decode_message and sqs_records, and no use of get_tenant_context."""
    tree = ast.parse(source)
    called: set[str] = set()
    problems: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
            called.add(name)
        if isinstance(node, ast.ImportFrom | ast.Import) and any(
            alias.name == "get_tenant_context" for alias in node.names
        ):
            problems.append(f"line {node.lineno}: imports get_tenant_context")
        if isinstance(node, ast.Name | ast.Attribute):
            ident = node.id if isinstance(node, ast.Name) else node.attr
            if ident == "get_tenant_context":
                problems.append(f"line {node.lineno}: uses get_tenant_context")
        if isinstance(node, ast.Import) and any(a.name.split(".")[0] == "json" for a in node.names):
            problems.append(f"line {node.lineno}: imports json")
    for required in ("decode_message", "sqs_records"):
        if required not in called:
            problems.append(f"no call to {required}")
    return problems


@pytest.mark.parametrize(
    "path", [p for p in HANDLERS if p.name in QUEUE_HANDLERS], ids=lambda p: p.name
)
def test_queue_handlers_take_the_tenant_only_from_the_validated_message(path: Path) -> None:
    assert queue_handler_problems(path.read_text(encoding="utf-8")) == []


QUEUE_CHECKER_SNIPPETS = {
    "names only in comments and strings": (
        "# decode_message(x) sqs_records(event)\n"
        "def handler(event, context):\n    return 'decode_message sqs_records'\n"
    ),
    "uses get_tenant_context": (
        "from migrateiq.common.auth import get_tenant_context\n"
        "def handler(event, context):\n    decode_message(1); sqs_records(event)\n"
        "    return get_tenant_context(event)\n"
    ),
    "attribute use": (
        "def handler(event, context):\n    decode_message(1); sqs_records(event)\n"
        "    return auth.get_tenant_context(event)\n"
    ),
    "no decode": "def handler(event, context):\n    return sqs_records(event)\n",
}


@pytest.mark.parametrize("name", list(QUEUE_CHECKER_SNIPPETS))
def test_the_queue_handler_checker_fails_on_bad_snippets(name: str) -> None:
    assert queue_handler_problems(QUEUE_CHECKER_SNIPPETS[name]), name


def test_queue_handlers_are_not_wired_as_api_routes() -> None:
    """Best effort: no infra or test wiring may put a queue handler behind API Gateway.

    T2-3 must connect assessment_worker only to SQS (an event source mapping).
    """
    root = SRC.parents[2]
    api_markers = ("aws_api_gateway_integration", "aws_apigatewayv2_integration", "/assessments")
    offenders: list[str] = []
    for tf in (root / "infra").rglob("*.tf"):
        text = tf.read_text(encoding="utf-8")
        for handler_file in QUEUE_HANDLERS:
            module = handler_file.removesuffix(".py")
            for block in text.split("\nresource "):
                named = re.search(rf"\b{module}\b", block)  # not account_reader_role
                if named and any(marker in block for marker in api_markers):
                    offenders.append(f"{tf.name}: {module}")
    assert offenders == []


def test_the_queue_handler_list_names_only_files_that_exist() -> None:
    assert {p.name for p in HANDLERS} >= QUEUE_HANDLERS


# ---------------------------------------------------------------------------
# The checker itself. If these stop failing, the real checks above prove nothing.
# ---------------------------------------------------------------------------


def _handler(body: str) -> str:
    return "def handler(event, context):\n" + textwrap.indent(textwrap.dedent(body), "    ")


VIOLATING_HANDLER_SNIPPETS = {
    "query string tenant": _handler('return event["queryStringParameters"]["tenant_id"]'),
    "header tenant": _handler('return event.get("headers").get("X-Tenant-Id")'),
    "body tenant": "import json\n" + _handler('return json.loads(event["body"])["tenant_id"]'),
    "path tenant": _handler('return event["pathParameters"]["tenant_id"]'),
    "claims read directly": _handler('return event["requestContext"]["authorizer"]["claims"]'),
    "cognito claim": _handler('return call("custom:tenant_id")'),
    "user id literal": _handler('return body.get("user_id")'),
    "sub literal": _handler('return claims["sub"]'),
    "username literal": _handler('return x["username"]'),
    "cognito username": _handler('return x["cognito:username"]'),
    "case variant": _handler('return x["Tenant_ID"]'),
    "event subscripted": _handler("return event[key]"),
    "event attribute": _handler("return event.get(key)"),
    "event logged": _handler("logger.info(event)"),
    "boto3 import": "import boto3\n" + _handler("return 1"),
}


@pytest.mark.parametrize("name", list(VIOLATING_HANDLER_SNIPPETS))
def test_the_checker_catches_handler_violations(name: str) -> None:
    assert find_violations(VIOLATING_HANDLER_SNIPPETS[name], kind="handler"), name


VIOLATING_QUEUE_HANDLER_SNIPPETS = {
    "tenant from the record body": "import json\n"
    + _handler('return json.loads(event["Records"][0]["body"])["tenant_id"]'),
    "tenant literal in a record": _handler('return record["tenant_id"]'),
    "event indexed": _handler('return event["Records"]'),
    "boto3 client": "import boto3\n" + _handler("return boto3.client('sqs')"),
}


@pytest.mark.parametrize("name", list(VIOLATING_QUEUE_HANDLER_SNIPPETS))
def test_the_checker_catches_queue_handler_violations(name: str) -> None:
    """Queue handlers get the same literal, event and import rules as API handlers."""
    assert find_violations(VIOLATING_QUEUE_HANDLER_SNIPPETS[name], kind="handler"), name


def test_the_checker_uses_exact_literals_not_substrings() -> None:
    clean = _handler(
        """
        note = "substitute the substring tenants and users, subject to terms"
        return helper(event, "assessment_id", "current_monthly_cost")
        """
    )
    assert find_violations(clean, kind="handler") == []


def test_the_checker_ignores_docstrings() -> None:
    documented = _handler(
        """
        '''Never read tenant_id or sub from the body.'''
        return f(event)
        """
    )
    assert find_violations(documented, kind="handler") == []


def test_the_checker_catches_service_and_http_violations() -> None:
    assert find_violations('x = data["tenant_id"]\n', kind="service")
    assert find_violations('x = event["headers"]\n', kind="service")
    assert find_violations('x = event["requestContext"]\n', kind="http")
    assert find_violations("import botocore.session\n", kind="service")
    assert not find_violations("from botocore.exceptions import ClientError\n", kind="service")
    assert not find_violations('x = {"headers": {}}\n', kind="http")
