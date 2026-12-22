"""Static guards on the managed login version and style (infra/modules/auth).

Version 2 of the Cognito managed login serves no page for a client without a style, so the style
must exist before the domain switches. The settings are only checked by Cognito at apply time, so
this file pins the keys to those the AWS provider's acceptance tests apply (v6.75.0,
internal/service/cognitoidp/managed_login_branding_test.go), and checks the contrast.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
AUTH = ROOT / "infra" / "modules" / "auth"
SETTINGS = json.loads((AUTH / "login_branding.json").read_text(encoding="utf-8"))
TOKENS = (ROOT / "frontend" / "src" / "landing" / "tokens.css").read_text(encoding="utf-8")
MODES = ("lightMode", "darkMode")

# "*" stands for lightMode and darkMode.
KNOWN_PATHS = {
    "categories.global.colorSchemeMode",
    "componentClasses.focusState.*.borderColor",
    "componentClasses.input.*.defaults.backgroundColor",
    "componentClasses.input.*.defaults.borderColor",
    "componentClasses.input.*.placeholderColor",
    "componentClasses.inputDescription.*.textColor",
    "componentClasses.inputLabel.*.textColor",
    "componentClasses.link.*.defaults.textColor",
    "componentClasses.link.*.hover.textColor",
    "components.form.*.backgroundColor",
    "components.form.*.borderColor",
    "components.pageBackground.*.color",
    "components.pageBackground.image.enabled",
    "components.pageText.*.bodyColor",
    "components.pageText.*.descriptionColor",
    "components.pageText.*.headingColor",
    *(
        f"components.primaryButton.*.{state}.{key}"
        for state in ("active", "defaults", "hover")
        for key in ("backgroundColor", "textColor")
    ),
    *(
        f"components.secondaryButton.*.{state}.{key}"
        for state in ("active", "defaults", "hover")
        for key in ("backgroundColor", "borderColor", "textColor")
    ),
}

FORM = "components.form.*.backgroundColor"
PAGE = "components.pageBackground.*.color"
INPUT = "componentClasses.input.*.defaults.backgroundColor"
TEXT_PAIRS = [
    *(
        (f"components.pageText.*.{key}", background)
        for key in ("bodyColor", "descriptionColor", "headingColor")
        for background in (FORM, PAGE)
    ),
    ("componentClasses.inputDescription.*.textColor", FORM),
    ("componentClasses.inputLabel.*.textColor", FORM),
    ("componentClasses.inputLabel.*.textColor", INPUT),
    ("componentClasses.input.*.placeholderColor", INPUT),
    ("componentClasses.link.*.defaults.textColor", FORM),
    ("componentClasses.link.*.defaults.textColor", PAGE),
    ("componentClasses.link.*.hover.textColor", FORM),
    ("componentClasses.link.*.hover.textColor", PAGE),
    *(
        (
            f"components.{button}.*.{state}.textColor",
            f"components.{button}.*.{state}.backgroundColor",
        )
        for button in ("primaryButton", "secondaryButton")
        for state in ("active", "defaults", "hover")
    ),
]
# Edges a user needs to see (WCAG 1.4.11).
EDGE_PAIRS = [
    ("componentClasses.input.*.defaults.borderColor", FORM),
    ("componentClasses.focusState.*.borderColor", FORM),
    ("components.primaryButton.*.defaults.backgroundColor", FORM),
    ("components.secondaryButton.*.defaults.borderColor", FORM),
]


def _code(name: str) -> str:
    lines = (AUTH / name).read_text(encoding="utf-8").splitlines()
    return "\n".join(line for line in lines if not line.lstrip().startswith("#")) + "\n"


def _block(code: str, header: str) -> str:
    start = code.index(header)
    return code[start : code.index("\n}\n", start) + 2]


def _leaves(node: Any, path: str = "") -> Iterator[tuple[str, Any]]:
    if isinstance(node, dict):
        for key, value in node.items():
            yield from _leaves(value, f"{path}.{key}" if path else key)
    else:
        yield path, node


def _colour(path: str, mode: str) -> str:
    node = SETTINGS
    for key in path.replace("*", mode).split("."):
        node = node[key]
    assert isinstance(node, str)
    return node


def _luminance(colour: str) -> float:
    channels = [int(colour[i : i + 2], 16) / 255 for i in (0, 2, 4)]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast(one: str, two: str) -> float:
    low, high = sorted((_luminance(one), _luminance(two)))
    return (high + 0.05) / (low + 0.05)


def test_the_domain_uses_managed_login_version_2_after_the_style_exists() -> None:
    domain = _block(_code("main.tf"), 'resource "aws_cognito_user_pool_domain" "this"')
    assert re.search(r"managed_login_version\s*=\s*2\b", domain)
    assert re.search(r"depends_on\s*=\s*\[aws_cognito_managed_login_branding\.web\]", domain)


def test_the_web_client_has_a_style_whenever_the_domain_exists() -> None:
    style = _block(_code("branding.tf"), 'resource "aws_cognito_managed_login_branding" "web"')
    domain = _block(_code("main.tf"), 'resource "aws_cognito_user_pool_domain" "this"')
    count = re.compile(r"count\s*=\s*(.+)")
    style_count, domain_count = count.search(style), count.search(domain)
    assert style_count and domain_count
    assert style_count.group(1) == domain_count.group(1)
    assert re.search(r"client_id\s*=\s*aws_cognito_user_pool_client\.web\.id", style)
    assert re.search(r"user_pool_id\s*=\s*aws_cognito_user_pool\.this\.id", style)


def test_every_user_pool_client_in_the_module_is_the_styled_one() -> None:
    """A second client would need its own style, or its pages do not work on version 2."""
    code = "\n".join(_code(p.name) for p in AUTH.glob("*.tf"))
    assert re.findall(r'resource "aws_cognito_user_pool_client" "(\w+)"', code) == ["web"]


def test_the_settings_are_normalised_and_no_asset_forces_a_replacement() -> None:
    style = _block(_code("branding.tf"), 'resource "aws_cognito_managed_login_branding" "web"')
    assert 'jsonencode(jsondecode(file("${path.module}/login_branding.json")))' in style
    assert "asset" not in style
    assert "use_cognito_provided_values" not in style  # exclusive with settings


def test_only_known_settings_are_sent_in_both_modes() -> None:
    paths = {path for path, _ in _leaves(SETTINGS)}
    expected = {known.replace("*", mode) for known in KNOWN_PATHS for mode in MODES}
    assert paths == expected


def test_values_are_landing_page_colours_and_never_numbers() -> None:
    # Tied to tokens.css on purpose: a landing palette change should reach the login pages too.
    tokens = set(re.findall(r"#([0-9a-f]{6})\b", TOKENS.split(":root {", 1)[1]))
    assert SETTINGS["categories"]["global"]["colorSchemeMode"] == "DYNAMIC"
    assert SETTINGS["components"]["pageBackground"]["image"]["enabled"] is False
    for path, value in _leaves(SETTINGS):
        if path.endswith((".colorSchemeMode", ".enabled")):
            continue
        assert isinstance(value, str), path  # numbers cause a change on every plan
        assert re.fullmatch(r"[0-9a-f]{6}ff", value), path
        assert value[:6] in tokens, path


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(("text", "background"), TEXT_PAIRS)
def test_text_contrast_is_at_least_aa(text: str, background: str, mode: str) -> None:
    assert _contrast(_colour(text, mode), _colour(background, mode)) >= 4.5


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(("edge", "background"), EDGE_PAIRS)
def test_edges_and_focus_are_visible(edge: str, background: str, mode: str) -> None:
    assert _contrast(_colour(edge, mode), _colour(background, mode)) >= 3
