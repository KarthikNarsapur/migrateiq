#!/usr/bin/env python3
"""MigrateIQ collector for Azure: writes a list of what runs in your subscriptions, and its costs.

Run it in Azure Cloud Shell:  python3 migrateiq_collect_azure.py --label Production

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
from concurrent.futures import ThreadPoolExecutor, as_completed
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
    "Nothing was written. Run the same command again in an hour. "
    "Subscriptions that are finished will not be read again."
)

# How often it may ask: (requests, seconds). A little below Azure's limits, because other programs
# of the customer share them.
RESOURCE_PACE = ((12, 5),)  # Azure: 15 in 5 seconds
# Azure: 12, 60 and 600 for everyone in the tenant, where a request counts once for each month.
COST_PACE = ((10, 10), (50, 60), (500, 3600))
OTHER_PACE = ((9, 1),)

TIMEOUT = 60  # seconds without any data
MAX_ANSWER_BYTES = 50 * 1024 * 1024
MAX_PAGES = 1_000
MAX_TRIES = 6
NO_CONTENT = 204  # the HTTP answer for "there is nothing"
MAX_WAIT = 300  # seconds that one request may wait in all, when Azure is busy
THREADS = 8
MAX_FAILURES = 20  # after so many servers or accounts without metrics, the rest are not tried

# What the file can hold (docs/azure-inventory-format.md).
MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_CONTAINERS = 300_000  # objects and lists
MAX_COMMAS = 600_000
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
SHORT_TEXT = 64
LONG_TEXT = 256
ID_TEXT = 400
GIB = 1024**3

USAGE_DAYS = 14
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


class Problem(Exception):  # noqa: N818
    """Something could not be read. The text is ours. `status` is the number of the HTTP answer."""

    def __init__(self, text, status=0, code=""):
        super().__init__(text)
        self.status = status
        self.code = code


def say(text=""):
    print(text, flush=True)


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
    if parts.scheme != "https" or parts.netloc.lower() != HOST or not same_path:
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
    """Keeps requests under a limit: at most `count` in any `seconds`, for each pair."""

    def __init__(self, limits):
        self._limits = limits
        self._times = []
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
            moment = max([now, *free])
            if moment - now > MAX_WAIT:
                raise Stop(COSTS_USED_UP)  # only cost requests have such a long limit
            self._times.append(moment)
            return moment - now


class Azure:
    """The only way out of this program: to Azure, and to the Azure CLI for the sign-in."""

    def __init__(self):
        self._tls = ssl.create_default_context()
        self._lock = threading.Lock()
        self._token = None
        self._renew_at = 0
        self.tenant = ""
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
                    "Your Azure sign-in has expired. Sign in again and run the same command. "
                    "Subscriptions that are finished will not be read again."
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
        self.tenant = str(answer.get("tenant"))

    def _current_token(self, refused=None):
        """The token. `refused` is one that Azure did not accept, so it is replaced."""
        with self._lock:
            if self._token is None or self._token == refused or time.time() >= self._renew_at:
                self._sign_in()
            return self._token

    def _exchange(self, method, target, data, token):
        """One request and its answer. http.client never follows a redirect."""
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "migrateiq-azure-collector",
        }
        connection = http.client.HTTPSConnection(HOST, timeout=TIMEOUT, context=self._tls)
        try:
            connection.request(method, target, body=data, headers=headers)
            answer = connection.getresponse()
            content = answer.read(MAX_ANSWER_BYTES + 1)
            return answer.status, answer.headers, content
        finally:
            connection.close()

    def _send(self, call, target, body):
        """Sends a request, again if Azure is busy. Every request goes through here."""
        path = target.split("?")[0]
        if call not in ALLOWED_CALLS or not path_pattern(call[1]).fullmatch(path):
            raise Stop("Stopped: the collector tried a request that is not on its list.")
        data = None if body is None else json.dumps(body).encode()
        tries, waited, refused = 0, 0, None
        while True:
            time.sleep(self._paces[call].reserve())
            token = self._current_token(refused)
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
                return {}
            answer = parse_answer(content)
            if status == 200 and answer is not None:
                return answer
            code = error_code(answer)
            text = f"HTTP {status} {code}".strip() if status else "no connection"
            if status not in (0, 200, 429, 502, 503, 504):  # 200 is an answer that was cut off
                raise Problem(text, status, code)
            tries += 1
            wait = max(asked_wait(headers), 2**tries)
            waited += wait
            if call == QUERY_COSTS and status == 429 and waited > MAX_WAIT:
                raise Stop(COSTS_USED_UP)
            if tries == MAX_TRIES or waited > MAX_WAIT:
                raise Problem(text, status, code)
            if wait >= 30:
                say(f"  Azure is busy. Waiting {wait} seconds.")
            time.sleep(wait)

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


def flexible_servers(kind):
    return query(
        kind,
        skuName="sku.name",
        skuTier="sku.tier",
        dbState="properties.state",
        dbVersion="properties.version",
        storageGib="properties.storage.storageSizeGB",
        storageIops="properties.storage.iops",
        standbyMode="properties.highAvailability.mode",
        copyRole="properties.replicationRole",
        copyOf="properties.sourceServerResourceId",
    )


POSTGRESQL_SERVERS = flexible_servers("microsoft.dbforpostgresql/flexibleservers")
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
        "spot": str(row.get("vmPriority")).lower() in ("spot", "low", "spotplus"),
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
    # Azure gives -1 when there is no limit, as in Hyperscale.
    size = number(row.get("maxBytes"), 0, 10**18)
    found["storage_gib"] = None if size is None else storage(size / GIB)
    # The first is the standby. The others are further copies that can be read.
    standbys = whole(row.get("standbys"), 0, 100) or 0
    found["high_availability"] = found["high_availability"] or standbys > 0
    found["replicas"] = max(standbys - 1, 0)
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
    return flexible_server(row, ids, "postgresql")


def mysql(row, ids):
    return flexible_server(row, ids, "mysql")


def count_replicas(databases, rows):
    """A replica of PostgreSQL and MySQL names its source, so they are counted there."""
    by_id = {azure_id.lower(): one for azure_id, one in databases}
    for row in rows:
        source = by_id.get(str(row.get("copyOf")).lower())
        if source and "replica" in str(row.get("copyRole")).lower():
            source["replicas"] = min(source["replicas"] + 1, 100)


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


def fill_sizes(azure, subscription, data, part):
    machines = data["servers"] + data["scale_sets"]
    databases = [one for one in data["databases"] if one["kind"] in ("postgresql", "mysql")]
    sizes = {}
    for region in sorted({one["region"] for one in machines + databases}):
        sizes[region] = part("sizes", read_sizes, azure, subscription, region) or {}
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


def read_usage(azure, azure_id, one, now):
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

    one["cpu"] = usage(averages("Percentage CPU"))
    one["memory"] = usage([100 - value for value in averages("Available Memory Percentage")])


def read_blobs(azure, azure_id, one, now):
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
        return  # no figure is not the same as no data, so it stays unknown
    # A tier that was emptied can stop reporting. Its last size must not count.
    oldest = max(when for when, _, _ in newest) - timedelta(days=1)
    tiers = {}
    for when, tier, value in newest:
        if when >= oldest:
            tiers[tier] = tiers.get(tier, 0) + value
    one["blobs"] = [
        {"tier": tier, "size_bytes": required(whole(size, 0, 10**18))}
        for tier, size in sorted(tiers.items())
    ]


def for_each(what, items, read):
    """Runs read(*item) for each, a few at a time. Raises at the end if any failed."""
    failed = []

    def one(item):
        if len(failed) < MAX_FAILURES:
            try:
                read(*item)
            except Stop:
                raise
            except Exception as error:
                failed.append(reason(error))

    pool = ThreadPoolExecutor(max_workers=THREADS)
    try:
        jobs = [pool.submit(one, item) for item in items]
        for count, job in enumerate(as_completed(jobs), 1):
            job.result()
            if count % 500 == 0:
                say(f"  {count} of {len(items)} {what}")
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    if failed:
        raise Problem(f"some {what}: {failed[0]}")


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
    rows = []
    for page in azure.pages(QUERY_COSTS, {"subscription": subscription}, body=body):
        found = page.get("properties") or {}
        if not found.get("rows"):
            continue
        columns = [one["name"].lower() for one in found["columns"]]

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
        for row in found["rows"]:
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


def cost_lists(azure, subscription, ids, month, sums):
    lines = cost_rows(azure, subscription, month, LINES, sums)
    if not lines:
        raise Problem("there are no costs for last month", NO_CONTENT)
    charges = cost_rows(azure, subscription, month, CHARGES, sums)
    resources = cost_rows(azure, subscription, month, RESOURCES, sums)
    check_total("kind of charge", charges, lines)
    check_total("resource", resources, lines)

    rows = lines + charges + resources
    currencies = {str(row[4]).upper() for row in rows}
    if len(currencies) > 1:
        raise Problem("the bill is in more than one currency")
    currency = currencies.pop()
    if not re.fullmatch(r"[A-Z]{3}", currency):
        raise Problem("the currency is not known")
    with_usd = all(row[3] is not None for row in rows)

    def line(service, region):
        return long_name(service), long_name(region)

    def charge(kind, pricing):
        return short_name(kind), short_name(pricing)

    def resource(azure_id, category):
        known = ids.listed.get(str(azure_id).lower().rstrip("/"), (None, None))
        return (*known, long_name(category))

    return {
        "status": "available",
        "month": month[0].strftime("%Y-%m"),
        "currency": currency,
        "lines": add_up(lines, ("service", "region_name"), line, with_usd),
        "charges": add_up(charges, ("charge", "pricing"), charge, with_usd),
        "resources": add_up(resources, ("list", "id", "category"), resource, with_usd),
    }


def cost_status(error):
    if isinstance(error, Problem):
        if error.status == NO_CONTENT:
            return "no_data"
        if error.status in (401, 403) or error.code in DENIED_CODES:
            return "denied"
    return "error"


def read_cost(azure, subscription, ids, now):
    month = last_month(now)
    try:
        try:
            return cost_lists(azure, subscription, ids, month, WITH_USD)
        except Problem as problem:
            if problem.status != 400 or problem.code in DENIED_CODES:
                raise
            return cost_lists(azure, subscription, ids, month, WITHOUT_USD)
    except Stop:
        raise
    except Exception as error:
        status = cost_status(error)
        if status == "no_data":
            say("  Azure has no costs for last month")
        else:
            say(f"  Could not read costs ({reason(error)})")
        return {
            "status": status,
            "month": None,
            "currency": None,
            "lines": [],
            "charges": [],
            "resources": [],
        }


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


def add_sql_editions(azure, subscription, servers):
    """SQL Server on servers, from Azure's own list of them."""
    by_id = {azure_id.lower(): one for azure_id, one in servers}
    for row in read_rows(azure, subscription, SQL_ON_SERVERS):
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


