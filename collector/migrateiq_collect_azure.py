#!/usr/bin/env python3
"""MigrateIQ collector for Azure: writes a list of what runs in your subscriptions, and its costs.

Run it in Azure Cloud Shell:  python3 -I migrateiq_collect_azure.py --label Production

- It only reads. Every request it can send is in ALLOWED_CALLS below, and all go to
  management.azure.com.
- It sends nothing to MigrateIQ or anyone else. It writes one file, migrateiq-azure-inventory.json,
  which you can read before you upload it.
- It does not ask for tags, IP addresses, administrator names, user data, keys or settings of
  extensions. Subscription IDs and other GUIDs with dashes are replaced with ID.
- It uses the sign-in of the Azure CLI. The token stays in memory and is never shown or written.
"""

from __future__ import annotations

import argparse
import base64
import configparser
import contextlib
import hashlib
import http.client
import json
import os
import re
import shutil
import ssl
import stat
import subprocess  # noqa: S404 - only for TOKEN_COMMAND, below
import sys
import tempfile
import threading
import time
import unicodedata
import urllib.parse
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

VERSION = "1.0.0"
OUTPUT = "migrateiq-azure-inventory.json"
CACHE_FOLDER = ".migrateiq-azure-collector-cache"
CACHE_HOURS = 24
UTC = timezone.utc  # noqa: UP017 - datetime.UTC needs Python 3.11, Cloud Shell may have 3.9

# The only computer it talks to, and the only program it starts.
HOST = "management.azure.com"
TOKEN_COMMAND = [
    "az",
    "account",
    "get-access-token",
    "--resource",
    "https://management.azure.com/",
    "--output",
    "json",
]

# The complete list of requests, with the version of Azure's API. Azure._send refuses anything
# else. The two POSTs are queries: they read, and change nothing.
LIST_SUBSCRIPTIONS = ("GET", "/subscriptions")
QUERY_RESOURCES = ("POST", "/providers/Microsoft.ResourceGraph/resources")
LIST_SIZES = ("GET", "/subscriptions/{subscription}/providers/Microsoft.Compute/skus")
READ_SERVER_METRICS = (
    "GET",
    "/subscriptions/{subscription}/resourceGroups/{group}/providers/Microsoft.Compute"
    "/virtualMachines/{name}/providers/Microsoft.Insights/metrics",
)
READ_BLOB_METRICS = (
    "GET",
    "/subscriptions/{subscription}/resourceGroups/{group}/providers/Microsoft.Storage"
    "/storageAccounts/{name}/blobServices/default/providers/Microsoft.Insights/metrics",
)
QUERY_COSTS = ("POST", "/subscriptions/{subscription}/providers/Microsoft.CostManagement/query")
ALLOWED_CALLS = {
    LIST_SUBSCRIPTIONS: "2022-12-01",
    QUERY_RESOURCES: "2024-04-01",
    LIST_SIZES: "2021-07-01",
    READ_SERVER_METRICS: "2023-10-01",
    READ_BLOB_METRICS: "2023-10-01",
    QUERY_COSTS: "2026-06-01",
}

COSTS_USED_UP = (
    "Azure answers only a limited number of cost requests in an hour, and these are used up. "
    "No file was written. Run the same command again in an hour."
)

# How often it may ask: (requests, seconds). A little below Azure's limits, because other programs
# of the customer share them. The first pair spreads the requests. Without it, four subscriptions
# would send theirs in groups, and a small delay on the way would bring two groups too close.
RESOURCE_PACE = ((1, 0.4), (12, 5))  # Azure: 15 in 5 seconds
# Azure: 12, 60 and 600 for everyone in the tenant, where a request counts once for each month.
COST_PACE = ((1, 1), (10, 10), (50, 60), (500, 3600))
OTHER_PACE = ((1, 0.05), (20, 1))

TIMEOUT = 60  # seconds without any data
MAX_ANSWER_BYTES = 50 * 1024 * 1024
CHUNK_BYTES = 64 * 1024
MAX_PAGES = 1_000
MAX_TRIES = 6
NO_CONTENT = 204  # the HTTP answer for "there is nothing"
NOT_FOUND = 404
BUSY = {408, 429, 500, 502, 503, 504, 529}  # HTTP answers after which it tries again
MAX_WAIT = 300  # seconds that one request may wait in all, when Azure is busy
THREADS = 16  # for the metrics of one subscription
SUBSCRIPTIONS_AT_ONCE = 4
MAX_FAILURES = 20  # after so many failures in a row, the other servers or accounts are not tried

# What the file can hold (docs/azure-inventory-format.md).
MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_CONTAINERS = 600_000  # objects and lists
MAX_COMMAS = 1_200_000
MAX_SUBSCRIPTIONS = 100
LIMITS = {
    "servers": 5_000,
    "scale_sets": 2_000,
    "disks": 20_000,
    "databases": 5_000,
    "storage_accounts": 5_000,
}
COST_LIMITS = {"lines": 5_000, "charges": 200, "resources": 50_000}
MAX_ATTACHMENTS = 16
MAX_TIERS = 20
MAX_NODES = 100
SHORT_TEXT = 64
LONG_TEXT = 256
ID_TEXT = 400
GIB = 1024**3

USAGE_DAYS = 14
LAST_DAY_OF_CHANGES = 5  # until then, Microsoft can change the costs of the month before
DISK_TYPES = {
    "Standard_LRS",
    "StandardSSD_LRS",
    "StandardSSD_ZRS",
    "Premium_LRS",
    "Premium_ZRS",
    "PremiumV2_LRS",
    "UltraSSD_LRS",
}


class Stop(Exception):  # noqa: N818 - not an error in the program
    """Ends the run. The text is shown to the customer, so it is always ours, never from Azure."""

    code = 1  # how the program ends, for programs that start this one


class NothingToRead(Stop):
    code = 3


class TooLarge(Stop):
    code = 4


class CostsUsedUp(Stop):
    code = 5


class Problem(Exception):  # noqa: N818
    """Something could not be read. The text is ours. `status` is the number of the HTTP answer."""

    def __init__(self, text, status=0, code=""):
        super().__init__(text)
        self.status = status
        self.code = code


def say(text=""):
    # In one piece, so that the lines of two threads are never mixed.
    print(f"{text}\n", end="", flush=True)


def reason(error):
    """A short reason. Azure's own text is never shown, because it can hold IDs and names."""
    return str(error) if isinstance(error, Problem) else type(error).__name__


# --- Azure access -----------------------------------------------------------------------------

GUID_PATTERN = "[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"


def path_pattern(template):
    """The regular expression for the paths that a template allows."""
    pattern = re.escape(template)
    pattern = pattern.replace(re.escape("{subscription}"), GUID_PATTERN)
    for place in ("{group}", "{name}"):
        # One part of a path, and not "." or "..", which would lead to another path.
        pattern = pattern.replace(re.escape(place), r"(?!\.{1,2}(?:/|$))[^/?#]+")
    return re.compile(pattern, re.IGNORECASE)


def next_target(link, path):
    """What to ask for the next page. The link must lead to the same path on the same host."""
    if not isinstance(link, str) or not re.fullmatch(r"[!-~]+", link):
        raise Problem("Azure's link to the next page is not usable")
    parts = urllib.parse.urlsplit(link)
    same_path = urllib.parse.unquote(parts.path).lower() == urllib.parse.unquote(path).lower()
    same_host = parts.scheme == "https" and parts.netloc.lower() in (HOST, f"{HOST}:443")
    if not same_host or not same_path:
        raise Problem("Azure's link to the next page leads to another place")
    return f"{parts.path}?{parts.query}"


def parse_answer(content):
    """The JSON object, or None. Fractions stay decimal, so that no cent is lost."""

    def refuse(_):
        raise ValueError("not a number")

    try:
        answer = json.loads(content, parse_float=Decimal, parse_constant=refuse)
    except (ValueError, RecursionError):
        return None
    return answer if isinstance(answer, dict) else None


def error_code(answer):
    """Azure's short code for the problem, such as AuthorizationFailed, or nothing."""
    error = (answer or {}).get("error")
    code = error.get("code") if isinstance(error, dict) else None
    return code if isinstance(code, str) and re.fullmatch(r"[A-Za-z]{1,64}", code) else ""


def asked_wait(headers):
    """The seconds that Azure asks to wait. Its services have different names for the header."""
    values = [value for name, value in headers.items() if name.lower().endswith("retry-after")]
    return max([int(one) for one in values if re.fullmatch(r"[0-9]{1,6}", one)], default=0)


