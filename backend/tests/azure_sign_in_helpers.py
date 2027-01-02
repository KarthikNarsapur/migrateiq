"""Stand-ins for the three services behind an Azure connection: AWS's notes, Entra and Azure.

Entra sits at the network boundary, in place of http.client's connection, so urllib's own code
runs, redirects included. Azure is answered in the process of the collector, by START_WITH_AZURE.
"""

from __future__ import annotations

import base64
import http.client
import io
import json
import ssl
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs

from migrateiq.services import azure_access

SCRIPT = Path(__file__).resolve().parents[2] / "collector" / "migrateiq_collect_azure.py"
PREFIX = "migrateiq-test-azure-"
ROLE = "arn:aws:iam::444455556666:role/migrateiq-azure-reader-test"
LOGIN = "login.microsoftonline.com"
SECRET = "SECRET"  # in every note and token


def token_of(directory: str) -> str:
    return f"{SECRET}-token.{directory}"


class Notes:
    """AWS's sign-in service."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.error: Exception | None = None

    def get_web_identity_token(self, **params: Any) -> dict[str, Any]:
        self.calls.append(params)
        if self.error:
            raise self.error
        claims = json.dumps({"sub": ROLE, "aud": params["Audience"]}).encode()
        return {"WebIdentityToken": f"{SECRET}.{base64.urlsafe_b64encode(claims).decode()}.x"}

    @property
    def audiences(self) -> list[str]:
        return [one for call in self.calls for one in call["Audience"]]


class Entra:
    """Customers' directories. Each application trusts one audience, as our commands set it up."""

    def __init__(self) -> None:
        self.trusts: dict[tuple[str, str], str] = {}
        self.asked: list[SimpleNamespace] = []
        self.raw: bytes | Exception | None = None  # an answer that has nothing to do with the rest
        self.slow: str | None = None  # "headers" or "body": these do not come before go_on
        self.go_on = threading.Event()

    def trust(self, directory: str, application: str, external_id: str) -> None:
        self.trusts[directory, application] = f"{PREFIX}{external_id}"

    def answer(self, path: str, form: dict[str, str]) -> bytes:
        directory = path.split("/")[1]
        assert path == f"/{directory}/oauth2/v2.0/token"
        assert form["grant_type"] == "client_credentials"
        assert form["scope"] == "https://management.azure.com/.default"
        assert form["client_assertion_type"].endswith(":client-assertion-type:jwt-bearer")
        claims = json.loads(base64.urlsafe_b64decode(form["client_assertion"].split(".")[1]))
        trusted = self.trusts.get((directory, form["client_id"]))
        if trusted is None:
            return reply(400, {"error": "unauthorized_client", "error_description": directory})
        if claims != {"sub": ROLE, "aud": [trusted]}:
            return reply(401, {"error": "invalid_client", "error_description": directory})
        return reply(200, good(directory))

    @property
    def connection(self) -> type:
        """Takes the place of http.client.HTTPSConnection."""
        entra = self

        class Connection:
            sock = None
            debuglevel = 0

            def __init__(self, host: str, **options: Any) -> None:
                assert options["context"].verify_mode == ssl.CERT_REQUIRED
                assert options["context"].check_hostname
                assert options["timeout"] == azure_access.TIMEOUT
                self.host = host

            def set_debuglevel(self, _: int) -> None: ...

            def close(self) -> None: ...

            def request(self, method: str, path: str, body: Any, headers: Any, **_: Any) -> None:
                form = {name: value for name, (value,) in parse_qs((body or b"").decode()).items()}
                entra.asked.append(
                    SimpleNamespace(host=self.host, method=method, path=path, form=form)
                )

            def getresponse(self) -> http.client.HTTPResponse:
                if isinstance(entra.raw, Exception):
                    raise entra.raw
                last = entra.asked[-1]
                raw = entra.answer(last.path, last.form) if entra.raw is None else entra.raw
                answer = http.client.HTTPResponse(
                    SimpleNamespace(makefile=lambda *_: io.BytesIO(raw)),  # type: ignore[arg-type]
                    method="POST",
                )
                if entra.slow == "headers":
                    entra.go_on.wait(10)
                answer.begin()
                if entra.slow == "body":
                    read = answer.read1
                    answer.read1 = lambda n: entra.go_on.wait(10) and read(n)  # type: ignore
                return answer

        return Connection