def read_subscription(azure, key, name, subscription, now):
    """Everything about one subscription, as it goes into the file."""
    unread = set()
    ids = Ids(key, subscription)

    def part(name, read, *args):
        """Runs one part. If it fails, notes it, tells the customer and continues."""
        try:
            return read(*args)
        except Stop:
            raise
        except Exception as error:
            unread.add(name)
            say(f"  Could not read {name.replace('_', ' ')} ({reason(error)})")
            return None

    def listed(name, *queries):
        """[(Azure's ID, item)] of all queries, each with the function that makes an item."""
        found = []
        read = [
            (part(name, read_rows, azure, subscription, text) or [], make) for text, make in queries
        ]
        ids.add(name, [row["id"] for rows, _ in read for row in rows])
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
                unread.add(name)
                say(f"  Left out {odd} of the {name.replace('_', ' ')}: a value is not usable")
        for azure_id, one in found:
            ids.listed[azure_id.lower()] = (name, one["id"])
        count_replicas(found, [row for rows, _ in read for row in rows])
        return found

    servers = listed("servers", (SERVERS, server))
    if servers:
        part("servers", add_sql_editions, azure, subscription, servers)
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
    fill_sizes(azure, subscription, data, part)

    running = [item for item in servers if item[1]["state"] == "running"]
    with_blobs = [item for item in accounts if item[1]["blobs"] is None]
    say(f"  Metrics of {len(running)} servers and {len(with_blobs)} storage accounts")
    part("usage", for_each, "servers", running, lambda *item: read_usage(azure, *item, now))
    part(
        "storage_accounts",
        for_each,
        "storage accounts",
        with_blobs,
        lambda *item: read_blobs(azure, *item, now),
    )

    cost = read_cost(azure, subscription, ids, now)
    if cost["status"] in ("denied", "error"):
        unread.add("cost")
    for items in data.values():
        items.sort(key=lambda one: one["id"])
    about = {"key": key, "name": name, "unread": sorted(unread), "cost": cost}
    return {"subscriptions": [about], **data}


