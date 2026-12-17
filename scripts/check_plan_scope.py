#!/usr/bin/env python3
"""Fail unless a Terraform plan (`terraform show -json`, on stdin) stays inside an expected scope.

    terraform show -json plan.tfplan | python3 scripts/check_plan_scope.py \
        --prefix module.artifacts --allow-update module.storage.aws_s3_bucket_policy.logs

Used after `terraform plan -target=...`: a targeted plan also includes the target's dependencies, so
pending changes elsewhere could be applied unseen. The check refuses when any changed resource is
outside the --prefix addresses (except an exact --allow-update address, update only), and when any
change anywhere is a delete or replace. Stdlib only; prints addresses and actions, never values.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

IGNORED = {("no-op",), ("read",)}


def _inside(address: str, prefix: str) -> bool:
    return address == prefix or address.startswith((prefix + ".", prefix + "["))


def violations(plan: dict[str, Any], prefixes: list[str], allow_update: list[str]) -> list[str]:
    found: list[str] = []
    for change in plan.get("resource_changes", []):
        address = change.get("address", "")
        actions = tuple(change.get("change", {}).get("actions", []))
        if actions in IGNORED:
            continue
        if "delete" in actions:
            found.append(f"{address}: {'/'.join(actions)} (delete or replace is never allowed)")
        elif any(_inside(address, p) for p in prefixes):
            continue
        elif address in allow_update and actions == ("update",):
            continue
        else:
            found.append(f"{address}: {'/'.join(actions)} (outside {', '.join(prefixes)})")
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--prefix", action="append", required=True)
    parser.add_argument("--allow-update", action="append", default=[])
    args = parser.parse_args(argv)
    try:
        plan = json.load(sys.stdin)
    except json.JSONDecodeError:
        print("ERROR: stdin is not a Terraform JSON plan", file=sys.stderr)
        return 2
    bad = violations(plan, args.prefix, args.allow_update)
    for line in bad:
        print(f"ERROR: {line}", file=sys.stderr)
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
