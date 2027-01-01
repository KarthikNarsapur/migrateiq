"""Sign in to a customer's Entra directory and read its Azure subscriptions
(docs/azure-connect-design.md).

There is no stored secret. AWS signs a note that names our role and, as its audience, one
connection. The customer's application trusts exactly that audience, so Azure itself refuses the
note of every other connection. Microsoft gives a token for the note, for 60 to 90 minutes.

`sign_in` is the only code that talks to login.microsoftonline.com, and it talks to nothing else.
All requests to management.azure.com are made by the public script in a process of its own
(azure_starter.py), which gets the token through a pipe. Neither the note nor the token is ever
stored, logged, queued, or part of an error, a setting, an argument or a file.
"""

from __future__ import annotations

import json
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from migrateiq.core.azure_inventory import MAX_BYTES
from migrateiq.services.account_access import AccessError, AccessProblem, run_script, taken_over
from migrateiq.services.azure_starter import COUNT_FILE

NOTE_SECONDS = 300  # the most that our role may ask for
SIGN_IN_ADDRESS = "https://login.microsoftonline.com/{directory}/oauth2/v2.0/token"
SCOPE = "https://management.azure.com/.default"
ASSERTION = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
TIMEOUT = 10.0  # seconds without any data
SIGN_IN_SECONDS = 20.0  # for the whole answer
MAX_ANSWER_BYTES = 64 * 1024
MAX_TOKEN_LENGTH = 16 * 1024
# Longer than a reading can take, because the token cannot be renewed. Microsoft gives 60 minutes
# or more.
MIN_TOKEN_SECONDS = 900
# What Entra says when the IDs or the trust are wrong. Any other answer is unclear: try again.
REFUSING = frozenset(
    {"access_denied", "invalid_client", "invalid_grant", "invalid_request", "unauthorized_client"}
)

STARTER = Path(__file__).with_name("azure_starter.py")
COLLECTOR = Path(__file__).resolve().parents[2] / "migrateiq_collect_azure.py"  # package_lambda.py
OUTPUT = "migrateiq-azure-inventory.json"
# How the script ends (`Stop.code`), and what it means for us.
EXIT_CODES = {
    3: AccessProblem.NO_SUBSCRIPTIONS,
    4: AccessProblem.TOO_LARGE,
    5: AccessProblem.TRY_AGAIN,  # Azure's cost requests of this hour are used up
}

_GUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.ASCII)
_TOKEN = re.compile(r"[A-Za-z0-9._~+/=\-]+", re.ASCII)


@dataclass(frozen=True, slots=True)
class Token:
    """Never stored, logged or put on a queue. repr shows nothing."""

    value: str = field(repr=False)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_: Any, **__: Any) -> None:
        return None  # the answer then counts as an error


def check_ids(*ids: object) -> None:
    """Before anything is sent: IDs of another form could change the address or the audience."""
    if not all(isinstance(one, str) and _GUID.fullmatch(one) for one in ids):
        raise AccessError(AccessProblem.AZURE_REFUSED)


def get_note(sts: Any, *, audience_prefix: str, external_id: str) -> str:
    """AWS's signed note for one connection. Errors of AWS are for the caller."""
    check_ids(external_id)
    answer = sts.get_web_identity_token(
        Audience=[f"{audience_prefix}{external_id}"],
        SigningAlgorithm="RS256",
        DurationSeconds=NOTE_SECONDS,
    )
    return answer["WebIdentityToken"]


def _read_answer(answer: Any, until: float) -> dict[str, Any]:
    """The JSON object, or nothing if it is too large, too slow or something else."""
    content = bytearray()
    while piece := answer.read1(MAX_ANSWER_BYTES):
        content += piece
        if len(content) > MAX_ANSWER_BYTES or time.monotonic() > until:
            return {}
    try:
        found = json.loads(content)
    except (ValueError, RecursionError):
        return {}
    return found if isinstance(found, dict) else {}