class Pace:
    """Keeps requests under a limit: at most `count` in any `seconds`, for each pair.

    There is one for all threads, so the limit is that of the whole program.
    """

    def __init__(self, limits):
        self._limits = limits
        self._times = []
        self._held_until = 0
        self.problem = None  # the answer of Azure that asked for the longest wait
        self._lock = threading.Lock()

    def reserve(self):
        """Takes the next free moment, and returns the seconds until then."""
        with self._lock:
            now = time.monotonic()
            free = [
                self._times[-count] + seconds
                for count, seconds in self._limits
                if len(self._times) >= count
            ]
            start = max(now, self._held_until)
            moment = max([start, *free])
            if moment - start > MAX_WAIT:
                raise CostsUsedUp(COSTS_USED_UP)  # only cost requests have such a long limit
            self._times.append(moment)
            return moment - now

    def hold(self, seconds, problem):
        """Azure asked one thread to wait. The others must not send in the meantime."""
        with self._lock:
            until = time.monotonic() + seconds
            if until > self._held_until:
                self._held_until, self.problem = until, problem

    def held(self):
        """The seconds that are left of such a wait."""
        with self._lock:
            left = self._held_until - time.monotonic()
            return left if left > 0.001 else 0  # clocks are not exact


def account_of(token):
    """The ID of the signed-in account, which is in its token, or nothing.

    Only a hash of it is used, so that nobody continues the run of someone else.
    """
    try:
        claims = token.split(".")[1]
        account = json.loads(base64.urlsafe_b64decode(claims + "=" * (-len(claims) % 4)))["oid"]
    except (IndexError, KeyError, TypeError, ValueError):
        return ""
    return account if isinstance(account, str) else ""


class Azure:
    """The only way out of this program: to Azure, and to the Azure CLI for the sign-in."""

    def __init__(self):
        self._tls = ssl.create_default_context()
        self._lock = threading.Lock()
        self._token = None
        self._renew_at = 0
        self.stopped = threading.Event()  # ends the waiting of all threads
        self.reasons = []  # why it was stopped. The first counts, the others follow from it
        self.account = ""  # whose data this is, or nothing if that is not known
        other = Pace(OTHER_PACE)
        self._paces = dict.fromkeys(ALLOWED_CALLS, other)
        self._paces[QUERY_RESOURCES] = Pace(RESOURCE_PACE)
        self._paces[QUERY_COSTS] = Pace(COST_PACE)

    def _sign_in(self):
        """Gets a token from the Azure CLI. Its messages are not shown."""
        try:
            done = subprocess.run(  # noqa: S603 - a fixed list, no shell
                TOKEN_COMMAND,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=120,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise Stop("The Azure CLI did not answer. Run the same command again.") from None
        except OSError:
            raise Stop(
                "The Azure CLI was not found. "
                "Open Cloud Shell in the Azure portal and run it there."
            ) from None
        answer = parse_answer(done.stdout) if done.returncode == 0 else None
        token = (answer or {}).get("accessToken")
        if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9._~+/=-]+", token):
            if self._token:
                raise Stop(
                    "Your Azure sign-in has expired. Sign in again and run the same command."
                )
            raise Stop(
                "No Azure sign-in found. Open Cloud Shell in the Azure portal and run it there, "
                "or run: az login"
            )
        now = time.time()
        # An old Azure CLI gives no expires_on.
        expires = number(answer.get("expires_on"), now, now + 10**6) or now + 1800
        self._token = token
        # Five minutes early, but not before each request when little time is left.
        self._renew_at = max(float(expires) - 300, now + 60)
        account = account_of(token)
        self.account = account and f"{answer.get('tenant')} {account}"

    def _current_token(self, refused=None):
        """The token. `refused` is one that Azure did not accept, so it is replaced."""
        with self._lock:
            if self._token is None or self._token == refused or time.time() >= self._renew_at:
                self._sign_in()
            return self._token

    def stop(self, reason):
        """Ends the work of all threads."""
        self.reasons.append(reason)
        self.stopped.set()

    def wait(self, seconds):
        if self.stopped.wait(seconds):
            raise Stop("Stopped.")

    def _wait_for_turn(self, pace):
        while True:
            if pace.held() > MAX_WAIT:
                raise pace.problem  # nobody waits that long, so it ends like the first
            self.wait(pace.reserve())
            if not pace.held():  # or else another thread was told to wait in the meantime
                return

    def _exchange(self, method, target, data, token):
        """One request and its answer. http.client never follows a redirect."""
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "migrateiq-azure-collector",
        }
        # The scanner warns that Python before 3.4.3 does not check certificates by itself. Here
        # `_tls` always does, and a test makes sure of it.
        # nosemgrep: python.lang.security.audit.httpsconnection-detected.httpsconnection-detected
        connection = http.client.HTTPSConnection(HOST, timeout=TIMEOUT, context=self._tls)
        try:
            connection.request(method, target, body=data, headers=headers)
            answer = connection.getresponse()
            content = bytearray()
            # In pieces, because Python 3.9 takes the memory for the whole limit at once.
            while len(content) <= MAX_ANSWER_BYTES:
                piece = answer.read(CHUNK_BYTES)
                if not piece:
                    break
                content += piece
            return answer.status, answer.headers, content
        finally:
            connection.close()

    def _send(self, call, target, body):
        """Sends a request, again if Azure is busy. Every request goes through here."""
        path = target.split("?")[0]
        if call not in ALLOWED_CALLS or not path_pattern(call[1]).fullmatch(path):
            raise Stop("Stopped: the collector tried a request that is not on its list.")
        data = None if body is None else json.dumps(body).encode()
        pace = self._paces[call]
        tries, waited, refused = 0, 0, None
        while True:
            # Before the wait, because a new sign-in takes time. Requests that wait for it would
            # then all be sent at the same moment.
            token = self._current_token(refused)
            self._wait_for_turn(pace)
            try:
                status, headers, content = self._exchange(call[0], target, data, token)
            except (OSError, http.client.HTTPException):
                status, headers, content = 0, {}, b""
            if len(content) > MAX_ANSWER_BYTES:
                raise Problem("the answer is too large")
            if status == 401 and refused is None:
                refused = token
                continue
            if status == NO_CONTENT:
                raise Problem("Azure has nothing", status)
            answer = parse_answer(content)
            if status == 200 and answer is not None:
                return answer
            code = error_code(answer)
            text = f"HTTP {status} {code}".strip() if status else "no connection"
            # 0 is no connection, and 200 an answer that was cut off.
            if status not in {0, 200, *BUSY}:
                raise Problem(text, status, code)
            tries += 1
            wait = max(asked_wait(headers), 2**tries)
            waited += wait
            if call == QUERY_COSTS and status == 429 and waited > MAX_WAIT:
                raise CostsUsedUp(COSTS_USED_UP)
            problem = Problem(text, status, code)
            # The limits of these are for all subscriptions together. A metric is only of one.
            # Without a limit, as after HTTP 500, the others need not wait.
            limited = status == 429 or asked_wait(headers)
            if limited and call in (QUERY_RESOURCES, QUERY_COSTS):
                pace.hold(wait, problem)
            if tries == MAX_TRIES or waited > MAX_WAIT:
                raise problem
            if wait >= 30:
                say(f"  Azure is busy. Waiting {wait} seconds.")
            self.wait(wait)

    def pages(self, call, places=None, query=None, body=None):
        """The answer, and the next ones as long as Azure gives a link."""
        if call not in ALLOWED_CALLS:
            raise Stop("Stopped: the collector tried a request that is not on its list.")
        quoted = {name: urllib.parse.quote(one, safe="") for name, one in (places or {}).items()}
        path = call[1].format(**quoted)
        query = {**(query or {}), "api-version": ALLOWED_CALLS[call]}
        target = f"{path}?{urllib.parse.urlencode(query, quote_via=urllib.parse.quote)}"
        seen = set()
        while target:
            if target in seen or len(seen) == MAX_PAGES:
                raise Problem("the list does not end")
            seen.add(target)
            page = self._send(call, target, body)
            yield page
            properties = page.get("properties")
            link = page.get("nextLink")
            if not link and isinstance(properties, dict):
                link = properties.get("nextLink")
            target = next_target(link, path) if link else None

    def call(self, call, places=None, query=None, body=None):
        """One answer, for requests whose answers have no pages."""
        return next(self.pages(call, places, query, body))


def check_cloud():
    """Only public Azure is supported. The Azure CLI keeps the name of the cloud in its settings."""
    folder = os.environ.get("AZURE_CONFIG_DIR") or os.path.expanduser("~/.azure")
    settings = configparser.ConfigParser(interpolation=None)
    # If the file is broken, the sign-in decides: public Azure refuses tokens of other clouds.
    with contextlib.suppress(configparser.Error, OSError, ValueError):
        settings.read(os.path.join(folder, "config"), encoding="utf-8")
    saved = settings.get("cloud", "name", fallback="AzureCloud")
    if (os.environ.get("AZURE_CLOUD_NAME") or saved).strip().lower() != "azurecloud":
        raise Stop("Azure Government, Azure in China and other special clouds are not supported.")


# --- Values -----------------------------------------------------------------------------------

# Control characters, invisible formatting, broken halves of characters and line separators.
INVISIBLE = {"Cc", "Cf", "Cs", "Zl", "Zp"}
GUID = re.compile(GUID_PATTERN)


def visible(text):
    return "".join(one for one in text if unicodedata.category(one) not in INVISIBLE)


def clean(value, limit=LONG_TEXT):
    """A text without invisible characters and GUIDs, shortened. None if nothing is left."""
    if not isinstance(value, str):
        return None
    text = unicodedata.normalize("NFC", visible(value))
    return GUID.sub("ID", text).strip()[:limit].strip() or None


