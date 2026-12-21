"""scripts/render_pages_headers.py: the Pages `_headers` carry every rule 10 header, strictly."""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "render_pages_headers.py"
SHARED = ROOT / "infra" / "modules" / "web" / "security_headers.json"
spec = importlib.util.spec_from_file_location("render_pages_headers", SCRIPT)
assert spec and spec.loader
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

GOOD = {
    "apiBaseUrl": "https://abc.execute-api.ap-south-1.amazonaws.com/v1",
    "cognitoDomain": "https://example-dev.auth.ap-south-1.amazoncognito.com",
    "clientId": "clientidplaceholder",
    "userPoolId": "ap-south-1_Placeholder",
    "region": "ap-south-1",
    "redirectUri": "https://app-dev.pages.dev/auth/callback",
    "logoutUri": "https://app-dev.pages.dev/",
    "uploadOrigin": "https://uploads-x.s3.ap-south-1.amazonaws.com",
    "reportsOrigin": "https://reports-x.s3.ap-south-1.amazonaws.com",
}


def _headers(config: dict[str, str] = GOOD) -> str:
    return mod.render(config)[0]


def _csp(config: dict[str, str] = GOOD) -> dict[str, str]:
    line = next(x for x in _headers(config).splitlines() if "Content-Security-Policy" in x)
    value = line.split(": ", 1)[1]
    return {d.split(" ", 1)[0]: d.split(" ", 1)[1] for d in value.split("; ")}


def test_every_cloudfront_policy_header_is_present_with_the_shared_values() -> None:
    shared = json.loads(SHARED.read_text("utf-8"))
    text = _headers()
    blocks = text.split("\n/", 1)[0] + "\n"  # the /* rule
    assert blocks.startswith("/*\n")
    assert "  X-Frame-Options: DENY\n" in blocks
    assert "  X-Content-Type-Options: nosniff\n" in blocks
    assert "  Referrer-Policy: no-referrer\n" in blocks
    assert f"  Permissions-Policy: {shared['permissions_policy']}\n" in blocks
    match = re.search(r"  Strict-Transport-Security: max-age=(\d+); includeSubDomains\n", blocks)
    assert match and int(match.group(1)) >= 31536000
    assert "preload" not in blocks
    assert "  Content-Security-Policy: " in blocks


def test_csp_is_strict_and_connect_src_is_self_api_cognito_and_upload() -> None:
    csp = _csp()
    assert csp["default-src"] == "'self'"
    assert csp["script-src"] == "'self'"
    assert csp["style-src"] == "'self'"
    assert csp["img-src"] == "'self' data:"
    assert csp["object-src"] == "'none'"
    assert csp["base-uri"] == "'self'"
    assert csp["frame-ancestors"] == "'none'"
    assert csp["form-action"] == "'self'"
    assert csp["connect-src"] == (
        "'self' https://abc.execute-api.ap-south-1.amazonaws.com "
        "https://example-dev.auth.ap-south-1.amazoncognito.com "
        "https://uploads-x.s3.ap-south-1.amazonaws.com"
    )
    assert set(csp) == {
        "default-src", "script-src", "style-src", "img-src", "connect-src",
        "frame-ancestors", "base-uri", "form-action", "object-src",
    }  # fmt: skip
    text = _headers()
    for banned in ("unsafe-inline", "unsafe-eval", "*.", "https://*", " http:"):
        assert banned not in text.split("/index.html")[0], banned


def test_unset_origins_are_left_out() -> None:
    empty = {**GOOD, "apiBaseUrl": "", "cognitoDomain": "", "uploadOrigin": ""}
    assert _csp(empty)["connect-src"] == "'self'"
    only_api = {**empty, "apiBaseUrl": GOOD["apiBaseUrl"]}
    assert (
        _csp(only_api)["connect-src"] == "'self' https://abc.execute-api.ap-south-1.amazonaws.com"
    )


def test_a_bare_cognito_host_name_becomes_an_https_origin() -> None:
    config = {**GOOD, "cognitoDomain": "login.example.com"}
    assert "https://login.example.com" in _csp(config)["connect-src"]


def test_the_api_path_is_never_part_of_the_origin() -> None:
    assert "/v1" not in _csp()["connect-src"]


