#!/usr/bin/env python3
"""Validate the frontend runtime configuration and print it as canonical JSON.

    terraform output -json frontend_build_env | python3 scripts/validate_frontend_config.py > config.json

The deploy workflow writes the result to dist/config.json, which the app loads at start-up. The
input is the dev stack's `frontend_build_env` output. Refuses (exit 1) anything but exactly these
keys, each a string, and the optional `accountReaderRoleArn`. Never null: the output emits "" for a piece that is switched off or not
created yet, and "" passes here (the app then shows its configuration error page). URL keys must
be https; `region` an AWS region name, `clientId` plain alphanumerics, `userPoolId`
`<region>_<alphanumeric>`, `cognitoDomain` an https URL or a bare host name. Stdlib only. Errors
name the key, never the value.
"""

from __future__ import annotations

import json
import re
import sys
from typing import Any

URL_KEYS = ("apiBaseUrl", "redirectUri", "logoutUri", "uploadOrigin", "reportsOrigin")
KEYS = frozenset((*URL_KEYS, "cognitoDomain", "clientId", "userPoolId", "region"))

# May be absent: the page for connecting an AWS account is then switched off.
OPTIONAL_KEYS = frozenset({"accountReaderRoleArn"})

_HTTPS = re.compile(r"^https://[A-Za-z0-9][A-Za-z0-9.-]*(:[0-9]{1,5})?(/[A-Za-z0-9._~!$&'()*+,;=:@%/-]*)?$")
_HOST = re.compile(r"^(https://)?[A-Za-z0-9][A-Za-z0-9.-]*(:[0-9]{1,5})?$")
_REGION = re.compile(r"^[a-z]{2}(-[a-z]+)+-[0-9]$")
_USER_POOL_ID = re.compile(r"^[a-z]{2}(-[a-z]+)+-[0-9]_[A-Za-z0-9]+$")
_ACCOUNT_READER_ROLE_ARN = re.compile(
    r"arn:aws:iam::[0-9]{12}:role/migrateiq-account-reader-[a-z0-9-]{1,39}", re.ASCII
)
_CLIENT_ID = re.compile(r"^[A-Za-z0-9]{1,128}$")


def errors(config: Any) -> list[str]:
    if not isinstance(config, dict):
        return ["the configuration is not a JSON object"]
    found: list[str] = []
    for key in sorted(set(config) - KEYS - OPTIONAL_KEYS):
        found.append(f"unexpected key: {key}")
    for key in sorted(KEYS - set(config)):
        found.append(f"missing key: {key}")
    for key in sorted((KEYS | OPTIONAL_KEYS) & set(config)):
        value = config[key]
        if not isinstance(value, str):
            found.append(f"{key}: not a string")
        elif key in URL_KEYS and value and not _HTTPS.match(value):
            found.append(f"{key}: not an https URL or empty")
        elif key == "cognitoDomain" and value and not _HOST.match(value):
            found.append("cognitoDomain: not an https URL, a host name or empty")
        elif key == "clientId" and value and not _CLIENT_ID.match(value):
            found.append("clientId: not alphanumeric")
        elif key == "userPoolId" and value and not _USER_POOL_ID.match(value):
            found.append("userPoolId: not of the form <region>_<alphanumeric>")
        elif key == "region" and value and not _REGION.match(value):
            found.append("region: not an AWS region name")
        elif key == "accountReaderRoleArn" and not _ACCOUNT_READER_ROLE_ARN.fullmatch(value):
            found.append("accountReaderRoleArn: not the ARN of an account reader role")
    return found


def main() -> int:
    try:
        config = json.load(sys.stdin)
    except json.JSONDecodeError:
        print("ERROR: input is not JSON", file=sys.stderr)
        return 1
    bad = errors(config)
    for line in bad:
        print(f"ERROR: {line}", file=sys.stderr)
    if bad:
        return 1
    print(json.dumps(config, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