# --- Files ------------------------------------------------------------------------------------


def check_limit(what, items, limit):
    if len(items) > limit:
        raise Stop(
            f"There are {len(items)} {what}, more than the {limit} the file can hold. "
            "Nothing was written. Choose fewer subscriptions with --subscription, "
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


def check_complexity(inventory):
    containers, commas = count_parts(inventory)
    if containers > MAX_CONTAINERS or commas > MAX_COMMAS:
        raise Stop(
            "The result has more entries than MigrateIQ accepts. Nothing was written. "
            "Choose fewer subscriptions with --subscription."
        )


def write_private(path, value):
    """Write JSON in one step, readable only by this user."""
    data = json.dumps(value, allow_nan=False, separators=(",", ":")).encode()
    if len(data) > MAX_FILE_BYTES:
        raise Stop(
            "The result is larger than 10 MiB, the most that MigrateIQ accepts. "
            "Choose fewer subscriptions with --subscription."
        )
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


class Cache:
    """Finished subscriptions, so that a run that was cut off can continue."""

    def __init__(self, folder, tenant, now):
        self.folder = folder
        self.tenant = tenant
        self.now = now
        try:
            os.mkdir(folder, 0o700)
        except FileExistsError:
            found = os.lstat(folder)
            private = stat.S_ISDIR(found.st_mode) and not found.st_mode & 0o077
            if not private or found.st_uid != os.getuid():
                raise Stop(
                    f"The folder {os.path.basename(folder)} is not private. "
                    "Delete it and run the collector again."
                ) from None

    def _path(self, subscription):
        return os.path.join(self.folder, fingerprint(subscription)[:32] + ".json")

    def save(self, subscription, data):
        value = {
            "owner": fingerprint(self.tenant, subscription),
            "version": VERSION,
            "saved_at": time_text(self.now),
            "data": data,
        }
        write_private(self._path(subscription), value)

    def load(self, subscription, key, name):
        """What an earlier run saved, or None. The key is in the IDs, so it must be the same."""
        try:
            with open(self._path(subscription), encoding="utf-8") as file:
                saved = json.load(file)
            if (saved["owner"], saved["version"]) != (
                fingerprint(self.tenant, subscription),
                VERSION,
            ):
                return None
            at = read_time(saved["saved_at"])
            data = {part: list(saved["data"][part]) for part in ("subscriptions", *LIMITS)}
            (about,) = data["subscriptions"]
            # The costs are those of the month before the one in which they were read.
            same_month = (at.year, at.month) == (self.now.year, self.now.month)
            if about["key"] != key or not same_month:
                return None
            about["name"] = name
            fresh = timedelta(0) <= self.now - at < timedelta(hours=CACHE_HOURS)
        except (AttributeError, OSError, ValueError, KeyError, TypeError):
            return None
        return data if fresh else None

    def remove(self):
        shutil.rmtree(self.folder, ignore_errors=True)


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
        others = [clean(one[0]) or "no name" for one in found if one[2] != "Enabled"]
        if others:
            say(f"Not read, because they are not enabled: {', '.join(others)}")
            say("To read one of them, name it with --subscription.")
        if not chosen:
            raise Stop("There is no enabled subscription that you can see. Nothing was read.")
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
    say("Microsoft can charge for requests for metrics. This sends about one for each running")
    say("server and one for each storage account.")
    if not ask:
        return
    try:
        answer = input("Continue? [y/N] ")
    except EOFError:
        answer = ""
    if answer.strip().lower() not in ("y", "yes"):
        raise Stop("Stopped. Nothing was read.")


def summary(inventory):
    subscriptions = inventory["subscriptions"]
    unread = [one for one in subscriptions if one["unread"]]
    running = sum(one["state"] == "running" for one in inventory["servers"])
    costs = sum(one["cost"]["status"] == "available" for one in subscriptions)
    say()
    say(f"Subscriptions:    {len(subscriptions)}, {len(unread)} not fully read")
    say(f"Servers:          {len(inventory['servers'])}, {running} running")
    for name in ("scale_sets", "disks", "databases", "storage_accounts"):
        say(f"{name.replace('_', ' ').capitalize() + ':':<18}{len(inventory[name])}")
    say(f"Costs:            of {costs} subscriptions")
    for one in unread:
        say(f"Not read in {one['name']}: {', '.join(one['unread']).replace('_', ' ')}")
    if all("servers" in one["unread"] for one in subscriptions):
        say("The servers could not be read in any subscription.")
        say("Check that you have the role Reader, then run the collector again.")
    say("Azure does not say what you may not see. Check that these numbers look right.")
    say()
    say(f"Written: {OUTPUT}")
    say("Next: Download the file now (Manage files > Download) and upload it to MigrateIQ.")
    say("Cloud Shell can delete it when it closes.")


def run(label, wanted, ask):
    check_cloud()
    # The only clock reading: the cost month must be the one before `collected_at`.
    now = datetime.now(UTC).replace(microsecond=0)
    folder = os.getcwd()
    azure = Azure()
    chosen = choose(list_subscriptions(azure), wanted)
    check_limit("subscriptions", chosen, MAX_SUBSCRIPTIONS)
    named = [
        (f"s{place}", short(name) or f"s{place}", subscription)
        for place, (name, subscription, _) in enumerate(chosen, 1)
    ]
    say("Subscriptions to read:")
    for _, name, _ in named:
        say(f"  {name}")
    confirm(ask)

    cache = Cache(os.path.join(folder, CACHE_FOLDER), azure.tenant, now)
    result = {name: [] for name in ("subscriptions", *LIMITS)}
    for key, name, subscription in named:
        data = cache.load(subscription, key, name)
        if data:
            say(f"{name}: already read, not read again")
        else:
            say(f"{name}: reading")
            data = read_subscription(azure, key, name, subscription, now)
            if not data["subscriptions"][0]["unread"]:
                cache.save(subscription, data)
        for part, items in data.items():
            result[part] += items
        check_all_limits(result)
    inventory = {
        "format": "migrateiq-azure-inventory",
        "version": 1,
        "collector_version": VERSION,
        "label": label,
        "collected_at": time_text(now),
        **result,
    }
    check_complexity(inventory)
    write_private(os.path.join(folder, OUTPUT), inventory)
    cache.remove()
    summary(inventory)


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
    try:
        run(arguments.label, arguments.subscription, ask=not arguments.yes)
    except Stop as stop:
        say(str(stop))
        return 1
    except KeyboardInterrupt:
        say("\nStopped. Run the same command to continue.")
        return 130
    except Exception as error:  # never a traceback: it could show Azure's messages
        say(f"The collector stopped because of an unexpected problem ({reason(error)}).")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