def short(value):
    return clean(value, SHORT_TEXT)


def required(value):
    if value is None:
        raise ValueError("a value is missing")
    return value


def region_name(value):
    name = str(value).replace(" ", "").lower()
    if not re.fullmatch(r"[a-z0-9]{1,32}", name):
        raise ValueError("not a region")
    return name


def number(value, low, high):
    """A Decimal in this range, or None. Azure writes some numbers as text."""
    if isinstance(value, bool) or not isinstance(value, (int, str, Decimal)):
        return None
    try:
        found = Decimal(value)
    except InvalidOperation:
        return None
    return found if found.is_finite() and low <= found <= high else None


def whole(value, low, high):
    found = number(value, low, high)
    return None if found is None else int(found)


def real(value, high):
    """A number above 0 for the file, or None."""
    found = number(value, 0, high)
    return round(float(found), 4) or None if found else None


def yes(value):
    return value is True or str(value).lower() == "true"


def time_text(moment):
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_time(value):
    """Azure's time as a datetime, or None. It can have seven digits after the seconds."""
    if not isinstance(value, str):
        return None
    found = re.fullmatch(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?(Z|[+-]\d\d:\d\d)?", value)
    if not found:
        return None
    zone = found[3] or "Z"
    try:
        text = found[1] + ("+00:00" if zone == "Z" else zone)
        moment = datetime.strptime(text, "%Y-%m-%dT%H:%M:%S%z")
        return moment.astimezone(UTC) if moment.year >= 2000 else None  # the year 1 means unknown
    except (ValueError, OverflowError):
        return None


def created(value):
    moment = read_time(value)
    return time_text(moment) if moment else None


def decimal_text(amount):
    """A decimal string: no exponent, at most 12 digits before and 10 after the point."""
    if not amount.is_finite() or abs(amount) >= 10**12:
        raise ValueError("amount out of range")
    text = format(amount.quantize(Decimal("1E-10")), "f").rstrip("0").rstrip(".")
    return "0" if text == "-0" else text


# --- IDs --------------------------------------------------------------------------------------


def resource_names(azure_id):
    """The resource group and the names in one of Azure's IDs, such as
    /subscriptions/../resourceGroups/shop/providers/Microsoft.Sql/servers/sql1/databases/orders
    """
    parts = azure_id.split("/")
    if len(parts) < 9 or len(parts) % 2 == 0 or parts[3].lower() != "resourcegroups":
        return []
    return [parts[4], *parts[8::2]]


class Ids:
    """The IDs of one subscription's resources in the file. Azure's hold the subscription ID."""

    def __init__(self, key, subscription):
        self.key = key
        self._start = f"/subscriptions/{subscription}/".lower()
        self._given = {}  # (list, Azure's ID): ID in the file
        self._taken = set()  # (list, ID in the file)
        self._counts = {}  # (list, ID in the file): the last number that was added to it
        self.listed = {}  # Azure's ID: (list, ID in the file), for what is in the file

    def add(self, name, azure_ids):
        """Gives IDs to resources of the list `name`, in the order of Azure's IDs.

        Two can become equal when GUIDs are replaced. The later ones then get a number.
        """
        for azure_id in sorted(
            {one.lower().rstrip("/") for one in azure_ids if isinstance(one, str)}
        ):
            wanted = self._wanted(azure_id)
            if wanted is None or (name, azure_id) in self._given:
                continue
            found = wanted
            while (name, found) in self._taken:
                self._counts[name, wanted] = self._counts.get((name, wanted), 1) + 1
                found = f"{wanted}-{self._counts[name, wanted]}"
            self._taken.add((name, found))
            self._given[name, azure_id] = found

    def _wanted(self, azure_id):
        """The ID without a number, or None for something else than a resource of ours."""
        names = resource_names(azure_id) if azure_id.startswith(self._start) else []
        parts = [clean(one) for one in names]
        found = "/".join([self.key, *(one or "" for one in parts)])
        return found if parts and all(parts) and len(found) <= ID_TEXT - 8 else None

    def find(self, name, azure_id):
        """The ID in the file, or None. Azure does not always use the same case."""
        return self._given.get((name, azure_id.lower().rstrip("/")))

    def get(self, name, azure_id):
        return required(self.find(name, azure_id))


# --- Lists of resources -----------------------------------------------------------------------


def query(kind, condition="", **fields):
    """A Resource Graph query that asks for these fields and nothing else."""
    wanted = ", ".join(f"{name} = {source}" for name, source in fields.items())
    return (
        f"Resources | where type =~ '{kind}'{condition} | project id, name, location, {wanted} "
        "| order by id asc"
    )


SERVERS = query(
    "microsoft.compute/virtualmachines",
    vmSize="properties.hardwareProfile.vmSize",
    vcpusSet="properties.hardwareProfile.vmSizeProperties.vCPUsAvailable",
    powerState="properties.extended.instanceView.powerState.code",
    osType="properties.storageProfile.osDisk.osType",
    imagePublisher="properties.storageProfile.imageReference.publisher",
    imageOffer="properties.storageProfile.imageReference.offer",
    imageSku="properties.storageProfile.imageReference.sku",
    licenceType="properties.licenseType",
    vmPriority="properties.priority",
    scaleSetId="properties.virtualMachineScaleSet.id",
    createdAt="properties.timeCreated",
)
SQL_ON_SERVERS = query(
    "microsoft.sqlvirtualmachine/sqlvirtualmachines",
    serverId="properties.virtualMachineResourceId",
    sqlEdition="properties.sqlImageSku",
    sqlLicence="properties.sqlServerLicenseType",
)
SCALE_SETS = query(
    "microsoft.compute/virtualmachinescalesets",
    vmSize="sku.name",
    serverCount="sku.capacity",
    vmMode="properties.orchestrationMode",
    osType="properties.virtualMachineProfile.storageProfile.osDisk.osType",
    licenceType="properties.virtualMachineProfile.licenseType",
    vmPriority="properties.virtualMachineProfile.priority",
)
DISKS = query(
    "microsoft.compute/disks",
    diskType="sku.name",
    sizeGib="properties.diskSizeGB",
    diskTier="properties.tier",
    diskIops="properties.diskIOPSReadWrite",
    diskThroughput="properties.diskMBpsReadWrite",
    diskState="properties.diskState",
    attachedTo="managedBy",
    sharedBy="properties.shareInfo",
    createdAt="properties.timeCreated",
)
SQL_DATABASES = query(
    "microsoft.sql/servers/databases",
    " and name !~ 'master'",  # Azure's own, on every server
    skuName="sku.name",
    skuTier="sku.tier",
    skuCapacity="sku.capacity",
    poolId="properties.elasticPoolId",
    dbState="properties.status",
    maxBytes="properties.maxSizeBytes",
    copyType="properties.secondaryType",
    zoneRedundant="properties.zoneRedundant",
    standbys="properties.highAvailabilityReplicaCount",
    licenceType="properties.licenseType",
    createdAt="properties.creationDate",
)
SQL_POOLS = query(
    "microsoft.sql/servers/elasticpools",
    skuName="sku.name",
    skuTier="sku.tier",
    skuCapacity="sku.capacity",
    dbState="properties.state",
    maxBytes="properties.maxSizeBytes",
    zoneRedundant="properties.zoneRedundant",
    standbys="properties.highAvailabilityReplicaCount",
    licenceType="properties.licenseType",
    createdAt="properties.creationDate",
)
SQL_MANAGED_INSTANCES = query(
    "microsoft.sql/managedinstances",
    skuName="sku.name",
    skuTier="sku.tier",
    vCores="properties.vCores",
    dbState="properties.state",
    storageGib="properties.storageSizeInGB",
    storageIops="properties.storageIOps",
    zoneRedundant="properties.zoneRedundant",
    licenceType="properties.licenseType",
    createdAt="properties.createTime",
)


def flexible_servers(kind, **more):
    return query(
        kind,
        skuName="sku.name",
        skuTier="sku.tier",
        dbState="properties.state",
        dbVersion="properties.version",
        storageGib="properties.storage.storageSizeGB",
        storageIops="properties.storage.iops",
        standbyMode="properties.highAvailability.mode",
        **more,
    )


POSTGRESQL_SERVERS = flexible_servers(
    "microsoft.dbforpostgresql/flexibleservers", clusterNodes="properties.cluster.clusterSize"
)
MYSQL_SERVERS = flexible_servers("microsoft.dbformysql/flexibleservers")
STORAGE_ACCOUNTS = query(
    "microsoft.storage/storageaccounts",
    accountKind="kind",
    skuName="sku.name",
    accessTier="properties.accessTier",
    dataLake="properties.isHnsEnabled",
)


def read_rows(azure, subscription, text):
    """All rows of a Resource Graph query. A list that Azure cut short is an error."""
    rows = {}
    options = {"resultFormat": "objectArray", "$top": 1000}
    for _ in range(MAX_PAGES):
        body = {"subscriptions": [subscription], "query": text, "options": options}
        page = azure.call(QUERY_RESOURCES, body=body)
        for row in page["data"]:
            rows[row["id"].lower()] = row
        token = page.get("$skipToken")
        if not token:
            if yes(page.get("resultTruncated")) or len(rows) != page["totalRecords"]:
                raise Problem("Azure gave an incomplete list")
            return list(rows.values())
        options = {**options, "$skipToken": token}
    raise Problem("the list does not end")


def base(row, ids, name):
    """The fields that all lists have."""
    return {
        "id": ids.get(name, row["id"]),
        "name": required(clean(row["name"].split("/")[-1])),
        "region": region_name(row["location"]),
    }


def machine(row):
    """What servers and scale sets have in common. fill_sizes completes it."""
    os_type = str(row.get("osType")).lower()
    licence = short(row.get("licenceType"))
    return {
        "size": required(short(row.get("vmSize"))),
        "vcpus": None,
        "memory_gib": None,
        "architecture": None,
        "gpus": 0,
        "os": os_type if os_type in ("windows", "linux") else "unknown",
        "licence": None if licence and licence.lower() == "none" else licence,
        "spot": str(row.get("vmPriority")).lower() in ("spot", "low"),
    }


POWER_STATES = {
    "powerstate/running": "running",
    "powerstate/stopped": "stopped",
    "powerstate/deallocated": "deallocated",
}


def image_name(row):
    """Such as Canonical/ubuntu-24_04/server, or None if it is not from the Marketplace."""
    parts = [clean(row.get(name)) for name in ("imagePublisher", "imageOffer", "imageSku")]
    if not all(parts) or "/" in "".join(parts) or len("/".join(parts)) > LONG_TEXT:
        return None
    return "/".join(parts)


def server(row, ids):
    return {
        **base(row, ids, "servers"),
        **machine(row),
        "vcpus": whole(row.get("vcpusSet"), 1, 10_000),  # when the customer uses fewer
        "state": POWER_STATES.get(str(row.get("powerState")).lower(), "other"),
        "image": image_name(row),
        "sql_edition": None,
        "sql_licence": None,
        "scale_set": bool(row.get("scaleSetId")),
        "created_at": created(row.get("createdAt")),
        "cpu": None,
        "memory": None,
    }


def scale_set(row, ids):
    return {
        **base(row, ids, "scale_sets"),
        **machine(row),
        "count": required(whole(row.get("serverCount"), 0, 10_000)),
    }


def attachments(row):
    """[(list, Azure's ID)] of the servers and uniform scale sets that a disk is attached to."""
    shared = row.get("sharedBy")
    shared = shared if isinstance(shared, list) else []
    found = []
    for one in [
        row.get("attachedTo"),
        *(one.get("vmUri") for one in shared if isinstance(one, dict)),
    ]:
        parts = one.split("/") if isinstance(one, str) else []
        kind = "/".join(parts[6:8]).lower()
        if kind == "microsoft.compute/virtualmachines":
            found.append(("servers", one))
        elif kind == "microsoft.compute/virtualmachinescalesets":
            # Azure names one server of the set, which has no entry of its own.
            found.append(("scale_sets", "/".join(parts[:9])))
    return found


def disk(row, ids):
    if row.get("diskType") not in DISK_TYPES:
        raise ValueError("an unknown type of disk")
    # A server in another subscription has no ID.
    servers = {ids.find(name, one) for name, one in attachments(row)} - {None}
    return {
        **base(row, ids, "disks"),
        "type": row["diskType"],
        "size_gib": required(whole(row.get("sizeGib"), 1, 1_000_000)),
        "tier": short(row.get("diskTier")),
        "iops": whole(row.get("diskIops"), 0, 10_000_000),
        "throughput_mibps": whole(row.get("diskThroughput"), 0, 10_000_000),
        "state": required(short(row.get("diskState"))).lower(),
        "attached_to": sorted(servers),
        "created_at": created(row.get("createdAt")),
    }


def database(row, ids, kind):
    """The fields that all kinds have, with the values for "does not apply"."""
    state = short(row.get("dbState"))
    licence = row.get("licenceType")
    return {
        **base(row, ids, "databases"),
        "kind": kind,
        "pool_id": None,
        "state": state.lower() if state else None,
        "engine_version": short(row.get("dbVersion")),
        "sku": required(short(row.get("skuName"))),
        "tier": required(short(row.get("skuTier"))),
        "capacity": None,
        "capacity_unit": None,
        "serverless": False,
        "memory_gib": None,
        "storage_gib": storage(row.get("storageGib")),
        "iops": whole(row.get("storageIops"), 0, 10_000_000),
        "high_availability": yes(row.get("zoneRedundant")),
        "replicas": 0,
        "nodes": 1,
        "licence": licence if licence in ("LicenseIncluded", "BasePrice") else None,
        "created_at": created(row.get("createdAt")),
    }


def storage(gib):
    found = number(gib, 0, 1_000_000)
    return None if found is None else round(float(found), 2)


# The tiers of SQL databases and pools, and what their capacity counts.
CAPACITY_UNITS = {
    "generalpurpose": "vcores",
    "businesscritical": "vcores",
    "hyperscale": "vcores",
    # Not those of a data warehouse, whose DWU cannot be compared with these.
    "basic": "dtus",
    "standard": "dtus",
    "premium": "dtus",
}


def sql(row, ids, kind):
    """A SQL database or an elastic pool."""
    found = database(row, ids, kind)
    if row.get("poolId"):
        found["pool_id"] = ids.get("databases", row["poolId"])
    else:
        found.update(capacity(row.get("skuCapacity"), CAPACITY_UNITS.get(found["tier"].lower())))
    # Such as GP_S_Gen5
    found["serverless"] = "_s_" in found["sku"].lower()
    # Azure gives -1 when there is no limit, as in Hyperscale. A named replica has no storage of
    # its own.
    size = number(row.get("maxBytes"), 0, 10**18)
    named = str(row.get("copyType")).lower() == "named"
    found["storage_gib"] = None if size is None or named else storage(size / GIB)
    # The other tiers include their standbys in the price. A pool has them for its databases.
    if found["tier"].lower() == "hyperscale" and not row.get("poolId"):
        found["replicas"] = whole(row.get("standbys"), 0, 100) or 0
        found["high_availability"] = found["high_availability"] or found["replicas"] > 0
    return found


def capacity(value, unit):
    amount = real(value, 1_000_000)
    known = amount is not None and unit is not None
    return {"capacity": amount if known else None, "capacity_unit": unit if known else None}


def sql_pool(row, ids):
    return sql(row, ids, "sql_pool")


def sql_database(row, ids):
    return sql(row, ids, "sql_database")


def managed_instance(row, ids):
    found = database(row, ids, "sql_managed_instance")
    return {**found, **capacity(row.get("vCores"), "vcores")}


def flexible_server(row, ids, kind):
    """PostgreSQL or MySQL. vCPU and memory are looked up later, by the size of the server."""
    found = database(row, ids, kind)
    found["high_availability"] = str(row.get("standbyMode")).lower() in (
        "zoneredundant",
        "samezone",
    )
    return found


def postgresql(row, ids):
    found = flexible_server(row, ids, "postgresql")
    if row.get("clusterNodes"):
        found["nodes"] = required(whole(row["clusterNodes"], 1, MAX_NODES))
    return found


def mysql(row, ids):
    return flexible_server(row, ids, "mysql")


def storage_account(row, ids):
    return {
        **base(row, ids, "storage_accounts"),
        "kind": required(short(row.get("accountKind"))),
        "sku": required(short(row.get("skuName"))),
        "default_tier": short(row.get("accessTier")),
        "data_lake": yes(row.get("dataLake")),
        # An account for files only has no blobs. The others are measured later.
        "blobs": [] if row["accountKind"].lower() == "filestorage" else None,
    }


# --- Sizes ------------------------------------------------------------------------------------


def read_sizes(azure, subscription, region):
    """{size in lower case: vCPU, memory, processor and GPUs} of a region."""
    sizes = {}
    pages = azure.pages(
        LIST_SIZES,
        {"subscription": subscription},
        {"$filter": f"location eq '{region}'"},
    )
    for page in pages:
        for one in page["value"]:
            if one.get("resourceType") != "virtualMachines":
                continue
            about = {item["name"]: item["value"] for item in one.get("capabilities") or []}
            vcpus = whole(about.get("vCPUs"), 1, 10_000)
            # Lower than vCPUs for sizes such as Standard_E8-2s_v5.
            vcpus = whole(about.get("vCPUsAvailable"), 1, 10_000) or vcpus
            memory = real(about.get("MemoryGB"), 100_000)
            architecture = str(about.get("CpuArchitectureType")).lower()
            if vcpus and memory:
                gpus = number(about.get("GPUs"), 0, 100) or 0
                sizes[one["name"].lower()] = {
                    "vcpus": vcpus,
                    "memory_gib": memory,
                    "architecture": architecture if architecture in ("x64", "arm64") else None,
                    "gpus": int(gpus) + (gpus % 1 > 0),  # a part of a GPU counts as one
                }
    if not sizes:
        raise Problem("the list of sizes is empty")
    return sizes


def fill_sizes(azure, subscription, saved_sizes, data, part):
    """The lists are the same for all subscriptions, so each region is read once in a run."""
    machines = data["servers"] + data["scale_sets"]
    databases = [one for one in data["databases"] if one["kind"] in ("postgresql", "mysql")]
    sizes = {}
    for region in sorted({one["region"] for one in machines + databases}):
        found = part("sizes", saved_sizes.read, region, read_sizes, azure, subscription, region)
        sizes[region] = found or {}
    saved_sizes.save()
    for one in machines:
        fewer = one["vcpus"]
        size = sizes[one["region"]].get(one["size"].lower())
        one.update(size or {"vcpus": None})
        if size and fewer:
            one["vcpus"] = min(fewer, size["vcpus"])
    for one in databases:
        size = sizes[one["region"]].get(one["sku"].lower())
        if size:
            one["memory_gib"] = size["memory_gib"]
            one.update(capacity(size["vcpus"], "vcores"))


# --- Metrics ----------------------------------------------------------------------------------


def time_series(answer, metric):
    """[(dimensions, [(time, average)])] of one metric. Points without data are left out."""
    found = []
    for one in answer["value"]:
        if one["name"]["value"].lower() != metric.lower():
            continue
        if one.get("errorCode", "Success") != "Success":
            raise Problem("Azure gave an error for a metric")
        for series in one.get("timeseries") or []:
            about = series.get("metadatavalues") or []
            dimensions = {item["name"]["value"].lower(): item["value"] for item in about}
            points = [
                (point["timeStamp"], value)
                for point in series.get("data") or []
                for value in [number(point.get("average"), 0, 10**18)]
                if value is not None
            ]
            found.append((dimensions, points))
    return found


def usage(values):
    """Usage from averages of a quarter of an hour, or None without any."""
    if not values:
        return None
    values = sorted(min(max(float(one), 0.0), 100.0) for one in values)
    return {
        "hours": min((len(values) + 3) // 4, USAGE_DAYS * 24),
        "average": round(sum(values) / len(values), 4),
        # 95th percentile, nearest rank
        "p95": round(values[(95 * len(values) + 99) // 100 - 1], 4),
        "maximum": round(values[-1], 4),
    }


def places(azure_id):
    parts = azure_id.split("/")
    return {"subscription": parts[2], "group": parts[4], "name": parts[8]}


def read_usage(azure, azure_id, now):
    """CPU and memory of a server in the last 14 days."""
    end = now.replace(minute=0, second=0, microsecond=0)
    start = end - timedelta(days=USAGE_DAYS)

    def ask(metrics):
        wanted = {
            "timespan": f"{time_text(start)}/{time_text(end)}",
            "interval": "PT15M",
            "metricnames": metrics,
            "aggregation": "Average",
        }
        return azure.call(READ_SERVER_METRICS, places(azure_id), wanted)

    try:
        answer = ask("Percentage CPU,Available Memory Percentage")
    except Problem as problem:
        if problem.status != 400:
            raise
        answer = ask("Percentage CPU")  # perhaps this server has no figure for memory

    def averages(metric):
        return [value for _, points in time_series(answer, metric) for _, value in points]

    return {
        "cpu": usage(averages("Percentage CPU")),
        "memory": usage([100 - value for value in averages("Available Memory Percentage")]),
    }


def read_blobs(azure, azure_id, now):
    """The size of the blobs of an account in each tier: the newest figure of the last days."""
    end = now.replace(minute=0, second=0, microsecond=0)
    wanted = {
        "timespan": f"{time_text(end - timedelta(days=3))}/{time_text(end)}",
        "interval": "PT1H",
        "metricnames": "BlobCapacity",
        "aggregation": "Average",
        "$filter": "Tier eq '*'",
        "top": "50",  # without it, Azure gives ten tiers
    }
    answer = azure.call(READ_BLOB_METRICS, places(azure_id), wanted)
    newest = []
    for dimensions, points in time_series(answer, "BlobCapacity"):
        known = [(read_time(when), value) for when, value in points if read_time(when)]
        if known:
            when, value = max(known)
            newest.append((when, short(dimensions.get("tier")) or "unknown", value))
    if not newest:
        return {"blobs": None}  # no figure is not the same as no data
    # A tier that was emptied can stop reporting. Its last size must not count.
    oldest = max(when for when, _, _ in newest) - timedelta(days=1)
    tiers = {}
    for when, tier, value in newest:
        if when >= oldest:
            tiers[tier] = tiers.get(tier, 0) + value
    return {
        "blobs": [
            {"tier": tier, "size_bytes": required(whole(size, 0, 10**18))}
            for tier, size in sorted(tiers.items())
        ]
    }


def for_each(azure, saved, what, azure_ids, read, now):
    """Runs read(azure, azure_id, now) for each that was not read yet, a few at a time."""
    waiting = [one for one in azure_ids if one not in saved.steps]
    # From the end. Those that failed in an earlier run are the last.
    waiting.sort(key=lambda one: one not in saved.missed)
    total = len(waiting)
    failed, in_a_row, stops = [], [], []

    def work():
        while len(in_a_row) < MAX_FAILURES and not stops:
            try:
                azure_id = waiting.pop()
            except IndexError:
                return
            try:
                saved.read(azure_id, read, azure, azure_id, now)
                in_a_row.clear()
            except Stop as stop:
                stops.append(stop)
            except Exception as error:
                if isinstance(error, Problem) and error.status == NOT_FOUND:
                    saved.steps[azure_id] = {}  # deleted since the list was read: no figures
                    in_a_row.clear()
                    continue
                failed.append(error)
                in_a_row.append(error)
                saved.missed.add(azure_id)

    # As daemons, they do not keep the program running when it is stopped.
    threads = [threading.Thread(target=work, daemon=True) for _ in range(min(THREADS, total))]
    shown = 500
    try:
        for thread in threads:
            thread.start()
        while not stops:
            running = [thread for thread in threads if thread.is_alive()]
            if not running:
                break
            running[0].join(0.2)
            if total - len(waiting) >= shown:
                say(f"  {shown} of {total} {what}")
                saved.save()
                shown += 500
    except BaseException as error:  # Ctrl+C too
        azure.stop(error)
        raise
    if stops:
        azure.stop(stops[0])
        raise stops[0]
    if failed:
        more = f". {len(waiting)} were not tried" if waiting else ""
        raise Problem(f"{len(failed)} {what} without an answer: {reason(failed[0])}{more}")


# --- Costs ------------------------------------------------------------------------------------

LINES = ("ServiceName", "ResourceLocation")
CHARGES = ("ChargeType", "PricingModel")
RESOURCES = ("ResourceId", "MeterCategory")
# The names of the sums. The second is Azure's figure in USD, which not every contract has.
WITH_USD = ("Cost", "CostUSD")
WITHOUT_USD = ("PreTaxCost",)
UNASSIGNED = "unassigned"
# Codes that mean "not allowed", in case they come with another number than 401 or 403.
DENIED_CODES = {
    "AccountCostDisabled",
    "BillingAccessDenied",
    "DepartmentCostDisabled",
    "IndirectCostDisabled",
    "RBACAccessDenied",
}


def last_month(now):
    """The first and the last day of the month before."""
    last = now.date().replace(day=1) - timedelta(days=1)
    return last.replace(day=1), last


def cost_rows(azure, subscription, month, groups, sums):
    """[(first group, second group, amount, USD or None, currency)] for the whole month."""
    body = {
        "type": "AmortizedCost",
        "timeframe": "Custom",
        "timePeriod": {"from": f"{month[0]}T00:00:00Z", "to": f"{month[1]}T23:59:59Z"},
        "dataset": {
            "granularity": "None",
            "aggregation": {f"total{one}": {"name": one, "function": "Sum"} for one in sums},
            "grouping": [{"type": "Dimension", "name": one} for one in groups],
        },
    }
    rows, pages = [], []
    try:
        for page in azure.pages(QUERY_COSTS, {"subscription": subscription}, body=body):
            pages.append(page)
    except Problem as problem:
        if problem.status == NO_CONTENT and not pages:
            return []
        raise
    for page in pages:
        found = page.get("properties") or {}
        columns, values = found.get("columns"), found.get("rows")
        if not isinstance(columns, list) or not isinstance(values, list):
            raise Problem("Azure's answer has another form than expected")
        if not values:
            continue
        columns = [one["name"].lower() for one in columns]

        def column(name, columns=columns):
            """Azure may name a sum as the column or as we called it."""
            for one in (name.lower(), f"total{name}".lower()):
                if one in columns:
                    return columns.index(one)
            return None

        wanted = [column(one) for one in (*groups, sums[0], "Currency")]
        if None in wanted:
            raise Problem("Azure's answer has other columns than expected")
        usd = column("CostUSD")
        for row in values:
            first, second, amount, currency = (row[one] for one in wanted)
            in_usd = None if usd is None else money(row[usd])
            rows.append((first, second, required(money(amount)), in_usd, currency))
    return rows


def money(value):
    return number(value, -(10**12), 10**12)


def check_total(what, rows, lines):
    """A query that misses something must not give a total that is silently too low."""
    for place in (2, 3):
        if any(row[place] is None for row in rows + lines):
            continue
        expected = sum(row[place] for row in lines)
        difference = abs(sum(row[place] for row in rows) - expected)
        if difference > max(Decimal(1), abs(expected) / 100):
            raise Problem(f"the costs by {what} do not add up to the total")


def add_up(rows, names, key, with_usd):
    """One entry for each key. `key` gives the texts for `names` from the two groups of a row."""
    sums = {}
    for first, second, amount, usd, _ in rows:
        found = sums.setdefault(key(first, second), [Decimal(0), Decimal(0)])
        found[0] += amount
        found[1] += usd if with_usd else 0
    return [
        {
            **{name: texts[place] for place, name in enumerate(names)},
            "amount": decimal_text(sums[texts][0]),
            "usd": decimal_text(sums[texts][1]) if with_usd else None,
        }
        for texts in sorted(sums, key=lambda texts: [one or "" for one in texts])
    ]


def long_name(value):
    return clean(value) or UNASSIGNED


def short_name(value):
    return short(value) or UNASSIGNED


def all_cost_rows(azure, subscription, month, sums):
    """The whole month three times, each time in other groups. They must add up to the same."""
    lines = cost_rows(azure, subscription, month, LINES, sums)
    if not lines:
        return {"status": "no_data"}
    charges = cost_rows(azure, subscription, month, CHARGES, sums)
    resources = cost_rows(azure, subscription, month, RESOURCES, sums)
    check_total("kind of charge", charges, lines)
    check_total("resource", resources, lines)
    currencies = {str(row[4]).upper() for row in lines + charges + resources}
    if len(currencies) > 1:
        raise Problem("the bill is in more than one currency")
    currency = currencies.pop()
    if not re.fullmatch(r"[A-Z]{3}", currency):
        raise Problem("the currency is not known")
    return {
        "status": "available",
        "currency": currency,
        "lines": lines,
        "charges": charges,
        "resources": resources,
    }


def read_cost(azure, subscription, now):
    """The rows of Azure, or the status that says why there are none."""
    month = last_month(now)
    try:
        try:
            return all_cost_rows(azure, subscription, month, WITH_USD)
        except Problem as problem:
            if problem.status != 400 or problem.code in DENIED_CODES:
                raise
            return all_cost_rows(azure, subscription, month, WITHOUT_USD)
    except Problem as problem:
        if problem.status in (401, 403) or problem.code in DENIED_CODES:
            return {"status": "denied", "reason": str(problem)}
        raise


def without_cost(status):
    return {
        "status": status,
        "month": None,
        "currency": None,
        "lines": [],
        "charges": [],
        "resources": [],
    }


def cost_lists(found, ids, now, name):
    """The costs of a subscription as they go into the file."""
    # An earlier run may have saved the amounts, which are then texts.
    rows = {
        name: [(*row[:2], money(row[2]), money(row[3]), None) for row in found[name]]
        for name in COST_LIMITS
    }
    with_usd = all(row[3] is not None for name in rows for row in rows[name])

    def line(service, region):
        return long_name(service), long_name(region)

    def charge(kind, pricing):
        return short_name(kind), short_name(pricing)

    def resource(azure_id, category):
        known = ids.listed.get(str(azure_id).lower().rstrip("/"), (None, None))
        return (*known, long_name(category))

    resources = add_up(rows["resources"], RESOURCE_COST, resource, with_usd)
    if len(resources) > COST_LIMITS["resources"]:
        categories = {one["category"] for one in resources}
        say(f"  {name}: More than {COST_LIMITS['resources']} costs of resources. {FOLDED}")
        resources = fold(resources, max(COST_LIMITS["resources"] - len(categories), 0))
    return {
        "status": "available",
        "month": last_month(now)[0].strftime("%Y-%m"),
        "currency": found["currency"],
        "lines": add_up(rows["lines"], ("service", "region_name"), line, with_usd),
        "charges": add_up(rows["charges"], ("charge", "pricing"), charge, with_usd),
        "resources": resources,
    }


RESOURCE_COST = ("list", "id", "category")
FOLDED = "The smallest are added up without the name of the resource. The total is the same."


def fold(entries, keep):
    """Costs of resources, in which only the `keep` largest still name the resource."""
    named = [place for place, one in enumerate(entries) if one["id"]]
    named.sort(key=lambda place: -abs(Decimal(entries[place]["amount"])))
    kept = set(named[:keep])
    rows = [
        (
            (one["list"], one["id"]) if place in kept else (None, None),
            one["category"],
            Decimal(one["amount"]),
            money(one["usd"]),
            None,
        )
        for place, one in enumerate(entries)
    ]
    with_usd = all(row[3] is not None for row in rows)
    return add_up(rows, RESOURCE_COST, lambda known, category: (*known, category), with_usd)


def commitments_without_cost(cost):
    """Pay-as-you-go accounts get neither the purchase of a commitment nor its share of a cost.

    A single charge near zero is normal: the unused part of a fully used reservation.
    """
    sums = {}
    for one in cost["charges"]:
        if one["pricing"] in ("Reservation", "SavingsPlan"):
            sums[one["pricing"]] = sums.get(one["pricing"], 0) + Decimal(one["amount"])
    return any(abs(amount) < 1 for amount in sums.values())


# --- One subscription -------------------------------------------------------------------------


def convert(rows, ids, make):
    """[(Azure's ID, item)] and how many were left out because a value was not usable."""
    found, odd = [], 0
    for row in rows:
        try:
            found.append((row["id"], make(row, ids)))
        except (AttributeError, KeyError, TypeError, ValueError):
            odd += 1
    return found, odd


def add_sql_editions(rows, servers):
    """SQL Server on servers, from Azure's own list of them."""
    by_id = {azure_id.lower(): one for azure_id, one in servers}
    for row in rows:
        one = by_id.get(str(row.get("serverId")).lower())
        edition = short(row.get("sqlEdition"))
        if edition and edition.lower() == "unknown":
            edition = None
        licence = str(row.get("sqlLicence")).upper()
        licence = licence if licence in ("PAYG", "AHUB", "DR") else None
        if one:
            one["sql_edition"] = edition or ("unknown" if licence else None)
            one["sql_licence"] = licence


def uniform_scale_set(row, ids):
    """None for a "flexible" one, because its servers are in the list of servers."""
    flexible = str(row.get("vmMode")).lower() == "flexible"
    return None if flexible else scale_set(row, ids)


def read_subscription(azure, saved, key, name, subscription, now):
    """Reads one subscription. What an earlier run read is in `saved`, and is not read again.

    Returns the function that adds the sizes. It gives everything as it goes into the file, and
    whether all could be read. It must be called for one subscription after the other: a list of
    sizes comes from the first that can read it, and not from the fastest.
    """
    unread, failures = set(), []
    ids = Ids(key, subscription)

    def part(what, read, *args):
        """Runs one part. If it fails, notes it, tells the customer and continues."""
        try:
            return read(*args)
        except Stop:
            raise
        except Exception as error:
            unread.add(what)
            failures.append(what)
            say(f"  {name}: Could not read {what.replace('_', ' ')} ({reason(error)})")
            return None

    def rows_of(what, text):
        return part(what, saved.read, text, read_rows, azure, subscription, text) or []

    def listed(what, *queries):
        """[(Azure's ID, item)] of all queries, each with the function that makes an item."""
        found = []
        read = [(rows_of(what, text), make) for text, make in queries]
        ids.add(what, [row["id"] for rows, _ in read for row in rows])
        # After those of the list itself, because these may not be in the file.
        ids.add(
            "databases", [row["poolId"] for rows, _ in read for row in rows if row.get("poolId")]
        )
        attached = [one for rows, _ in read for row in rows for one in attachments(row)]
        for other in ("servers", "scale_sets"):
            ids.add(other, [azure_id for kind, azure_id in attached if kind == other])
        for rows, make in read:
            items, odd = convert(rows, ids, make)
            found += [item for item in items if item[1]]
            if odd:
                unread.add(what)
                text = f"Left out {odd} of the {what.replace('_', ' ')}: a value is not usable"
                say(f"  {name}: {text}")
        for azure_id, one in found:
            ids.listed[azure_id.lower()] = (what, one["id"])
        return found

    servers = listed("servers", (SERVERS, server))
    if servers:
        part("servers", add_sql_editions, rows_of("servers", SQL_ON_SERVERS), servers)
    accounts = listed("storage_accounts", (STORAGE_ACCOUNTS, storage_account))
    found = {
        "servers": servers,
        "scale_sets": listed("scale_sets", (SCALE_SETS, uniform_scale_set)),
        "disks": listed("disks", (DISKS, disk)),
        "databases": listed(
            "databases",
            (SQL_POOLS, sql_pool),
            (SQL_DATABASES, sql_database),
            (SQL_MANAGED_INSTANCES, managed_instance),
            (POSTGRESQL_SERVERS, postgresql),
            (MYSQL_SERVERS, mysql),
        ),
        "storage_accounts": accounts,
    }
    data = {name: [one for _, one in items] for name, items in found.items()}
    check_limits(data, LIMITS)

    # The costs first. They take little time and matter most.
    # Those of the first days of a month are not used later, when they are final.
    step = "cost, not final" if now.day <= LAST_DAY_OF_CHANGES else "cost"
    found = part("cost", saved.read, step, read_cost, azure, subscription, now)
    status = found["status"] if found else "error"
    if status == "available":
        cost = part("cost", cost_lists, found, ids, now, name) or without_cost("error")
    else:
        cost = without_cost(status)
    if status == "denied":
        unread.add("cost")
        failures.append("cost")
        del saved.steps[step]  # the next run asks again
        say(f"  {name}: You may not see the costs ({found['reason']})")
    elif status == "no_data":
        say(f"  {name}: Azure has no costs for last month")
    saved.save()

    running = {azure_id: one for azure_id, one in servers if one["state"] == "running"}
    with_blobs = {azure_id: one for azure_id, one in accounts if one["blobs"] is None}
    say(f"  {name}: Metrics of {len(running)} servers and {len(with_blobs)} storage accounts")
    what = f"servers of {name}"
    part("usage", for_each, azure, saved, what, running, read_usage, now)
    what = f"storage accounts of {name}"
    part("storage_accounts", for_each, azure, saved, what, with_blobs, read_blobs, now)
    for azure_id, one in [*running.items(), *with_blobs.items()]:
        one.update(saved.steps.get(azure_id, {}))
    saved.save()

    def finish(saved_sizes):
        fill_sizes(azure, subscription, saved_sizes, data, part)
        for items in data.values():
            items.sort(key=lambda one: one["id"])
        about = {"key": key, "name": name, "unread": sorted(unread), "cost": cost}
        return {"subscriptions": [about], **data}, not failures

    return finish


# --- Files ------------------------------------------------------------------------------------


def check_limit(what, items, limit):
    if len(items) > limit:
        raise TooLarge(
            f"There are {len(items)} {what}, more than the {limit} the file can hold. "
            "No file was written. Choose fewer subscriptions with --subscription, "
            "or contact MigrateIQ."
        )


def check_limits(lists, limits):
    for name, limit in limits.items():
        check_limit(name.replace("_", " "), lists[name], limit)


def check_all_limits(result):
    check_limits(result, LIMITS)
    for one in result["subscriptions"]:
        for name, limit in COST_LIMITS.items():
            check_limit(f"costs in the list of {name}", one["cost"][name], limit)
    for one in result["disks"]:
        check_limit("servers on one disk", one["attached_to"], MAX_ATTACHMENTS)
    for one in result["storage_accounts"]:
        check_limit("tiers in one storage account", one["blobs"] or [], MAX_TIERS)


def count_parts(value):
    """How many objects and lists there are, and how many commas they need."""
    if not isinstance(value, (dict, list)):
        return 0, 0
    inside = [count_parts(one) for one in (value.values() if isinstance(value, dict) else value)]
    return (
        1 + sum(one[0] for one in inside),
        max(len(inside) - 1, 0) + sum(one[1] for one in inside),
    )


def encoded(value):
    # Decimals become texts. Only what is kept for a later run has them.
    return json.dumps(value, allow_nan=False, separators=(",", ":"), default=str).encode()


def fitting(inventory):
    """The content of the file. If it is too large, fewer costs name their resource."""
    costs = [one["cost"] for one in inventory["subscriptions"]]
    full = [cost["resources"] for cost in costs]
    for tenths in range(10, -1, -1):
        if tenths < 10:
            for place, cost in enumerate(costs):
                cost["resources"] = fold(full[place], len(full[place]) * tenths // 10)
        data = encoded(inventory)
        containers, commas = count_parts(inventory)
        if len(data) <= MAX_FILE_BYTES and containers <= MAX_CONTAINERS and commas <= MAX_COMMAS:
            if tenths < 10:
                say(f"The file would be too large with all costs of resources. {FOLDED}")
            return data
    raise TooLarge(
        "The result is larger than MigrateIQ accepts. No file was written. "
        "Choose fewer subscriptions with --subscription."
    )


def write_private(path, data):
    """Write a file in one step, readable only by this user."""
    handle, temporary = tempfile.mkstemp(dir=os.path.dirname(path))  # creates it with mode 0600
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(data)
        os.replace(temporary, path)
    except BaseException:
        os.unlink(temporary)
        raise


def fingerprint(*texts):
    return hashlib.sha256(":".join(["migrateiq", *texts]).lower().encode()).hexdigest()


def expiry(started):
    """How long saved data can be used: a day, but the costs are those of the month before."""
    next_month = (started.replace(day=1) + timedelta(days=32)).replace(day=1)
    return min(
        started + timedelta(hours=CACHE_HOURS),
        next_month.replace(hour=0, minute=0, second=0),
    )


class Cache:
    """The private folder for what was read, so that a run that was cut off can continue."""

    def __init__(self, folder, account, now):
        self._folder = folder
        self._account = account
        self._started = now  # of the first run that saved something here
        self._used = set()
        self._usable = False  # this folder, for this account
        self._full = False  # no more is saved after a failure
        self._lock = threading.Lock()
        try:
            new = self._make()
            found = os.lstat(folder)
            private = stat.S_ISDIR(found.st_mode) and not found.st_mode & 0o077
            if not account or not private or found.st_uid != os.getuid():
                if new:
                    os.rmdir(folder)
                why = "cannot be private here" if account else "cannot be tied to your account"
                say(f"The folder {os.path.basename(folder)} {why}, so nothing is kept in")
                say("between. If the run is cut off, it starts from the beginning.")
                return
            self._usable = True
            started = self._read_start(now)
            if started:
                self._started = started
                return
            shutil.rmtree(folder)  # too old, or of another version
            self._make()
        except OSError:
            raise Stop(
                "The collector cannot write in this folder. Run it in your own folder: cd ~"
            ) from None
        self._write("start.json", {"version": VERSION, "started_at": time_text(now)})

    def _make(self):
        try:
            os.mkdir(self._folder, 0o700)
        except FileExistsError:
            return False
        return True

    def _read(self, name):
        try:
            with open(os.path.join(self._folder, name), encoding="utf-8") as file:
                found = json.load(file)
        except (OSError, ValueError):
            return {}
        return found if isinstance(found, dict) else {}

    def _read_start(self, now):
        found = self._read("start.json")
        started = read_time(found.get("started_at"))
        usable = started and found.get("version") == VERSION and started <= now < expiry(started)
        return started if usable else None

    def _write(self, name, value):
        try:
            write_private(os.path.join(self._folder, name), encoded(value))
        except OSError:
            self._full = True
            say("  What was read cannot be kept for a later run. Is the disk full?")

    def open(self, what):
        """The steps that were saved for one subscription, by this account."""
        name = fingerprint(self._account, what)[:32] + ".json"
        self._used.add(name)
        return Saved(self, name, self._read(name) if self._usable else {})

    def save(self, name, value):
        with self._lock:
            if self._usable and not self._full:
                self._write(name, value)

    def advice(self):
        if not self._usable:
            return "What was read is not kept. The same command starts from the beginning."
        if self._full:
            return "Not everything that was read is kept. The same command reads the rest again."
        until = expiry(self._started).strftime("%Y-%m-%d %H:%M UTC")
        return (
            f"What was read is kept until {until}. The same command does not read it again.\n"
            "If you get more rights to see resources, first delete the folder\n"
            f"{os.path.basename(self._folder)}, because the lists from before are kept in it."
        )

    def remove(self):
        """Deletes what this run used, and the folder if nothing of another run is left."""
        if not self._usable:
            return
        with contextlib.suppress(OSError):
            for name in self._used & set(os.listdir(self._folder)):
                os.unlink(os.path.join(self._folder, name))
            others = [name for name in os.listdir(self._folder) if name.endswith(".json")]
            if others in ([], ["start.json"]):
                shutil.rmtree(self._folder)


class Saved:
    """The finished steps of one subscription.

    A step is one list, the costs, or the metrics of one server. They are kept as Azure gave them,
    IDs included, in a file that only this user can open.
    """

    def __init__(self, cache, name, found):
        self._cache = cache
        self._name = name
        self.steps = dict(found.get("steps") or {})
        self.missed = set(found.get("missed") or [])  # IDs of servers without an answer

    def read(self, step, read, *args):
        """What `read` gives, or what it gave in an earlier run."""
        if step not in self.steps:
            self.steps[step] = read(*args)
        return self.steps[step]

    def save(self):
        # Copies, because other threads can still add to them.
        self._cache.save(
            self._name, {"steps": self.steps.copy(), "missed": sorted(self.missed.copy())}
        )


# --- Main -------------------------------------------------------------------------------------


def label_text(text):
    text = text.strip()
    if not 1 <= len(text) <= SHORT_TEXT or clean(text) != text:
        raise argparse.ArgumentTypeError("use 1 to 64 ordinary characters, and no GUID")
    return text


def list_subscriptions(azure):
    """[(name, ID, state)] of all that this person can see."""
    try:
        found = [
            (one.get("displayName"), one["subscriptionId"], one.get("state"))
            for page in azure.pages(LIST_SUBSCRIPTIONS)
            for one in page["value"]
        ]
    except (Problem, AttributeError, KeyError, TypeError, ValueError) as error:
        raise Stop(
            f"Azure did not give the list of subscriptions ({reason(error)}). Nothing was written. "
            "Check that you are signed in to public Azure, then run the collector again."
        ) from None
    return sorted(found, key=lambda one: (str(one[0]).lower(), one[1]))


def choose(found, wanted):
    """The subscriptions to read: those named, or all that are enabled."""
    if not wanted:
        chosen = [one for one in found if one[2] == "Enabled"]
        others = [one for one in found if one[2] != "Enabled"]
        if others:
            names = [f"{clean(one[0]) or 'no name'} ({short(one[2])})" for one in others]
            say(f"Not read, because they are not enabled: {', '.join(names)}")
            say("They can still have costs. To read one of them, name it with --subscription.")
        if not chosen:
            raise NothingToRead(
                "There is no enabled subscription that you can see. Nothing was read."
            )
        return chosen
    chosen = set()
    for text in wanted:
        same = [
            one for one in found if text.strip().lower() in (str(one[0]).lower(), one[1].lower())
        ]
        if not same:
            raise Stop(f'You cannot see a subscription "{clean(text)}". Nothing was read.')
        if len(same) > 1:
            raise Stop(
                f'More than one subscription is called "{clean(text)}". '
                "Give its ID instead. Nothing was read."
            )
        chosen.add(same[0])
    return [one for one in found if one in chosen]


def confirm(ask):
    say("This only reads. Nothing in your Azure subscriptions is changed.")
    say("It sends about one request for metrics for each running server and each storage account.")
    say("Microsoft's price in December 2026: 1,000,000 requests a month free,")
    say("then 0.01 USD for 1,000.")
    say("Cloud Shell closes after 20 minutes without a key press. Press Enter now and then.")
    if not ask:
        return
    try:
        answer = input("Continue? [y/N] ")
    except EOFError:
        answer = ""
    if answer.strip().lower() not in ("y", "yes"):
        raise Stop("Stopped. Nothing was read.")


def warn_early(now):
    if now.day <= LAST_DAY_OF_CHANGES:
        say(f"Note: until day {LAST_DAY_OF_CHANGES} of a month, Microsoft can still change")
        say("the costs of the month before. For final costs, run this from day 6.")


def missing(what, items, total):
    if items:
        say(f"{what}: {len(items)} of {total}")


def summary(inventory):
    subscriptions = inventory["subscriptions"]
    unread = [one for one in subscriptions if one["unread"]]
    used = [one for one in inventory["servers"] if one["state"] == "running"]
    costs = sum(one["cost"]["status"] == "available" for one in subscriptions)
    say()
    say(f"Subscriptions:    {len(subscriptions)}, {len(unread)} not fully read")
    say(f"Servers:          {len(inventory['servers'])}, {len(used)} running")
    for name in ("scale_sets", "disks", "databases", "storage_accounts"):
        say(f"{name.replace('_', ' ').capitalize() + ':':<18}{len(inventory[name])}")
    say(f"Costs:            of {costs} subscriptions")
    machines = inventory["servers"] + inventory["scale_sets"]
    accounts = inventory["storage_accounts"]
    total = f"{len(used)} running servers"
    missing("Without CPU figures", [one for one in used if not one["cpu"]], total)
    missing("Without memory figures", [one for one in used if not one["memory"]], total)
    missing(
        "Without vCPU and memory of their size",
        [one for one in machines if one["vcpus"] is None],
        f"{len(machines)} servers and scale sets",
    )
    sized = [one for one in inventory["databases"] if one["kind"] in ("postgresql", "mysql")]
    missing(
        "Without vCPU of their size",
        [one for one in sized if one["capacity"] is None],
        f"{len(sized)} PostgreSQL and MySQL servers",
    )
    missing(
        "Without the size of their blobs",
        [one for one in accounts if one["blobs"] is None],
        f"{len(accounts)} storage accounts",
    )
    for one in unread:
        say(f"Not read in {one['name']}: {', '.join(one['unread']).replace('_', ' ')}")
    if all("servers" in one["unread"] for one in subscriptions):
        say("The servers could not be read in any subscription.")
        say("Check that you have the role Reader, then run the collector again.")
    say("Azure does not say what you may not see. Check that these numbers look right.")
    for one in subscriptions:
        if commitments_without_cost(one["cost"]):
            say(f"The costs of {one['name']} are too low. It uses reservations or savings plans,")
            say("and Azure gives their cost only for some kinds of contract.")


def prepare(azure, wanted, ask, now):
    """[(key, name, ID)] of the subscriptions to read, after the customer agreed."""
    chosen = choose(list_subscriptions(azure), wanted)
    check_limit("subscriptions", chosen, MAX_SUBSCRIPTIONS)
    named = [
        (f"s{place}", short(name) or f"s{place}", subscription)
        for place, (name, subscription, _) in enumerate(chosen, 1)
    ]
    say("Subscriptions to read:")
    for _, name, _ in named:
        say(f"  {name}")
    say("Those of other tenants are not in this list. For another tenant, run: az login --tenant")
    say("with its name, and then the collector again.")
    warn_early(now)
    confirm(ask)
    return named


def read_all(azure, cache, named, now):
    """The lists for the file, and whether all could be read.

    A few subscriptions are read at a time. They are added in the order of `named`.
    """
    result = {name: [] for name in ("subscriptions", *LIMITS)}
    saved_sizes = cache.open("sizes")
    complete = True
    waiting = named[::-1]
    reading, finished = {}, {}  # by key: what is saved of it, and the function that finishes it
    changed = threading.Condition()

    def work():
        try:
            while not azure.stopped.is_set():
                try:
                    key, name, subscription = waiting.pop()
                except IndexError:
                    return
                saved = reading[key] = cache.open(subscription)
                say(f"{name}: reading" + (" what an earlier run did not" if saved.steps else ""))
                finished[key] = read_subscription(azure, saved, key, name, subscription, now)
                del reading[key], saved  # frees the memory of Azure's answers
                with changed:
                    changed.notify()
        except BaseException as error:
            azure.stop(error)
            with changed:
                changed.notify()

    # As daemons, they do not keep the program running when it is stopped.
    count = min(SUBSCRIPTIONS_AT_ONCE, len(named))
    threads = [threading.Thread(target=work, daemon=True) for _ in range(count)]
    try:
        for thread in threads:
            thread.start()
        for key, _, _ in named:
            with changed:
                changed.wait_for(lambda key=key: key in finished or azure.stopped.is_set())
            azure.wait(0)  # ends here if a thread has stopped
            data, all_read = finished.pop(key)(saved_sizes)
            complete = complete and all_read
            for part, items in data.items():
                result[part] += items
            check_all_limits(result)
    except BaseException as error:  # Ctrl+C too
        azure.stop(error)
        for thread in threads:
            thread.join(0.25)  # most end at once. One that waits for an answer is left behind
        for saved in list(reading.values()):
            saved.save()
        raise azure.reasons[0] from None
    return result, complete


def collect(azure, cache, named, label, path, now):
    result, complete = read_all(azure, cache, named, now)
    inventory = {
        "format": "migrateiq-azure-inventory",
        "version": 1,
        "collector_version": VERSION,
        "label": label,
        "collected_at": time_text(now),
        **result,
    }
    write_private(path, fitting(inventory))
    summary(inventory)
    warn_early(now)
    if complete:
        cache.remove()
    else:
        say("Something could not be read. To try again, run the same command.")
        say(cache.advice())
    say()
    say(f"Written: {path}")
    say("Next: Download the file now (Manage files > Download) and upload it to MigrateIQ.")
    say("Cloud Shell can delete it when it closes.")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Write an inventory of Azure subscriptions.")
    parser.add_argument("--label", required=True, type=label_text, help="a name for this estate")
    parser.add_argument(
        "--subscription",
        action="append",
        default=[],
        help="name or ID of a subscription to read; repeat it for more (default: all enabled)",
    )
    parser.add_argument("--yes", action="store_true", help="do not ask before starting")
    arguments = parser.parse_args(argv)
    # The only clock reading: the cost month must be the one before `collected_at`.
    now = datetime.now(UTC).replace(microsecond=0)
    folder = os.getcwd()
    cache = None
    try:
        check_cloud()
        azure = Azure()
        named = prepare(azure, arguments.subscription, not arguments.yes, now)
        cache = Cache(os.path.join(folder, CACHE_FOLDER), azure.account, now)
        collect(azure, cache, named, arguments.label, os.path.join(folder, OUTPUT), now)
        return 0
    except Stop as stop:
        code, text = stop.code, str(stop)
    except KeyboardInterrupt:
        code, text = 130, "\nStopped."
    except Exception as error:  # never a traceback: it could show Azure's messages
        code, text = 1, f"The collector stopped because of an unexpected problem ({reason(error)})."
    say(text)
    if cache:
        say(cache.advice())
    return code


if __name__ == "__main__":
    sys.exit(main())