def _ask_entra(directory_id: str, form: dict[str, str]) -> tuple[int, dict[str, Any]]:
    request = urllib.request.Request(  # noqa: S310 - a fixed https address
        SIGN_IN_ADDRESS.format(directory=directory_id),
        data=urllib.parse.urlencode(form).encode("ascii"),
        headers={"Accept": "application/json", "User-Agent": "migrateiq"},
        method="POST",
    )
    opener = urllib.request.build_opener(
        _NoRedirect,
        urllib.request.ProxyHandler({}),  # no other way out, whatever the settings say
        urllib.request.HTTPSHandler(context=ssl.create_default_context()),
    )
    until = time.monotonic() + SIGN_IN_SECONDS
    try:
        with opener.open(request, timeout=TIMEOUT) as answer:
            return answer.status, _read_answer(answer, until)
    except urllib.error.HTTPError as error:
        with error:
            return error.code, _read_answer(error, until)


def sign_in(note: str, *, directory_id: str, application_id: str) -> Token:
    """A token of Azure for the customer's application, or an AccessError."""
    check_ids(directory_id, application_id)
    form = {
        "client_id": application_id,
        "grant_type": "client_credentials",
        "scope": SCOPE,
        "client_assertion_type": ASSERTION,
        "client_assertion": note,
    }
    try:
        status, answer = _ask_entra(directory_id, form)
    except Exception:  # noqa: BLE001 - no connection, or no HTTP. The text could hold the note
        raise AccessError(AccessProblem.TRY_AGAIN) from None
    clear = 400 <= status < 500 and status not in (408, 429)
    if clear and any(answer.get("error") == one for one in REFUSING):
        raise AccessError(AccessProblem.AZURE_REFUSED)
    value, seconds = answer.get("access_token"), answer.get("expires_in")
    usable = (
        status == 200
        and str(answer.get("token_type")).lower() == "bearer"
        and isinstance(value, str)
        and len(value) <= MAX_TOKEN_LENGTH
        and _TOKEN.fullmatch(value)
        and type(seconds) is int
        and seconds >= MIN_TOKEN_SECONDS
    )
    if not usable:
        raise AccessError(AccessProblem.TRY_AGAIN)
    return Token(value)


def _start(
    token: Token,
    *what: str,
    output: str,
    max_bytes: int,
    seconds: float,
    script: Path,
    starter: Path,
) -> bytes:
    def environment(folder: str) -> dict[str, str]:
        # The last two: where OpenSSL finds the certificates, if Lambda says so.
        ours = taken_over("LD_LIBRARY_PATH", "SSL_CERT_FILE", "SSL_CERT_DIR")
        return {**ours, "HOME": folder}

    try:
        return run_script(
            # -I: no settings and no folder can change which code Python loads.
            ["-I", "-B", str(starter), str(script), *what],
            environment=environment,
            output=output,
            max_bytes=max_bytes,
            seconds=seconds,
            given=token.value.encode("ascii"),
        )
    except AccessError as error:
        if error.exit_code not in EXIT_CODES:
            raise
        raise AccessError(EXIT_CODES[error.exit_code], error.exit_code) from None


def count_subscriptions(
    token: Token, *, seconds: float, script: Path = COLLECTOR, starter: Path = STARTER
) -> int:
    """How many subscriptions a reading would read: at least one, or an AccessError."""
    try:
        found = _start(
            token,
            "count",
            output=COUNT_FILE,
            max_bytes=10,
            seconds=seconds,
            script=script,
            starter=starter,
        )
    except AccessError as error:
        if error.problem == AccessProblem.NO_SUBSCRIPTIONS:
            raise
        raise AccessError(AccessProblem.TRY_AGAIN, error.exit_code) from None
    return int(found)


def collect(
    token: Token, *, label: str, seconds: float, script: Path = COLLECTOR, starter: Path = STARTER
) -> bytes:
    """The inventory file of the subscriptions. It is as untrusted as an uploaded one."""
    return _start(
        token,
        "read",
        label,
        output=OUTPUT,
        max_bytes=MAX_BYTES,
        seconds=seconds,
        script=script,
        starter=starter,
    )