@pytest.mark.parametrize(
    "bad",
    [
        "https://a.example.com; script-src *",
        "https://a.example.com script-src",
        "https://a.example.com\nX-Evil: 1",
        "https://A.example.com",
        "https://*.example.com",
        "https://a.example.com:99999x",
        "http://a.example.com",
        "https://",
    ],
)
def test_an_origin_that_could_alter_the_header_is_refused(bad: str) -> None:
    for key in ("apiBaseUrl", "uploadOrigin"):
        with pytest.raises(mod.HeaderError) as err:
            mod.render({**GOOD, key: bad})
        assert bad not in str(err.value), "errors name the key, never the value"


def test_an_invalid_config_is_refused_before_rendering() -> None:
    with pytest.raises(mod.HeaderError):
        mod.render({**GOOD, "unexpected": "x"})
    with pytest.raises(mod.HeaderError):
        mod.render({**GOOD, "apiBaseUrl": None})


def test_cache_rules() -> None:
    text = _headers()
    rules = dict(re.findall(r"^(/\S*)\n  Cache-Control: (.*)$", text, re.MULTILINE))
    assert rules == {
        "/": "no-cache",
        "/index.html": "no-cache",
        "/config.json": "no-store",
        "/assets/*": "public, max-age=31536000, immutable",
    }
    # Cloudflare joins matching rules' values, so the catch-all rule must not set one.
    assert "Cache-Control" not in text.split("\n/", 1)[0]


def test_headers_file_stays_within_the_pages_limits() -> None:
    text = _headers()
    assert all(len(line) <= 2000 for line in text.splitlines())
    assert len(re.findall(r"^/", text, re.MULTILINE)) <= 100
    assert text.endswith("\n") and "\r" not in text


def test_redirects_is_only_the_spa_fallback() -> None:
    assert mod.render(GOOD)[1] == "/* /index.html 200\n"


def test_cloudfront_policy_reads_the_same_shared_file() -> None:
    tf = (ROOT / "infra" / "modules" / "web" / "cloudfront.tf").read_text("utf-8")
    assert 'file("${path.module}/security_headers.json")' in tf
    assert "local.security_headers.content_security_policy" in tf
    assert "local.security_headers.permissions_policy" in tf
    shared = json.loads(SHARED.read_text("utf-8"))
    assert re.search(rf'frame_option\s*=\s*"{shared["x_frame_options"]}"', tf)
    assert re.search(rf'referrer_policy\s*=\s*"{shared["referrer_policy"]}"', tf)
    age = shared["strict_transport_security"]["max_age_seconds"]
    assert re.search(rf"access_control_max_age_sec\s*=\s*{age}\b", tf)
    assert shared["x_content_type_options"] == "nosniff"


def test_the_shared_csp_matches_what_cloudfront_sent_before() -> None:
    # The existing response headers policy must not change in place when the CSP moves to JSON.
    shared = json.loads(SHARED.read_text("utf-8"))["content_security_policy"]
    assert shared == [
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self'",
        "img-src 'self' data:",
        "connect-src {connect_src}",
        "frame-ancestors 'none'",
        "base-uri 'self'",
        "form-action 'self'",
        "object-src 'none'",
    ]


def test_cli_writes_both_files(tmp_path: Path) -> None:
    config = tmp_path / "config.json"
    config.write_text(json.dumps(GOOD), "utf-8")
    out = tmp_path / "out"
    assert mod.main(["--config", str(config), "--out-dir", str(out)]) == 0
    assert (out / "_headers").read_text("utf-8") == _headers()
    assert (out / "_redirects").read_text("utf-8") == "/* /index.html 200\n"


def test_cli_fails_without_writing_on_a_bad_config(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "config.json"
    config.write_text(json.dumps({**GOOD, "apiBaseUrl": "https://x.example.com; evil"}), "utf-8")
    assert mod.main(["--config", str(config), "--out-dir", str(tmp_path / "out")]) == 1
    assert not (tmp_path / "out").exists()
    assert "evil" not in capsys.readouterr().err


def test_the_pages_default_wildcard_cors_header_is_removed() -> None:
    """Rule 10: CORS only for the app domain. Pages adds `Access-Control-Allow-Origin: *`."""
    text = _headers()
    catch_all = text.split("\n/", 1)[0]
    # Cloudflare Pages detaches a default header with a `! Name` line under a rule.
    assert "  ! Access-Control-Allow-Origin" in catch_all.splitlines()
    assert "Access-Control-Allow-Origin:" not in text
