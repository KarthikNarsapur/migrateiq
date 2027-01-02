"""Starts the public Azure script (collector/migrateiq_collect_azure.py) for a connected directory.

Not a part of the service: azure_access.py runs this file in a process of its own. It gets the
token of Azure from standard input and puts it in the place of the script's own sign-in, the Azure
CLI. Everything else is the script, unchanged, with its list of allowed requests. So there is one
such list for the script and for connected directories.

    azure_starter.py SCRIPT count          writes the number of subscriptions that it can read
    azure_starter.py SCRIPT read LABEL     writes the inventory file

It ends with the script's own codes (`Stop.code`).
"""

from __future__ import annotations

import importlib.util
import math
import sys
from pathlib import Path
from typing import Any

COUNT_FILE = "subscriptions.txt"


def load(script: str) -> Any:
    spec = importlib.util.spec_from_file_location("migrateiq_collect_azure", script)
    if spec is None or spec.loader is None:
        raise ImportError("no collector")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main(script: str, what: str, label: str = "") -> int:
    token = sys.stdin.buffer.read().decode("ascii")
    collector = load(script)

    def sign_in(azure: Any) -> None:
        # The script asks again when Azure does not accept the token any more. There is no other.
        if azure._token is not None:
            raise collector.Stop("The sign-in to Azure has ended.")
        azure._token, azure._renew_at = token, math.inf

    collector.Azure._sign_in = sign_in
    if what == "read":
        # The script refuses a label with a GUID in it. Ours was checked for other things.
        text = collector.clean(label, collector.SHORT_TEXT) or "Azure"
        return collector.main(["--yes", f"--label={text}"])
    try:
        found = collector.choose(collector.list_subscriptions(collector.Azure()), [])
        collector.check_limit("subscriptions", found, collector.MAX_SUBSCRIPTIONS)
    except collector.Stop as stop:
        return stop.code
    Path(COUNT_FILE).write_text(str(len(found)), encoding="ascii")
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
