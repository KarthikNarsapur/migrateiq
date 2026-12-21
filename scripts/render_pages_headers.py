#!/usr/bin/env python3
"""Render the Cloudflare Pages `_headers` and `_redirects` files for the web app (CLAUDE.md rule 10).

    python3 scripts/render_pages_headers.py --config config.json --out-dir DIR

Cloudflare Pages has no response headers policy, so the same headers that the CloudFront policy in
infra/modules/web sends are written to a `_headers` file next to the build. Both read one file,
infra/modules/web/security_headers.json (the CSP directives, HSTS, X-Frame-Options, nosniff,
Referrer-Policy and Permissions-Policy), so the two hosts cannot drift.

The CSP `connect-src` is 'self' plus the API, Cognito and upload origins, each only when set. The
origins are taken from the validated runtime config (the dev stack's `frontend_build_env`, the same
file the app loads), reduced to scheme and host, and refused unless they match a strict lowercase
https origin pattern: a value that could carry a `;`, a space or a newline never reaches a header.
`_redirects` holds the single-page-app fallback. Stdlib only. Errors name the key, never the value.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_HEADERS_JSON = ROOT / "infra" / "modules" / "web" / "security_headers.json"

# Config key -> where its origin goes. reportsOrigin is not in connect-src: the app opens the
# pre-signed report link by navigation, as in the CloudFront policy.
CONNECT_SRC_KEYS = ("apiBaseUrl", "cognitoDomain", "uploadOrigin")

# Lowercase https origin with no path, as the web module's variable validations require.
_ORIGIN = re.compile(
    r"https://[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*(:[0-9]{1,5})?"
)
_ORIGIN_OF = re.compile(r"(https://)?([^/?#]+)(?:[/?#].*)?", re.DOTALL)

# Cloudflare Pages limits (docs): 100 rules, 2000 characters per line.
MAX_LINE = 2000

REDIRECTS = "/* /index.html 200\n"

_REQUIRED = (
    "content_security_policy",
    "strict_transport_security",
    "x_frame_options",
    "x_content_type_options",
    "referrer_policy",
    "permissions_policy",
)


class HeaderError(ValueError):
    """Raised with a message that names a key, never a value."""


def _load_validator() -> Any:
    spec = importlib.util.spec_from_file_location(
        "validate_frontend_config",
        Path(__file__).with_name("validate_frontend_config.py"),
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def origin_of(key: str, value: str) -> str:
    """Scheme and host of a config value, or "" when it is empty. Raises on anything unusual."""
    if value == "":
        return ""
    match = _ORIGIN_OF.fullmatch(value)
    origin = f"https://{match.group(2)}" if match else ""
    if not _ORIGIN.fullmatch(origin):
        raise HeaderError(f"{key}: not a lowercase https origin")
    return origin


def connect_src(config: dict[str, Any]) -> str:
    origins = [origin_of(key, config[key]) for key in CONNECT_SRC_KEYS]
    seen: list[str] = []
    for origin in ["'self'", *origins]:
        if origin and origin not in seen:
            seen.append(origin)
    return " ".join(seen)


def load_headers(path: Path = DEFAULT_HEADERS_JSON) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    missing = [key for key in _REQUIRED if key not in data]
    if missing:
        raise HeaderError(f"security headers file: missing {', '.join(missing)}")
    return data  # type: ignore[no-any-return]


def content_security_policy(headers: dict[str, Any], config: dict[str, Any]) -> str:
    csp = "; ".join(headers["content_security_policy"])
    if csp.count("{connect_src}") != 1:
        raise HeaderError(
            "security headers file: connect-src placeholder is not used exactly once"
        )
    return csp.replace("{connect_src}", connect_src(config))


def hsts(headers: dict[str, Any]) -> str:
    cfg = headers["strict_transport_security"]
    value = f"max-age={int(cfg['max_age_seconds'])}"
    if cfg.get("include_subdomains"):
        value += "; includeSubDomains"
    return value


def render_headers(headers: dict[str, Any], config: dict[str, Any]) -> str:
    security = [
        ("Content-Security-Policy", content_security_policy(headers, config)),
        ("Strict-Transport-Security", hsts(headers)),
        ("X-Frame-Options", headers["x_frame_options"]),
        ("X-Content-Type-Options", headers["x_content_type_options"]),
        ("Referrer-Policy", headers["referrer_policy"]),
        ("Permissions-Policy", headers["permissions_policy"]),
    ]
    # Cloudflare joins the values of one header from every matching rule with a comma, so
    # Cache-Control is set only by rules that cannot overlap: never on /*.
    # Routes that fall back to index.html (for example /auth/callback) keep the Pages default,
    # which revalidates on every load.
    caching = [
        ("/", "no-cache"),
        ("/index.html", "no-cache"),
        ("/config.json", "no-store"),
        ("/assets/*", "public, max-age=31536000, immutable"),
    ]
    lines = ["/*"]
    lines += [f"  {name}: {value}" for name, value in security]
    # Pages sends `Access-Control-Allow-Origin: *` by default. The app needs no cross-origin
    # reads of its own files, so remove it (rule 10: CORS only for the app domain).
    lines += ["  ! Access-Control-Allow-Origin"]
    for path, cache in caching:
        lines += [path, f"  Cache-Control: {cache}"]
    text = "\n".join(lines) + "\n"
    for line in text.splitlines():
        if len(line) > MAX_LINE:
            raise HeaderError("a header line exceeds the Cloudflare Pages limit")
    return text


def render(config: Any, headers_json: Path = DEFAULT_HEADERS_JSON) -> tuple[str, str]:
    bad = _load_validator().errors(config)
    if bad:
        raise HeaderError("; ".join(bad))
    return render_headers(load_headers(headers_json), config), REDIRECTS


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--config", required=True, type=Path, help="validated config.json"
    )
    parser.add_argument("--out-dir", required=True, type=Path)
    parser.add_argument("--headers-json", type=Path, default=DEFAULT_HEADERS_JSON)
    args = parser.parse_args(argv)
    try:
        config = json.loads(args.config.read_text(encoding="utf-8"))
        headers_text, redirects_text = render(config, args.headers_json)
    except (OSError, json.JSONDecodeError):
        print(
            "ERROR: cannot read the configuration or the headers file", file=sys.stderr
        )
        return 1
    except HeaderError as err:
        print(f"ERROR: {err}", file=sys.stderr)
        return 1
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "_headers").write_text(headers_text, encoding="utf-8")
    (args.out_dir / "_redirects").write_text(redirects_text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