def good(directory: str, **changes: Any) -> dict[str, Any]:
    return {
        "token_type": "Bearer",
        "expires_in": 3599,
        "access_token": token_of(directory),
        **changes,
    }


def reply(status: int, content: Any, *headers: str) -> bytes:
    body = content if isinstance(content, bytes) else json.dumps(content).encode()
    lines = [f"HTTP/1.1 {status} x", f"Content-Length: {len(body)}", *headers, "", ""]
    return "\r\n".join(lines).encode() + body


# Runs the real starter, and through it the real script, with a fake Azure in that process. ESTATES
# has the subscriptions that each token can see. No network, and no program can be started.
START_WITH_AZURE = """
import io, json, runpy, socket, subprocess, sys
from types import SimpleNamespace
import http.client

ESTATES, LATE_REFUSAL, ASKED, STARTER = json.loads(SETTINGS)

def refuse(*args, **kwargs):
    raise OSError("not in tests")

socket.socket.connect = socket.create_connection = socket.getaddrinfo = refuse
subprocess.run = subprocess.Popen = refuse

class Connection:
    def __init__(self, host, **options):
        self.host = host

    def request(self, method, target, body=None, headers=None):
        self.asked = method, target, body, headers

    def close(self):
        pass

    def getresponse(self):
        method, target, body, headers = self.asked
        with open(ASKED, "a") as file:
            file.write(json.dumps([self.host, method, target.split("?")[0]]) + "\\n")
        status, content = self.answer(target, body, headers["Authorization"])
        content = io.BytesIO(json.dumps(content).encode())
        return SimpleNamespace(status=status, headers={}, read=content.read)

    def answer(self, target, body, sign_in):
        seen = ESTATES.get(sign_in.removeprefix("Bearer "))
        if seen is None:
            return 401, {"error": {"code": "InvalidAuthenticationToken"}}
        path = target.split("?")[0]
        if path == "/subscriptions":
            if isinstance(seen, dict):
                return 200, seen
            rows = [
                {"subscriptionId": one, "displayName": name, "state": state}
                for one, name, state in seen
            ]
            return 200, {"value": rows}
        if LATE_REFUSAL:
            return 401, {"error": {"code": "ExpiredAuthenticationToken"}}
        if path.endswith("/resources"):
            asked = json.loads(body)
            (subscription,) = asked["subscriptions"]
            rows = []
            if "'microsoft.compute/disks'" in asked["query"]:
                name = "disk-" + subscription[-4:]
                group = f"/subscriptions/{subscription}/resourceGroups/g"
                rows = [{
                    "id": f"{group}/providers/Microsoft.Compute/disks/{name}",
                    "name": name, "location": "centralindia", "diskType": "Premium_LRS",
                    "sizeGib": 64, "diskState": "Unattached",
                }]
            return 200, {"data": rows, "totalRecords": len(rows), "resultTruncated": "false"}
        return 403, {"error": {"code": "AuthorizationFailed"}}

http.client.HTTPSConnection = Connection
sys.argv[0] = STARTER
runpy.run_path(STARTER, run_name="__main__")
"""


def start_with_azure(folder: Path, estates: dict[str, Any], *, late_refusal: bool = False) -> Path:
    path = folder / "start_with_azure.py"
    asked, starter = str(folder / "asked.txt"), str(azure_access.STARTER)
    settings = json.dumps([estates, late_refusal, asked, starter])
    path.write_text(f"SETTINGS = {settings!r}\n{START_WITH_AZURE}", "utf-8")
    return path


def asked_azure(folder: Path) -> list[list[str]]:
    """The requests that reached the fake Azure: host, method and path."""
    path = folder / "asked.txt"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text("utf-8").splitlines()]
