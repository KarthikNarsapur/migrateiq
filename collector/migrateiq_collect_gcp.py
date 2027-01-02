#!/usr/bin/env python3
"""MigrateIQ collector for Google Cloud: writes a list of what runs in your projects.

Run it in Google Cloud Shell:  python3 -I migrateiq_collect_gcp.py --label Production

- It only reads. Every request it can send is in ALLOWED_CALLS below, with the fields that it asks
  for, and all go to the nine addresses of Google that are named there.
- For the costs of last month it asks BigQuery one question, DETAILED_BILL below. That
  can only read your billing export. It shows how much it reads, and at most reads 100 GiB.
- It sends nothing to MigrateIQ or anyone else. It writes one file, migrateiq-gcp-inventory.json,
  which you can read before you upload it.
- It never asks for metadata, startup scripts, labels, IP addresses or passwords. Project IDs and
  numbers, billing account IDs and e-mail addresses are replaced in the file.
- It uses the sign-in of the gcloud CLI. The token stays in memory and is never shown or written.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import http.client
import json
import math
import os
import re
import shutil
import ssl
import stat
import subprocess  # noqa: S404 - only for TOKEN_COMMAND and ACCOUNT_COMMAND, below
import sys
import tempfile
import threading
import time
import unicodedata
import urllib.parse
from array import array
from collections import namedtuple
from datetime import datetime, timedelta, timezone
from decimal import Decimal

VERSION = "1.0.0"
OUTPUT = "migrateiq-gcp-inventory.json"
CACHE_FOLDER = ".migrateiq-gcp-collector-cache"
CACHE_HOURS = 24
UTC = timezone.utc  # noqa: UP017 - datetime.UTC needs Python 3.11, Cloud Shell may have 3.9

# The only program it starts. The second command gives the e-mail address of the signed-in account.
# Only a hash of it is used, so that nobody continues the run of someone else.
TOKEN_COMMAND = ["gcloud", "auth", "print-access-token"]
ACCOUNT_COMMAND = ["gcloud", "auth", "list", "--filter=status:ACTIVE", "--format=value(account)"]

# --- The complete list of requests ------------------------------------------------------------
#
# Google._send refuses anything else. `fields` is what Google may answer: it leaves out the rest.
# `fixed` are parameters that are always sent like this, and `chosen` the names of those whose value
# the program sets. All requests can also have the token of the next page. The two POSTs to Compute
# Engine only read: Google offers them with the scope compute.readonly. Those to BigQuery check,
# start and cancel the question about the bill. `body_of` makes their body, and nobody else can.

Call = namedtuple("Call", "method host path fields fixed chosen")

PROJECTS_HOST = "cloudresourcemanager.googleapis.com"
BILLING_HOST = "cloudbilling.googleapis.com"
COMPUTE_HOST = "compute.googleapis.com"
SQL_HOST = "sqladmin.googleapis.com"
ALLOYDB_HOST = "alloydb.googleapis.com"
SPANNER_HOST = "spanner.googleapis.com"
STORAGE_HOST = "storage.googleapis.com"
MONITORING_HOST = "monitoring.googleapis.com"
BIGQUERY_HOST = "bigquery.googleapis.com"

COMPUTE = "/compute/v1/projects/{project}"
# With the second, Google answers although it cannot reach some places, and names them.
COMPUTE_LIST = {"maxResults": "500", "returnPartialSuccess": "true"}
KUBERNETES_NODES = "labels.goog-gke-node:*"


def everywhere(name, fields):
    """The fields of a list with one part for each zone and region."""
    return f"items/*/{name}({fields}),items/*/warning/code,nextPageToken,unreachables,warning/code"


SEARCH_PROJECTS = Call(
    "GET",
    PROJECTS_HOST,
    "/v3/projects:search",
    "projects(name,projectId,displayName,state),nextPageToken",
    {"pageSize": "500"},
    (),
)
LIST_PROJECTS = SEARCH_PROJECTS._replace(path="/v3/projects", chosen=("parent",))
LIST_FOLDERS = Call(
    "GET",
    PROJECTS_HOST,
    "/v3/folders",
    "folders(name,state),nextPageToken",
    {"pageSize": "500"},
    ("parent",),
)
READ_BILLING_INFO = Call(
    "GET",
    BILLING_HOST,
    "/v1/projects/{project}/billingInfo",
    "projectId,billingEnabled,billingAccountName",
    {},
    (),
)
LIST_SERVERS = Call(
    "GET",
    COMPUTE_HOST,
    COMPUTE + "/aggregated/instances",
    everywhere(
        "instances",
        "id,name,zone,status,machineType,creationTimestamp,"
        "guestAccelerators(acceleratorType,acceleratorCount),"
        "disks(type,boot,diskSizeGb,licenses,guestOsFeatures/type),"
        "scheduling(provisioningModel,preemptible,nodeAffinities/operator)",
    ),
    COMPUTE_LIST,
    (),
)
LIST_KUBERNETES_SERVERS = LIST_SERVERS._replace(
    fields=everywhere("instances", "id"), fixed={**COMPUTE_LIST, "filter": KUBERNETES_NODES}
)
READ_MACHINE_TYPE = Call(
    "GET",
    COMPUTE_HOST,
    COMPUTE + "/zones/{place}/machineTypes/{name}",
    "guestCpus,memoryMb,isSharedCpu,architecture,"
    "accelerators(guestAcceleratorType,guestAcceleratorCount)",
    {},
    (),
)
FIND_MACHINE_TYPE = Call(
    "GET",
    COMPUTE_HOST,
    COMPUTE + "/aggregated/machineTypes",
    everywhere("machineTypes", "zone,memoryMb"),
    COMPUTE_LIST,
    ("filter",),
)
LIST_DISKS = Call(
    "GET",
    COMPUTE_HOST,
    COMPUTE + "/aggregated/disks",
    everywhere(
        "disks",
        "id,name,zone,region,replicaZones,type,sizeGb,provisionedIops,provisionedThroughput,"
        "storagePool,status,users,creationTimestamp",
    ),
    COMPUTE_LIST,
    (),
)
LIST_MANAGED_GROUPS = Call(
    "GET",
    COMPUTE_HOST,
    COMPUTE + "/aggregated/instanceGroupManagers",
    everywhere("instanceGroupManagers", "name,zone,region"),
    COMPUTE_LIST,
    (),
)
LIST_SERVERS_OF_ZONE_GROUP = Call(
    "POST",
    COMPUTE_HOST,
    COMPUTE + "/zones/{place}/instanceGroupManagers/{name}/listManagedInstances",
    "managedInstances/instance,nextPageToken",
    {"maxResults": "500"},
    (),
)
LIST_SERVERS_OF_REGION_GROUP = LIST_SERVERS_OF_ZONE_GROUP._replace(
    path=COMPUTE + "/regions/{place}/instanceGroupManagers/{name}/listManagedInstances"
)
LIST_COMMITMENTS = Call(
    "GET",
    COMPUTE_HOST,
    COMPUTE + "/aggregated/commitments",
    everywhere(
        "commitments",
        "id,name,region,status,category,type,plan,resources(type,amount),licenseResource/amount,"
        "autoRenew,startTimestamp,endTimestamp",
    ),
    COMPUTE_LIST,
    (),
)
LIST_NODE_GROUPS = Call(
    "GET",
    COMPUTE_HOST,
    COMPUTE + "/aggregated/nodeGroups",
    everywhere("nodeGroups", "id,name,zone,status,nodeTemplate,size,creationTimestamp"),
    COMPUTE_LIST,
    (),
)
LIST_NODE_TEMPLATES = Call(
    "GET",
    COMPUTE_HOST,
    COMPUTE + "/aggregated/nodeTemplates",
    everywhere("nodeTemplates", "name,region,nodeType"),
    COMPUTE_LIST,
    (),
)
LIST_SQL_INSTANCES = Call(
    "GET",
    SQL_HOST,
    "/v1/projects/{project}/instances",
    "items(name,region,databaseVersion,instanceType,masterInstanceName,state,createTime,nodeCount,"
    "settings(edition,activationPolicy,tier,dataDiskType,dataDiskSizeGb,dataDiskProvisionedIops,"
    "dataDiskProvisionedThroughput,availabilityType)),nextPageToken,warnings/code",
    {"maxResults": "500"},
    (),
)
LIST_SQL_TIERS = Call("GET", SQL_HOST, "/v1/projects/{project}/tiers", "items(tier,RAM)", {}, ())
LIST_ALLOYDB_CLUSTERS = Call(
    "GET",
    ALLOYDB_HOST,
    "/v1/projects/{project}/locations/-/clusters",
    "clusters(name,databaseVersion,clusterType,state,subscriptionType,createTime),nextPageToken,"
    "unreachable",
    {"pageSize": "500"},
    (),
)
LIST_ALLOYDB_INSTANCES = Call(
    "GET",
    ALLOYDB_HOST,
    "/v1/projects/{project}/locations/-/clusters/-/instances",
    "instances(name,instanceType,state,machineConfig(cpuCount,machineType),availabilityType,"
    "readPoolConfig/nodeCount,createTime),nextPageToken,unreachable",
    {"pageSize": "500"},
    (),
)
LIST_SPANNER_INSTANCES = Call(
    "GET",
    SPANNER_HOST,
    "/v1/projects/{project}/instances",
    "instances(name,config,edition,processingUnits,nodeCount,autoscalingConfig/autoscalingLimits,"
    "instanceType,state,createTime),nextPageToken,unreachable",
    {"pageSize": "500"},
    (),
)
LIST_BUCKETS = Call(
    "GET",
    STORAGE_HOST,
    "/storage/v1/b",
    "items(name,location,locationType,storageClass,autoclass/enabled,timeCreated),nextPageToken,"
    "unreachable",
    {"maxResults": "1000", "returnPartialSuccess": "true"},
    ("project",),
)
# The labels of figures are Google's own, such as the number of the server. They are not yours.
READ_PERCENTAGES = Call(
    "GET",
    MONITORING_HOST,
    "/v3/projects/{project}/timeSeries",
    "timeSeries(resource/labels/instance_id,points/value/doubleValue),nextPageToken,unreachable,"
    "executionErrors/code",
    {"view": "FULL", "pageSize": "100000"},
    (
        "filter",
        "interval.startTime",
        "interval.endTime",
        "aggregation.alignmentPeriod",
        "aggregation.perSeriesAligner",
    ),
)
READ_FIGURES = READ_PERCENTAGES._replace(
    fields="timeSeries(resource/labels(instance_id,database_id,cluster_id,location,bucket_name),"
    "metric/labels(storage_class,type),points(interval/endTime,value(doubleValue,int64Value))),"
    "nextPageToken,unreachable,executionErrors/code",
    chosen=(
        *READ_PERCENTAGES.chosen,
        "aggregation.crossSeriesReducer",
        "aggregation.groupByFields",
    ),
)
BIGQUERY = "/bigquery/v2/projects/{project}"
LIST_DATASETS = Call(
    "GET",
    BIGQUERY_HOST,
    BIGQUERY + "/datasets",
    "datasets/datasetReference/datasetId,nextPageToken,unreachable",
    {"maxResults": "1000"},
    (),
)
LIST_TABLES = Call(
    "GET",
    BIGQUERY_HOST,
    BIGQUERY + "/datasets/{dataset}/tables",
    "tables/tableReference/tableId,nextPageToken",
    {"maxResults": "1000"},
    (),
)
READ_TABLE = Call(
    "GET",
    BIGQUERY_HOST,
    BIGQUERY + "/datasets/{dataset}/tables/{table}",
    "type,location,lastModifiedTime",
    {},
    (),
)
# A test run: BigQuery says what the question would do and read, and does not run it.
CHECK_QUESTION = Call(
    "POST",
    BIGQUERY_HOST,
    BIGQUERY + "/jobs",
    "statistics(totalBytesProcessed,"
    "query(statementType,referencedTables(projectId,datasetId,tableId)))",
    {},
    (),
)
START_QUESTION = CHECK_QUESTION._replace(fields="jobReference/jobId")
READ_ROWS = Call(
    "GET",
    BIGQUERY_HOST,
    BIGQUERY + "/queries/{job}",
    "jobComplete,totalRows,rows/f/v,pageToken",
    {"maxResults": "5000", "timeoutMs": "45000"},  # it waits so long for the rows. Below TIMEOUT
    ("location",),
)
CANCEL_QUESTION = Call(
    "POST", BIGQUERY_HOST, BIGQUERY + "/jobs/{job}/cancel", "job/status/state", {}, ("location",)
)
ALLOWED_CALLS = (
    SEARCH_PROJECTS,
    LIST_PROJECTS,
    LIST_FOLDERS,
    READ_BILLING_INFO,
    LIST_SERVERS,
    LIST_KUBERNETES_SERVERS,
    READ_MACHINE_TYPE,
    FIND_MACHINE_TYPE,
    LIST_DISKS,
    LIST_MANAGED_GROUPS,
    LIST_SERVERS_OF_ZONE_GROUP,
    LIST_SERVERS_OF_REGION_GROUP,
    LIST_COMMITMENTS,
    LIST_NODE_GROUPS,
    LIST_NODE_TEMPLATES,
    LIST_SQL_INSTANCES,
    LIST_SQL_TIERS,
    LIST_ALLOYDB_CLUSTERS,
    LIST_ALLOYDB_INSTANCES,
    LIST_SPANNER_INSTANCES,
    LIST_BUCKETS,
    READ_PERCENTAGES,
    READ_FIGURES,
    LIST_DATASETS,
    LIST_TABLES,
    READ_TABLE,
    CHECK_QUESTION,
    START_QUESTION,
    READ_ROWS,
    CANCEL_QUESTION,
)

# How often it may ask each service, for all projects together: (requests, seconds). Below Google's
# limits, most of which are for each project and minute. The first pair spreads the requests.
PACES = {
    PROJECTS_HOST: ((1, 0.3), (200, 60)),  # Google: 4 searches in a second, 240 in a minute
    BILLING_HOST: ((1, 0.25), (240, 60)),  # Google: 300 in a minute
    COMPUTE_HOST: ((1, 0.05), (900, 60)),  # Google does not publish it. After 403 it waits
    SQL_HOST: ((1, 0.35), (160, 60)),  # Google: 180 in a minute for tiers, 500 for instances
    ALLOYDB_HOST: ((1, 0.35), (160, 60)),  # Google: at least 180 in a minute
    SPANNER_HOST: ((1, 0.25), (240, 60)),  # Google: 5 in a second
    STORAGE_HOST: ((1, 0.1), (300, 60)),  # Google does not publish it, and the next one neither
    MONITORING_HOST: ((1, 0.1), (300, 60)),
    BIGQUERY_HOST: ((1, 0.05), (900, 60)),  # Google: 100 in a second
}

TIMEOUT = 60  # seconds without any data
MAX_ANSWER_BYTES = 50 * 1024 * 1024
CHUNK_BYTES = 64 * 1024
MAX_PAGES = 1_000
MAX_PAGE_TOKEN = 8_000  # characters
MAX_TRIES = 6
NOT_FOUND = 404
BUSY = {408, 429, 500, 502, 503, 504}  # HTTP answers after which it tries again
# With 403, Google also says that it is asked too often, or that a service is switched off.
TOO_OFTEN = {"rateLimitExceeded", "userRateLimitExceeded", "RATE_LIMIT_EXCEEDED"}
SWITCHED_OFF = {"accessNotConfigured", "SERVICE_DISABLED"}
MAX_WAIT = 300  # seconds that one request may wait in all, when Google is busy
PROJECTS_AT_ONCE = 4
THREADS = 8  # for many small requests of the same kind
MAX_FAILURES = 20  # after so many failures of the same kind, none of that kind is used
MAX_LOOKED_AT = 5_000  # projects whose billing is looked up
MAX_FOLDERS = 2_000
MAX_SEARCHED = 1_000  # projects, and as many datasets, in which it looks for the billing export
MAX_RUNS_IN = 20  # projects that it tries, to find one in which this person can ask BigQuery
GIB = 1024**3
LAST_DAY_OF_CHANGES = 5  # of the month after it. The reader of the file has the same
MAX_BYTES_BILLED = 100 * GIB  # BigQuery refuses a question that would read more
FREE_BYTES = 1024 * GIB  # that Google does not charge for in a month
MAX_QUESTION_SECONDS = 600
MAX_BILL_ROWS = 500_000
ROWS_TOGETHER = 5_000  # in one text of the cache

# What the file can hold (docs/gcp-inventory-format.md).
MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_CONTAINERS = 600_000  # objects and lists
MAX_COMMAS = 1_200_000
MAX_PROJECTS = 500
MAX_BILLING_ACCOUNTS = 100
MAX_PRICE_ITEMS = 10_000
MAX_LINES = 60_000
MAX_CREDITS = 20
MAX_COUNTED = 10_000
LIMITS = {
    "servers": 5_000,
    "disks": 20_000,
    "sql_instances": 5_000,
    "alloydb_clusters": 1_000,
    "alloydb_instances": 5_000,
    "spanner_instances": 1_000,
    "buckets": 10_000,
    "commitments": 2_000,
    "node_groups": 1_000,
}
MAX_ATTACHMENTS = 2_500
MAX_LICENCES = 32
MAX_SIZES = 40
MAX_VCPUS = 10_000
MAX_RATE = 10_000_000
MAX_GIB = 10_000_000
MAX_STORED = 10**18
SHORT_TEXT = 64
LONG_TEXT = 256
ID_TEXT = 400

USAGE_DAYS = 14
QUARTER = 900  # seconds
QUARTERS = USAGE_DAYS * 24 * 4


class Stop(Exception):  # noqa: N818 - not an error in the program
    """Ends the run. The text is shown to the customer, so it is always ours, never from Google."""


class Problem(Exception):  # noqa: N818
    """Something could not be read. The text is ours. `status` is the number of the HTTP answer.

    `off_in` is the ID or number of the project in which the service is switched off.
    """

    def __init__(self, text, status=0, off_in=None):
        super().__init__(text)
        self.status = status
        self.off_in = off_in


def say(text=""):
    # In one piece, so that the lines of two threads are never mixed.
    print(f"{text}\n", end="", flush=True)


def reason(error):
    """A short reason. Google's own text is never shown, because it can hold IDs and names."""
    return str(error) if isinstance(error, Problem) else type(error).__name__


def status_of(error):
    return error.status if isinstance(error, Problem) else 0


# --- The question about the bill ---------------------------------------------------------------
#
# The whole text. TABLE_NAME is the only thing that is replaced, by a name of the form EXPORT_TABLE.
# The month and the IDs of the chosen projects are parameters, which BigQuery never reads as a part
# of the question. Google cuts its months by the time of Los Angeles.
#
# Each amount becomes an exact decimal before it is added. The answer has one row for each sum, one
# for each type of credit in it, and one for all of the chosen projects together, with is_total = 1.
# Of other projects, it only has whether there are any.

DETAILED_BILL = """
WITH bill AS (
  SELECT
    IFNULL(project.id, '') AS project,
    (IFNULL(project.id, '') = '' OR project.id IN UNNEST(@projects)) AS chosen,
    CASE
      WHEN LOWER(cost_type) = 'tax' THEN 'tax'
      WHEN LOWER(cost_type) = 'rounding_error' THEN 'rounding'
      WHEN LOWER(cost_type) = 'adjustment' THEN 'adjustment'
      WHEN IFNULL(LOWER(cost_type), '') != 'regular' THEN 'other'
      WHEN usage_start_time < TIMESTAMP(
        PARSE_DATE('%Y%m%d', CONCAT(@month, '01')), 'America/Los_Angeles') THEN 'earlier_month'
      WHEN LOWER(sku.description) LIKE 'commitment%' THEN 'commitment_fee'
      ELSE 'usage'
    END AS kind,
    IFNULL(resource.global_name, '') AS global_name,
    IFNULL(resource.name, '') AS name,
    IFNULL(location.zone, '') AS zone,
    IFNULL(IFNULL(NULLIF(location.region, ''), location.location), '') AS region,
    IFNULL(service.id, '') AS service_id,
    IFNULL(service.description, '') AS service,
    IFNULL(sku.id, '') AS sku_id,
    IFNULL(sku.description, '') AS sku,
    IF(
      usage_start_time >= TIMESTAMP(
        PARSE_DATE('%Y%m%d', CONCAT(@month, '01')), 'America/Los_Angeles')
      AND usage_start_time < TIMESTAMP(
        DATE_ADD(PARSE_DATE('%Y%m%d', CONCAT(@month, '01')), INTERVAL 1 MONTH),
        'America/Los_Angeles'),
      usage_start_time,
      NULL
    ) AS used_at,
    currency,
    IF(currency = 'USD', 1, currency_conversion_rate) AS rate,
    ARRAY_CONCAT(
      [STRUCT('' AS type, IFNULL(cost, 0) AS amount)],
      ARRAY(
        SELECT AS STRUCT
          IFNULL(NULLIF(credit.type, ''), 'UNKNOWN') AS type,
          IFNULL(credit.amount, 0) AS amount
        FROM UNNEST(credits) AS credit
      )
    ) AS parts
  FROM TABLE_NAME
  WHERE invoice.month = @month
),
amounts AS (
  SELECT
    bill.project,
    bill.chosen,
    IF(bill.kind IN ('tax', 'rounding', 'other'), '', bill.global_name) AS global_name,
    IF(bill.kind IN ('tax', 'rounding', 'other') OR bill.global_name != '', '', bill.name)
      AS name,
    IF(bill.kind IN ('tax', 'rounding', 'other') OR bill.global_name != '', '', bill.zone)
      AS zone,
    bill.region,
    bill.service_id,
    bill.sku_id,
    bill.kind,
    part.type AS credit,
    bill.service,
    bill.sku,
    CAST(part.amount AS NUMERIC) AS amount,
    CAST(IF(bill.rate > 0, part.amount / bill.rate, 0) AS NUMERIC) AS usd,
    (part.amount != 0 AND NOT IFNULL(bill.rate > 0, FALSE)) AS unrated,
    bill.currency,
    bill.used_at
  FROM bill, UNNEST(bill.parts) AS part
)
SELECT
  GROUPING(kind) AS is_total,
  project,
  global_name,
  name,
  zone,
  region,
  service_id,
  sku_id,
  kind,
  credit,
  MIN(IF(chosen, service, NULL)) AS service,
  MIN(IF(chosen, sku, NULL)) AS sku,
  SUM(IF(chosen, amount, 0)) AS amount,
  SUM(IF(chosen, usd, 0)) AS usd,
  LOGICAL_OR(chosen AND unrated) AS unrated,
  MIN(IF(chosen, currency, NULL)) AS first_currency,
  MAX(IF(chosen, currency, NULL)) AS last_currency,
  LOGICAL_OR(NOT chosen) AS other_projects,
  FORMAT_TIMESTAMP('%Y-%m-%dT%H:%M:%SZ', MIN(used_at), 'UTC') AS first_usage,
  FORMAT_TIMESTAMP('%Y-%m-%dT%H:%M:%SZ', MAX(used_at), 'UTC') AS last_usage
FROM amounts
GROUP BY GROUPING SETS (
  (chosen, project, global_name, name, zone, region, service_id, sku_id, kind, credit),
  ()
)
HAVING chosen OR GROUPING(kind) = 1
"""
# The standard export has the same columns, but not the resource.
STANDARD_BILL = DETAILED_BILL.replace("resource.global_name", "NULL").replace(
    "resource.name", "NULL"
)
# For a table that is too large to read in full: only what Google loaded from one month before the
# month on. Rows that were loaded just now can have no time of loading yet. Google documents that
# time for the detailed export only, and not whether late rows are always within this margin.
RECENT_BILL = DETAILED_BILL.replace(
    "WHERE invoice.month = @month",
    """WHERE invoice.month = @month
    AND (
      _PARTITIONTIME >= TIMESTAMP(
        DATE_SUB(PARSE_DATE('%Y%m%d', CONCAT(@month, '01')), INTERVAL 1 MONTH))
      OR _PARTITIONTIME IS NULL
    )""",
)
Row = namedtuple(
    "Row",
    "is_total project global_name name zone region service_id sku_id kind credit service sku "
    "amount usd unrated first_currency last_currency other_projects first_usage last_usage",
)
Table = namedtuple("Table", "project dataset name")
# `projects` are the IDs that it is about, `runs_in` the one that Google counts it for, and `job`
# its name there, or None for a test run. `recent` is whether it is RECENT_BILL.
Question = namedtuple("Question", "table month projects runs_in location job recent")

# --- Google access ----------------------------------------------------------------------------

PROJECT_ID = r"(?:[a-z0-9.-]{1,100}:)?[a-z][a-z0-9-]{3,61}[a-z0-9]"  # old ones have a domain
EXPORT_TABLE = (
    "gcp_billing_export_(?:resource_)?v1_[0-9A-F]{6}(?P<sign>[-_])[0-9A-F]{6}(?P=sign)[0-9A-F]{6}"
)
PLACES = {
    "{project}": PROJECT_ID.replace(":)", "%3A)"),
    "{place}": "[a-z0-9-]{1,63}",
    "{name}": "[a-z0-9-]{1,64}",
    "{dataset}": "[A-Za-z0-9_]{1,1024}",
    "{table}": EXPORT_TABLE,
    "{job}": "migrateiq_[0-9a-f]{32}",
}


def path_pattern(template):
    """The regular expression for the paths that a template allows."""
    pattern = re.escape(template)
    for place, allowed in PLACES.items():
        pattern = pattern.replace(re.escape(place), allowed)
    return re.compile(pattern)


def is_allowed(call, target):
    """Whether this is a request on the list, with its fields and no other parameter."""
    path, _, query = target.partition("?")
    if call not in ALLOWED_CALLS or not path_pattern(call.path).fullmatch(path):
        return False
    pairs = urllib.parse.parse_qsl(query, keep_blank_values=True)
    sent = dict(pairs)
    always = {**call.fixed, "fields": call.fields, "prettyPrint": "false"}
    return (
        len(sent) == len(pairs)
        and always.items() <= sent.items()
        and sent.keys() - always.keys() <= {*call.chosen, "pageToken"}
    )


def is_detailed(table):
    return table.name.startswith("gcp_billing_export_resource_")


def parameter(name, kind, value):
    return {"name": name, "parameterType": kind, "parameterValue": value}


def body_of(call, target, question):
    """The body of a request, or None. Only a question about the bill has one.

    It is made here, right before it is sent, so nothing else can change what is asked.
    """
    if question is None:
        if call not in (CHECK_QUESTION, START_QUESTION):
            return None
        raise Stop("Stopped: the collector tried a request without its question.")
    table, runs_in = question.table, urllib.parse.quote(question.runs_in, safe="")
    usable = (
        call == (START_QUESTION if question.job else CHECK_QUESTION)
        and target.partition("?")[0] == call.path.format(project=runs_in)
        and all(
            re.fullmatch(pattern, value)
            for pattern, value in (
                (PROJECT_ID, table.project),
                (PLACES["{dataset}"], table.dataset),
                (EXPORT_TABLE, table.name),
                ("20[0-9]{2}(0[1-9]|1[0-2])", question.month),
                ("[A-Za-z0-9-]{1,40}", question.location),
                (PLACES["{job}"], question.job or "migrateiq_" + 32 * "0"),
                *((PROJECT_ID, one) for one in question.projects),
            )
        )
        and (is_detailed(table) or not question.recent)
    )
    if not usable:
        raise Stop("Stopped: the collector tried a question that is not its own.")
    text = DETAILED_BILL if is_detailed(table) else STANDARD_BILL
    if question.recent:
        text = RECENT_BILL
    job = {"jobId": question.job} if question.job else {}
    strings = {"type": "ARRAY", "arrayType": {"type": "STRING"}}
    projects = {"arrayValues": [{"value": one} for one in question.projects]}
    return json.dumps(
        {
            "jobReference": {"projectId": question.runs_in, "location": question.location, **job},
            "configuration": {
                "dryRun": not question.job,
                "jobTimeoutMs": str(MAX_QUESTION_SECONDS * 1000),
                "query": {
                    "query": text.replace("TABLE_NAME", f"`{'.'.join(table)}`"),
                    "useLegacySql": False,
                    # For an answer that it still has, Google does not say which tables were read.
                    "useQueryCache": False,
                    "maximumBytesBilled": str(MAX_BYTES_BILLED),
                    "parameterMode": "NAMED",
                    "queryParameters": [
                        parameter("month", {"type": "STRING"}, {"value": question.month}),
                        parameter("projects", strings, projects),
                    ],
                },
            },
        }
    ).encode()


def parse_answer(content):
    """The JSON object, or None."""

    def refuse(_):
        raise ValueError("not a number")

    try:
        answer = json.loads(content, parse_constant=refuse)
    except (ValueError, RecursionError):
        return None
    return answer if isinstance(answer, dict) else None


def listed(value):
    return value if isinstance(value, list) else []


def about(value):
    return value if isinstance(value, dict) else {}


def error_codes(answer):
    """Google's short codes for the problem, such as SERVICE_DISABLED. The first says the most."""
    error = about(about(answer).get("error"))
    entries = [*listed(error.get("details")), *listed(error.get("errors"))]
    found = [*(about(one).get("reason") for one in entries), error.get("status")]
    return [one for one in found if isinstance(one, str) and re.fullmatch(r"[A-Za-z_]{1,64}", one)]


def switched_off_in(answer):
    """The project in which a service is switched off, or "" if Google does not say which.

    It need not be the one that was asked for: some services look at the project that a request is
    counted for. Then nothing is known about the project that was asked for.
    """
    error = about(about(answer).get("error"))
    for one in listed(error.get("details")):
        consumer = about(about(one).get("metadata")).get("consumer")
        if isinstance(consumer, str):
            return consumer.split("/")[-1]
    named = re.search(r"\bproject (\S+) before\b", str(error.get("message")))
    return named[1] if named else ""


def asked_wait(headers):
    """The seconds that Google asks to wait."""
    values = [value for name, value in headers.items() if name.lower() == "retry-after"]
    return max([int(one) for one in values if re.fullmatch(r"[0-9]{1,6}", one)], default=0)


class Pace:
    """Keeps requests under a limit: at most `count` in any `seconds`, for each pair.

    There is one of each service for all threads, so the limit is that of the whole program.
    """

    def __init__(self, limits):
        self._limits = limits
        self._times = []
        self._held_until = 0
        self.problem = None  # the answer of Google that asked for the longest wait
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
            moment = max([now, self._held_until, *free])
            self._times.append(moment)
            return moment - now

    def hold(self, seconds, problem):
        """Google asked one thread to wait. The others must not send in the meantime."""
        with self._lock:
            until = time.monotonic() + seconds
            if until > self._held_until:
                self._held_until, self.problem = until, problem

    def held(self):
        """The seconds that are left of such a wait."""
        with self._lock:
            left = self._held_until - time.monotonic()
            return left if left > 0.001 else 0  # clocks are not exact


class Google:
    """The only way out of this program: to Google, and to the gcloud CLI for the sign-in."""

    def __init__(self):
        self._tls = ssl.create_default_context()
        self._lock = threading.Lock()
        self._token = None
        self.stopped = threading.Event()  # ends the waiting of all threads
        self.reasons = []  # why it was stopped. The first counts, the others follow from it
        self._paces = {host: Pace(limits) for host, limits in PACES.items()}

    def _ask_gcloud(self, command):
        """What a command of the gcloud CLI prints, or nothing. Its messages are not shown."""
        try:
            done = subprocess.run(  # noqa: S603 - a fixed list, no shell
                command,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=120,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise Stop("The gcloud CLI did not answer. Run the same command again.") from None
        except OSError:
            raise Stop(
                "The gcloud CLI was not found. "
                "Open Cloud Shell in the Google Cloud console and run it there."
            ) from None
        return done.stdout.decode("utf-8", "replace").strip() if done.returncode == 0 else ""

    def _sign_in(self):
        token = self._ask_gcloud(TOKEN_COMMAND)
        if not re.fullmatch(r"[A-Za-z0-9._~+/=-]+", token):
            if self._token:
                raise Stop(
                    "Your Google sign-in has expired. Run: gcloud auth login\n"
                    "Then run the same command again."
                )
            raise Stop(
                "No Google sign-in found. Open Cloud Shell in the Google Cloud console, choose "
                "Authorize if it asks, and run it there. Or run: gcloud auth login"
            )
        self._token = token

    def account(self):
        """The signed-in account, or nothing if that is not known."""
        found = self._ask_gcloud(ACCOUNT_COMMAND)
        return found if re.fullmatch(r"[^\s@]+@[^\s@]+", found) else ""

    def _current_token(self, refused=None):
        """The token. `refused` is one that Google did not accept, so it is replaced."""
        with self._lock:
            if self._token is None or self._token == refused:
                self._sign_in()
            return self._token

    def stop(self, why):
        """Ends the work of all threads."""
        self.reasons.append(why)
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

    def _exchange(self, call, target, token, body=None):
        """One request and its answer. http.client never follows a redirect."""
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {token}",
            "User-Agent": "migrateiq-gcp-collector",
        }
        if body is not None:
            headers["Content-Type"] = "application/json"
        # The scanner warns that Python before 3.4.3 does not check certificates by itself. Here
        # `_tls` always does, and a test makes sure of it.
        # nosemgrep: python.lang.security.audit.httpsconnection-detected.httpsconnection-detected
        connection = http.client.HTTPSConnection(call.host, timeout=TIMEOUT, context=self._tls)
        try:
            connection.request(call.method, target, body=body, headers=headers)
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

    def _send(self, call, target, question, most):
        """Sends a request, again if Google is busy. Every request goes through here."""
        if not is_allowed(call, target):
            raise Stop("Stopped: the collector tried a request that is not on its list.")
        body = body_of(call, target, question)
        pace = self._paces[call.host]
        tries, waited, refused = 0, 0, None
        while True:
            # Before the wait, because a new sign-in takes time. Requests that wait for it would
            # then all be sent at the same moment.
            token = self._current_token(refused)
            self._wait_for_turn(pace)
            try:
                status, headers, content = self._exchange(call, target, token, body)
            except (OSError, http.client.HTTPException):
                status, headers, content = 0, {}, b""
            if len(content) > MAX_ANSWER_BYTES:
                raise Problem("the answer is too large")
            if status == 401 and refused is None:
                refused = token
                continue
            answer = parse_answer(content)
            if status == 200 and answer is not None:
                return answer
            codes = error_codes(answer)
            text = f"HTTP {status} {codes[0] if codes else ''}".strip()
            problem = Problem(text if status else "no connection", status)
            if status == 403 and not SWITCHED_OFF.isdisjoint(codes):
                problem.off_in = switched_off_in(answer)
            too_often = status == 429 or (status == 403 and not TOO_OFTEN.isdisjoint(codes))
            # 0 is no connection, and 200 an answer that was cut off.
            if not too_often and status not in {0, 200, *BUSY}:
                raise problem
            tries += 1
            wait = max(asked_wait(headers), 2**tries)
            waited += wait
            # Only if Google asked for it: after HTTP 500, the others need not wait. Also when this
            # request gives up, or else the next one would be sent at once.
            if too_often or asked_wait(headers):
                pace.hold(wait, problem)
            if tries >= most or waited > MAX_WAIT:
                raise problem
            if wait >= 30:
                say(f"  Google is busy. Waiting {wait} seconds.")
            self.wait(wait)

    def pages(self, call, places=None, query=None, question=None, most=MAX_TRIES):
        """The answer, and the next ones as long as Google gives a token for them.

        `question` is for BigQuery, and `most` how often it tries if Google is busy.
        """
        quoted = {name: urllib.parse.quote(one, safe="") for name, one in (places or {}).items()}
        path = call.path.format(**quoted)
        query = {**(query or {}), **call.fixed, "fields": call.fields, "prettyPrint": "false"}
        seen = set()
        while True:
            answer = self._send(call, f"{path}?{urllib.parse.urlencode(query)}", question, most)
            yield answer
            token = answer.get("nextPageToken") or answer.get("pageToken")
            if not token:
                return
            if not isinstance(token, str) or len(token) > MAX_PAGE_TOKEN:
                raise Problem("Google's token for the next page is not usable")
            if token in seen or len(seen) == MAX_PAGES:
                raise Problem("the list does not end")
            seen.add(token)
            query["pageToken"] = token

    def call(self, call, places=None, *more, **options):
        """One answer, for requests whose answers have no pages."""
        return next(self.pages(call, places, *more, **options))


def in_threads(google, items, work, count):
    """Runs work(item) for all items, `count` at a time. The first Stop or Ctrl+C ends all."""
    waiting = list(items)[::-1]

    def run():
        try:
            while not google.stopped.is_set():
                try:
                    item = waiting.pop()
                except IndexError:
                    return
                work(item)
        except BaseException as error:
            google.stop(error)

    # As daemons, they do not keep the program running when it is stopped.
    threads = [threading.Thread(target=run, daemon=True) for _ in range(min(count, len(waiting)))]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            while thread.is_alive() and not google.stopped.is_set():
                thread.join(0.2)
        google.wait(0)  # ends here if a thread has stopped
    except BaseException as error:  # Ctrl+C too
        google.stop(error)
        for thread in threads:
            thread.join(0.25)  # most end at once. One that waits for an answer is left behind
        raise google.reasons[0] from None


# --- Values -----------------------------------------------------------------------------------

# Control characters, invisible formatting, broken halves of characters and line separators.
INVISIBLE = {"Cc", "Cf", "Cs", "Zl", "Zp"}
GUID = re.compile("[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}")
BILLING_ACCOUNT = re.compile(
    r"(?<![0-9A-Za-z])[0-9A-Fa-f]{6}([-_])[0-9A-Fa-f]{6}\1[0-9A-Fa-f]{6}(?![0-9A-Za-z])"
)
LETTERS = "A-Za-z0-9\x80-\U0010ffff"  # everything outside ASCII counts as a letter
EMAIL = re.compile(rf"[{LETTERS}._%+-]+@[{LETTERS}-]+(?:\.[{LETTERS}-]+)+")


def visible(value):
    """The text without invisible characters. What is longer than all of Google's names is cut."""
    text = value[:1000] if isinstance(value, str) else ""
    if text.isascii() and text.isprintable():
        return text
    kept = "".join(one for one in text if unicodedata.category(one) not in INVISIBLE)
    return unicodedata.normalize("NFC", kept)


def lower(text):
    """In lower case, with the same length: a letter of Turkish would become two."""
    return "".join(one.lower() if len(one.lower()) == 1 else one for one in text)


class Names:
    """Replaces what the file must not have: project IDs and numbers, e-mail addresses and IDs."""

    def __init__(self, known):
        """`known`: IDs and numbers of all projects that the program has seen."""
        self._known = {one.lower() for one in known if one}
        self._lengths = sorted({len(one) for one in self._known}, reverse=True)
        self._done = {}  # many names are used more than once

    def replace(self, value):
        text = visible(value)
        if text not in self._done:
            found = self._without_projects(text)
            if "@" in found:
                found = EMAIL.sub("EMAIL", found)
            self._done[text] = BILLING_ACCOUNT.sub("ID", GUID.sub("ID", found))
        return self._done[text]

    def _without_projects(self, text):
        """The longest first, also inside a word. What was replaced is not looked at again."""
        pieces = [text]  # every second one was replaced
        for length in self._lengths:
            found = []
            for place, piece in enumerate(pieces):
                found += [piece] if place % 2 else self._split(piece, length)
            pieces = found
        return "".join(pieces)

    def _split(self, text, length):
        if len(text) < length:
            return [text]
        found, start, place, small = [], 0, 0, lower(text)
        while place + length <= len(text):
            if small[place : place + length] in self._known:
                found += [text[start:place], "PROJECT"]
                start = place = place + length
            else:
                place += 1
        return [*found, text[start:]]

    def text(self, value, limit=LONG_TEXT):
        """For the file. None if nothing is left."""
        return self.replace(value).strip()[:limit].strip() or None

    def part(self, value):
        """One part of an ID: in lower case, except for what was put in."""
        found = self.replace(lower(visible(value))).strip()
        return found if found and "/" not in found else None


def required(value):
    if value is None:
        raise ValueError("a value is missing")
    return value


def last_part(value):
    """Google often gives a URL where a name is meant."""
    return value.rstrip("/").split("/")[-1] if isinstance(value, str) else ""


def matching(pattern, text):
    if not isinstance(text, str) or not re.fullmatch(pattern, text):
        raise ValueError("a value has another form than expected")
    return text


def location(value):
    """A region, a zone or the location of a bucket."""
    return matching("[a-z0-9-]{1,32}", last_part(value).lower())


def region_of(zone):
    return location(zone.rpartition("-")[0])


def code(value):
    """Google's own word in lower case, such as a type of disk."""
    return matching("[a-z0-9_-]{1,64}", last_part(value).lower())


def capital_code(value):
    return matching("[A-Z][A-Z0-9_]{0,63}", value)


def edition_of(row):
    found = row.get("edition")
    return None if found in (None, "", "EDITION_UNSPECIFIED") else code(found)


def whole(value, low, high):
    """A whole number in this range, or None. Google writes large ones as text."""
    if isinstance(value, str) and re.fullmatch("[0-9]{1,19}", value):
        value = int(value)
    if type(value) is not int:
        return None
    return value if low <= value <= high else None


def gib(megabytes):
    """Memory in GiB, or None."""
    found = whole(megabytes, 1, 100_000 * 1024)
    return round(found / 1024, 4) if found else None


def time_text(moment):
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_time(value):
    """Google's time as a datetime, or None. It can have nine digits after the seconds."""
    if not isinstance(value, str):
        return None
    found = re.fullmatch(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?(Z|[+-]\d\d:\d\d)", value)
    if not found:
        return None
    try:
        text = found[1] + ("+00:00" if found[3] == "Z" else found[3])
        moment = datetime.strptime(text, "%Y-%m-%dT%H:%M:%S%z")
        return moment.astimezone(UTC) if moment.year >= 2000 else None  # the year 1970 is no time
    except (ValueError, OverflowError):
        return None


def created(value):
    moment = read_time(value)
    return time_text(moment) if moment else None


# --- Lists of resources, as Google gives them -------------------------------------------------
#
# Each function gives the rows, and a text if something is missing in them, or None.

NOT_REACHED = "Google could not reach all places"
INCOMPLETE = {"LIST_OVERHEAD_QUOTA_EXCEED", "PARTIAL_SUCCESS", "UNREACHABLE"}


def objects(value):
    """The rows of a list. One that is no object becomes an empty one, and is left out later."""
    return [about(one) for one in value or []]


def is_incomplete(part):
    return about(part.get("warning")).get("code") in INCOMPLETE


def read_everywhere(google, call, project, name, query=None):
    """A list of Compute Engine with one part for each zone and region."""
    rows, gap = [], None
    for page in google.pages(call, {"project": project}, query):
        if page.get("unreachables") or is_incomplete(page):
            gap = NOT_REACHED
        for scope in (page.get("items") or {}).values():
            rows += objects(scope.get(name))
            if is_incomplete(scope):
                gap = NOT_REACHED
    return rows, gap


def read_list(google, call, name, places=None, query=None):
    """A list of the other services."""
    rows, gap = [], None
    for page in google.pages(call, places, query):
        rows += objects(page.get(name))
        warnings = {about(one).get("code") for one in listed(page.get("warnings"))}
        if page.get("unreachable") or warnings & {"REGION_UNREACHABLE", "INTERNAL_STATE_FAILURE"}:
            gap = NOT_REACHED
    return rows, gap


def read_sql_instances(google, project):
    """Without those that only describe a server elsewhere."""
    rows, gap = read_list(google, LIST_SQL_INSTANCES, "items", {"project": project})
    return [one for one in rows if one.get("instanceType") != "ON_PREMISES_INSTANCE"], gap


def read_commitments(google, project):
    rows, gap = read_everywhere(google, LIST_COMMITMENTS, project, "commitments")
    return [one for one in rows if one.get("status") not in ("CANCELLED", "EXPIRED")], gap


def read_kubernetes(google, project):
    """The numbers of the servers that are nodes of Kubernetes. Google gives nothing else."""
    rows, gap = read_everywhere(google, LIST_KUBERNETES_SERVERS, project, "instances")
    return [str(one["id"]) for one in rows], gap


def read_managed_groups(google, project):
    """[(zone or region, name of the group, URLs of its servers)]"""
    rows, gap = read_everywhere(google, LIST_MANAGED_GROUPS, project, "instanceGroupManagers")
    found, failures = [], []

    def read(row):
        if len(failures) >= MAX_FAILURES:
            return
        kind = LIST_SERVERS_OF_ZONE_GROUP if row.get("zone") else LIST_SERVERS_OF_REGION_GROUP
        try:
            place, name = location(row.get("zone") or row.get("region")), row["name"]
            here = {"project": project, "place": place, "name": name}
            servers, _ = read_list(google, kind, "managedInstances", here)
            found.append((place, name, [one["instance"] for one in servers if one.get("instance")]))
        except Stop:
            raise
        except Exception as error:
            if status_of(error) != NOT_FOUND:  # deleted since the list was read
                failures.append(error)

    in_threads(google, rows, read, THREADS)
    if failures:
        gap = f"groups without an answer: {reason(failures[0])}"
    # Which ones were tried depends on chance, and the file must not.
    return [] if len(failures) >= MAX_FAILURES else sorted(found), gap


# --- Figures of Cloud Monitoring --------------------------------------------------------------

CPU = "compute.googleapis.com/instance/cpu/utilization"  # a share: 1 is 100 percent
AGENT_MEMORY = "agent.googleapis.com/memory/percent_used"  # only with Google's Ops Agent
E2_MEMORY_USED = "compute.googleapis.com/instance/memory/balloon/ram_used"
E2_MEMORY_SIZE = "compute.googleapis.com/instance/memory/balloon/ram_size"
SQL_STORAGE = "cloudsql.googleapis.com/database/disk/bytes_used"
ALLOYDB_STORAGE = "alloydb.googleapis.com/cluster/storage/usage"
SPANNER_STORAGE = "spanner.googleapis.com/instance/storage/used_bytes"
BUCKET_SIZES = "storage.googleapis.com/storage/v2/total_bytes"


def read_series(google, call, project, metric, now, days, period, aligner, take, more=None):
    """Gives each series of a metric to take(labels of the resource, of the metric, points).

    A long series can come in several parts. Returns the text for something that is missing.
    """
    end = now.replace(minute=0, second=0, microsecond=0)
    more = dict(more or {})
    condition = more.pop("filter", "")
    query = {
        # One project can show the figures of others. Theirs must not come twice.
        "filter": f'metric.type = "{metric}" AND project = "{project}"{condition}',
        "interval.startTime": time_text(end - timedelta(days=days)),
        "interval.endTime": time_text(end),
        "aggregation.alignmentPeriod": f"{period}s",
        "aggregation.perSeriesAligner": aligner,
        **more,
    }
    gap = None
    try:
        for page in google.pages(call, {"project": project}, query):
            if page.get("unreachable") or page.get("executionErrors"):
                gap = "Google could not give all figures"
            for one in page.get("timeSeries") or []:
                labels = about(about(one.get("metric")).get("labels"))
                take(one["resource"]["labels"], labels, one.get("points") or [])
    except Problem as problem:
        if problem.status != NOT_FOUND:
            raise
        # Nothing in this project has ever sent this figure.
    return gap


def figure(point):
    """The value of a point, or None. Google writes whole numbers as text."""
    value = point["value"]
    found = value.get("doubleValue", value.get("int64Value"))
    if isinstance(found, str) and re.fullmatch("-?[0-9]{1,19}", found):
        found = int(found)
    if type(found) not in (int, float) or not math.isfinite(found):
        return None
    return float(found)


def usage(averages, highest):
    """Usage from the averages of each quarter of an hour, or None without any."""
    if not averages:
        return None
    values = sorted(min(max(one, 0.0), 100.0) for one in averages)
    average = round(math.fsum(values) / len(values), 4)
    # 95th percentile, nearest rank
    p95 = round(values[(95 * len(values) + 99) // 100 - 1], 4)
    return {
        "hours": min((len(values) + 3) // 4, USAGE_DAYS * 24),
        "average": average,
        "p95": p95,
        "maximum": max(average, p95, round(min(highest, 100.0), 4)),
    }


def read_usage(google, project, now, metric, scale, condition=""):
    """{number of the server: usage} from a figure that is a percentage, or a share of 1."""
    averages, highest = {}, {}

    def values(points):
        return [one * scale for one in map(figure, points) if one is not None]

    def take_average(labels, _, points):
        averages.setdefault(labels["instance_id"], array("d")).extend(values(points))

    def take_highest(labels, _, points):
        server = labels["instance_id"]
        highest[server] = max([highest.get(server, 0.0), *values(points)])

    more = {"filter": condition}
    asked = (google, READ_PERCENTAGES, project, metric, now, USAGE_DAYS, QUARTER)
    gap = read_series(*asked, "ALIGN_MEAN", take_average, more)
    gap = read_series(*asked, "ALIGN_MAX", take_highest, more) or gap
    found = {one: usage(values, highest.get(one, 0.0)) for one, values in averages.items()}
    return found, gap


def read_e2_memory(google, project, now):
    """{number of the server: usage}: memory in use, divided by the memory at the same time."""
    end = now.replace(minute=0, second=0, microsecond=0)
    places = {}  # there are only 1,344 different times

    def place_of(point):
        text = point["interval"]["endTime"]
        if text not in places:
            places[text] = int((end - required(read_time(text))).total_seconds()) // QUARTER
        return places[text]

    def read(metric, aligner):
        found = {}

        def take(labels, _, points):
            row = found.setdefault(labels["instance_id"], array("d", [math.nan]) * QUARTERS)
            for point in points:
                place, value = place_of(point), figure(point)
                if value is not None and 0 <= place < QUARTERS:
                    row[place] = value

        asked = (google, READ_FIGURES, project, metric, now, USAGE_DAYS, QUARTER, aligner)
        return found, read_series(*asked, take)

    size, first = read(E2_MEMORY_SIZE, "ALIGN_MEAN")
    used, second = read(E2_MEMORY_USED, "ALIGN_MEAN")
    peak, third = read(E2_MEMORY_USED, "ALIGN_MAX")

    def percent(rows, server):
        row, full = rows.get(server), size[server]
        shares = (100 * row[one] / full[one] for one in range(QUARTERS) if full[one] > 0)
        return [one for one in shares if not math.isnan(one)] if row else []

    found = {one: usage(percent(used, one), max(percent(peak, one), default=0.0)) for one in size}
    return found, first or second or third


def read_newest(google, project, now, metric, days, group=""):
    """[(labels of the resource, of the metric, newest value)], from hourly averages.

    With `group`, Google adds up all series that have the same value of this label.
    """
    newest, times = {}, {}

    def take(labels, kind, points):
        key = tuple(sorted(labels.items())), tuple(sorted(kind.items()))
        for point in points:
            text, value = point["interval"]["endTime"], figure(point)
            if text not in times:
                times[text] = required(read_time(text))
            if value is not None and (key not in newest or times[text] > newest[key][0]):
                newest[key] = times[text], value

    more = {}
    if group:
        more = {"aggregation.crossSeriesReducer": "REDUCE_SUM", "aggregation.groupByFields": group}
    asked = (google, READ_FIGURES, project, metric, now, days, 3600, "ALIGN_MEAN")
    gap = read_series(*asked, take, more)
    # One class of a bucket that was emptied stops reporting. Its last size must not count.
    latest = {}
    for (labels, _), (when, _) in newest.items():
        latest[labels] = max(when, latest.get(labels, when))
    return [
        (dict(labels), dict(kind), value)
        for (labels, kind), (when, value) in sorted(newest.items())
        if when >= latest[labels] - timedelta(days=1)
    ], gap


# --- One project ------------------------------------------------------------------------------

# `id` and `number` never go into the file. `name` is the one for the file, and `account` the ID of
# the billing account, or None if it could not be read.
Project = namedtuple("Project", "key id number name account")


class Reader:
    """Reads one project. What an earlier run read is in `saved`, and is not read again.

    `found` holds the rows of Google. They become entries of the file when all projects are read,
    so that the file does not depend on which one was the fastest.
    """

    def __init__(self, google, saved, project, count):
        self.google = google
        self.saved = saved
        self.project = project
        self.found = {}
        self.unread = set()
        self.failed = set()  # steps with a gap
        self._count = count
        self._off = set()  # services that are switched off in this project
        self._said = set()

    def note(self, what, why):
        """Marks a part as not read and tells the customer. The run continues."""
        self.unread.add(what)
        text = f"Could not read all of {what.replace('_', ' ')} ({why})"
        if text not in self._said:
            self._said.add(text)
            say(f"  {self.project.key} {self.project.name}: {text}")

    def part(self, step, unread_as, host, read, *args):
        """Reads one part. If that fails, it is empty and noted."""
        rows, gap = [], None
        if step in self.saved.steps:
            rows = self.saved.steps[step]
        elif host not in self._off or host == MONITORING_HOST:
            try:
                if host not in self._off:
                    rows, gap = read(self.google, *args)
            except Stop:
                raise
            except Exception as error:
                here = (self.project.id, self.project.number)
                if isinstance(error, Problem) and error.off_in and error.off_in in here:
                    self._off.add(host)
                else:
                    gap = reason(error)
            # When another service is off, it has nothing. Here, only the figures are missing.
            if host == MONITORING_HOST and host in self._off:
                gap = "Cloud Monitoring is switched off in this project"
            if gap:
                self.failed.add(step)
                self.note(unread_as, gap)
            else:
                self.saved.keep(step, rows)
        self.found[step] = rows
        self._count(step, rows)
        return rows

    def compute(self, step, call, name, unread_as=None):
        return self.part(
            step, unread_as or step, COMPUTE_HOST, read_everywhere, call, self.project.id, name
        )

    def figures(self, step, unread_as, read, *args):
        return self.part(step, unread_as, MONITORING_HOST, read, self.project.id, *args)

    def read(self, now):
        project = self.project.id
        here = {"project": project}
        servers = self.compute("servers", LIST_SERVERS, "instances")
        self.compute("disks", LIST_DISKS, "disks")
        if servers:
            for step, read in (
                ("kubernetes", read_kubernetes),
                ("managed_groups", read_managed_groups),
            ):
                self.part(step, step, COMPUTE_HOST, read, project)
        self.part("commitments", "commitments", COMPUTE_HOST, read_commitments, project)
        if self.compute("node_groups", LIST_NODE_GROUPS, "nodeGroups"):
            self.compute("node_templates", LIST_NODE_TEMPLATES, "nodeTemplates", "sizes")

        step = "sql_instances"
        databases = self.part(step, step, SQL_HOST, read_sql_instances, project)
        if databases:
            self.part("tiers", "sizes", SQL_HOST, read_list, LIST_SQL_TIERS, "items", here)
        alloydb = ("alloydb", ALLOYDB_HOST, read_list)
        clusters = self.part("alloydb_clusters", *alloydb, LIST_ALLOYDB_CLUSTERS, "clusters", here)
        if clusters:
            self.part("alloydb_instances", *alloydb, LIST_ALLOYDB_INSTANCES, "instances", here)
        spanner = ("spanner_instances", "spanner_instances", SPANNER_HOST, read_list)
        spanner = self.part(*spanner, LIST_SPANNER_INSTANCES, "instances", here)
        buckets = ("buckets", "buckets", STORAGE_HOST, read_list)
        buckets = self.part(*buckets, LIST_BUCKETS, "items", None, here)

        if servers:
            self.figures("cpu", "usage", read_usage, now, CPU, 100)
            used = ' AND metric.labels.state = "used"'
            agent = self.figures("agent_memory", "usage", read_usage, now, AGENT_MEMORY, 1, used)
            if any(
                last_part(one.get("machineType")).startswith("e2-")
                and str(one.get("id")) not in agent
                for one in servers
            ):
                self.figures("e2_memory", "usage", read_e2_memory, now)
        for rows, step, metric, days, group in (
            # A stopped database sends nothing. Its last size is still right.
            (databases, "sql_storage", SQL_STORAGE, USAGE_DAYS, ""),
            (clusters, "alloydb_storage", ALLOYDB_STORAGE, 1, ""),
            # It has a series for each database, whose names are not asked for.
            (spanner, "spanner_storage", SPANNER_STORAGE, 1, "resource.labels.instance_id"),
            (buckets, "bucket_sizes", BUCKET_SIZES, 3, ""),  # measured once a day
        ):
            if rows:
                self.figures(step, "storage_used", read_newest, now, metric, days, group)


# --- Sizes ------------------------------------------------------------------------------------


def read_machine_type(google, project, wanted):
    zone, name = wanted
    row = google.call(READ_MACHINE_TYPE, {"project": project, "place": zone, "name": name})
    required(whole(row.get("guestCpus"), 1, MAX_VCPUS))
    required(gib(row.get("memoryMb")))
    return row, None


def read_memory_of_type(google, project, name):
    """({region: MB}, gap). AlloyDB names a type, and not how much memory it has."""
    query = {"filter": f'name = "{name}"'}
    rows, gap = read_everywhere(google, FIND_MACHINE_TYPE, project, "machineTypes", query)
    found = {}
    for row in sorted(rows, key=lambda one: one["zone"], reverse=True):
        found[region_of(location(row["zone"]))] = row["memoryMb"]
    if not found:
        raise Problem("no such type", NOT_FOUND)
    return found, gap


def read_sizes(google, saved, readers):
    """({(zone, type): row}, {type: {region: MB}}) of all types that are used.

    They are the same in all projects, so each is read once in a run: in the first project that uses
    it, or in one of the next two if that gives no answer.
    """
    wanted = {}  # (what reads it, which): the projects that use it
    for reader in readers:
        for row in reader.found.get("servers", []):
            with contextlib.suppress(AttributeError, ValueError):
                one = (location(row.get("zone")), code(row.get("machineType")))
                wanted.setdefault((read_machine_type, one), {})[reader.project.id] = True
        for row in reader.found.get("alloydb_instances", []):
            with contextlib.suppress(AttributeError, ValueError):
                one = code(about(row.get("machineConfig")).get("machineType"))
                wanted.setdefault((read_memory_of_type, one), {})[reader.project.id] = True
    failures, partial = [], {}  # a type with a gap is used, but read again by the next run

    def step_of(one):
        return " ".join([one[1]] if isinstance(one[1], str) else one[1])

    def read(one):
        step = step_of(one)
        if step in saved.steps or len(failures) >= MAX_FAILURES:
            return
        problem = None
        for project in list(wanted[one])[:3]:
            try:
                found, gap = one[0](google, project, one[1])
                (partial if gap else saved.steps)[step] = found
                return
            except Stop:
                raise
            except Exception as error:
                problem = error
        if status_of(problem) != NOT_FOUND:  # a type that Google no longer has
            failures.append(problem)

    if wanted:
        say(f"Reading {len(wanted)} machine types")
    in_threads(google, wanted, read, THREADS)
    saved.save()
    if failures:
        say(f"  Could not read all machine types ({reason(failures[0])})")
    # Which ones were tried depends on chance, and the file must not.
    steps = {} if len(failures) >= MAX_FAILURES else {**partial, **saved.steps}
    found = {read_machine_type: {}, read_memory_of_type: {}}
    for one in wanted:
        if step_of(one) in steps:
            found[one[0]][one[1]] = steps[step_of(one)]
    return tuple(found.values())


# --- IDs --------------------------------------------------------------------------------------


def resource_path(url):
    """(zone or region, name) of one of Google's URLs, such as
    https://www.googleapis.com/compute/v1/projects/shop/zones/asia-south1-a/instances/web
    """
    found = re.search(r"/(?:zones|regions)/([^/]+)/[A-Za-z]+/([^/]+)$", str(url))
    return (found[1], found[2]) if found else None


class Ids:
    """The IDs of all resources in the file. Google's hold the ID of the project."""

    def __init__(self, names):
        self._names = names
        self._given = {}  # (list, start of the ID, place, name): ID in the file
        self._taken = set()  # (list, ID in the file)
        self._counts = {}  # (list, ID in the file): the last number that was added to it

    def add(self, name, start, resources):
        """Gives IDs to [(place, name)] of the list `name`, in the order of Google's names.

        Two can become equal when a part is replaced. The later ones then get the next number whose
        result is not in use.
        """
        for place, original in sorted(set(resources)):
            one = (name, start, place, original)
            part = self._names.part(original)
            wanted = "/".join([start, *([place] if place else []), part or ""])
            if part is None or one in self._given or len(wanted) > ID_TEXT - 8:
                continue
            found = wanted
            while (name, found) in self._taken:
                self._counts[name, wanted] = self._counts.get((name, wanted), 1) + 1
                found = f"{wanted}-{self._counts[name, wanted]}"
            self._taken.add((name, found))
            self._given[one] = found

    def find(self, name, start, place, original):
        return self._given.get((name, start, place, original))

    def get(self, name, start, place, original):
        return required(self.find(name, start, place, original))


# --- Entries of the file ----------------------------------------------------------------------

SERVER_STATES = {
    "RUNNING": "running",
    "STOPPED": "stopped",
    "SUSPENDED": "suspended",
    "TERMINATED": "stopped",
}
LINUX_PROJECTS = {
    "almalinux-cloud",
    "centos-cloud",
    "cos-cloud",
    "debian-cloud",
    "fedora-coreos-cloud",
    "linux-sql-cloud",
    "oracle-linux-cloud",
    "rhel-cloud",
    "rhel-sap-cloud",
    "rocky-linux-accelerator-cloud",
    "rocky-linux-cloud",
    "suse-byos-cloud",
    "suse-cloud",
    "suse-sap-cloud",
    "ubuntu-os-cloud",
    "ubuntu-os-pro-cloud",
}
SHARED_CORE = "e2-(micro|small|medium)|f1-micro|g1-small|e2-custom-(micro|small|medium)-.*"
COMMITMENT_STATES = {
    "ACTIVE": "active",
    "CREATING": "creating",
    "NOT_YET_ACTIVE": "not_yet_active",
}
SQL_ENGINES = {"MYSQL": "mysql", "POSTGRES": "postgresql", "SQLSERVER": "sqlserver"}
SQL_ROLES = {
    "GREEN_INSTANCE": "green",
    "READ_POOL_INSTANCE": "read_pool",
    "READ_REPLICA_INSTANCE": "read_replica",
}
ALLOYDB_STATES = {"READY": "running", "STOPPED": "stopped"}
ALLOYDB_ROLES = {"READ_POOL": "read_pool", "SECONDARY": "secondary"}
BUCKET_KINDS = {
    "live-object": "live",
    "multipart-upload": "multipart",
    "noncurrent-object": "noncurrent",
    "soft-deleted-object": "soft_deleted",
}


def zone_of(row):
    return location(row["zone"])


def licence_path(url):
    """(project, name) of https://www.googleapis.com/compute/v1/projects/x/global/licenses/y"""
    found = re.search(r"projects/([^/]+)/global/licenses/([^/]+)$", str(url))
    if not found:
        raise ValueError("not a licence")
    return found[1], found[2]


def system_of(disks):
    """The operating system, from the disks of a server."""
    for one in disks:
        projects = {licence_path(url)[0] for url in listed(one.get("licenses"))}
        features = {about(each).get("type") for each in listed(one.get("guestOsFeatures"))}
        if one.get("boot") is True and ("WINDOWS" in features or "windows-cloud" in projects):
            return "windows"
    for one in disks:
        if LINUX_PROJECTS & {licence_path(url)[0] for url in listed(one.get("licenses"))}:
            return "linux"
    return "unknown"


def gpus_of(row, size):
    """(how many, which type). Some types of machine have them built in."""
    found = [
        (one.get("acceleratorCount"), one.get("acceleratorType"))
        for one in listed(row.get("guestAccelerators"))
    ] or [
        (one.get("guestAcceleratorCount"), one.get("guestAcceleratorType"))
        for one in listed(size.get("accelerators"))
    ]
    found = [(required(whole(count, 0, 1_000)), kind) for count, kind in found]
    found = [one for one in found if one[0]]
    count = sum(one for one, _ in found)
    return required(whole(count, 0, 1_000)), code(found[0][1]) if found else None


def disk_place(row):
    return location(row.get("zone") or row["region"])


def alloydb_path(row):
    """(region, cluster, instance or None)"""
    pattern = r"projects/[^/]+/locations/([a-z0-9-]{1,32})/clusters/([^/]+)(/instances/([^/]+))?"
    found = re.fullmatch(pattern, row["name"])
    if not found:
        raise ValueError("not a cluster")
    return found[1], found[2], found[4]


class Builder:
    """Makes the entries of one project from the rows of Google."""

    def __init__(self, reader, names, ids, server_types, alloydb_types):
        self.reader = reader
        self.key = reader.project.key
        self._names = names
        self._ids = ids
        self._server_types = server_types
        self._alloydb_types = alloydb_types

    def rows(self, step):
        return self.reader.found.get(step) or []

    def give_ids(self):
        def give(name, rows, path_of):
            found = []
            for row in rows:
                # A row without a place or name is left out later, and noted there.
                with contextlib.suppress(AttributeError, KeyError, TypeError, ValueError):
                    found.append(path_of(row))
            self._ids.add(name, self.key, found)

        for name, place_of in (
            ("servers", zone_of),
            ("node_groups", zone_of),
            ("disks", disk_place),
            ("sql_instances", lambda row: location(row["region"])),
            ("commitments", lambda row: location(row["region"])),
            ("buckets", lambda row: location(row["location"])),
            ("spanner_instances", self.spanner_config),
        ):
            give(name, self.rows(name), lambda row, of=place_of: (of(row), last_part(row["name"])))
        give("alloydb_clusters", self.rows("alloydb_clusters"), lambda row: alloydb_path(row)[:2])
        inside = {}  # an instance of AlloyDB has the ID of its cluster and its own name
        for row in self.rows("alloydb_instances"):
            with contextlib.suppress(AttributeError, KeyError, TypeError, ValueError):
                region, cluster, name = alloydb_path(row)
                start = self._ids.get("alloydb_clusters", self.key, region, cluster)
                inside.setdefault(start, []).append(("", required(name)))
        for start, instances in inside.items():
            self._ids.add("alloydb_instances", start, instances)
        # After those of the list, because these may not be in the file.
        attached = [url for row in self.rows("disks") for url in listed(row.get("users"))]
        give("servers", attached, lambda url: required(resource_path(url)))
        give("managed_groups", self.rows("managed_groups"), lambda row: (row[0], row[1]))

    def entries(self):
        """{list: entries}. An entry with a value that is not usable is left out and noted."""
        self._kubernetes = set(self.rows("kubernetes"))
        self._groups = {}
        for place, name, servers in self.rows("managed_groups"):
            group = self._ids.find("managed_groups", self.key, place, name)
            for url in servers:
                self._groups.setdefault(resource_path(url), group)
        self._templates = {}
        for row in self.rows("node_templates"):
            with contextlib.suppress(ValueError):
                path = location(row.get("region")), str(row.get("name"))
                self._templates[path] = code(row.get("nodeType"))
        self._tiers = {str(one.get("tier")): one.get("RAM") for one in self.rows("tiers")}
        self._regions = {
            str(one.get("name")): one.get("region") for one in self.rows("sql_instances")
        }
        self._stored = {}  # (list, name): bytes
        for labels, _, value in self.rows("sql_storage"):
            name = str(labels.get("database_id")).split(":")[-1]
            self._stored["sql_instances", name] = value
        for labels, _, value in self.rows("alloydb_storage"):
            name = labels.get("location"), labels.get("cluster_id")
            self._stored["alloydb_clusters", name] = value
        for labels, _, value in self.rows("spanner_storage"):
            self._stored["spanner_instances", labels.get("instance_id")] = value
        self._sizes = {}
        for labels, kind, value in self.rows("bucket_sizes"):
            self._sizes.setdefault(labels.get("bucket_name"), []).append((kind, value))

        found = {
            "servers": self._make("servers", self.server),
            "disks": self._make("disks", self.disk),
            "sql_instances": self._make("sql_instances", self.sql_instance),
            "alloydb_clusters": self._make("alloydb_clusters", self.alloydb_cluster),
            "alloydb_instances": self._make("alloydb_instances", self.alloydb_instance),
            "spanner_instances": self._make("spanner_instances", self.spanner_instance),
            "buckets": self._make("buckets", self.bucket),
            "commitments": self._make("commitments", self.commitment),
            "node_groups": self._make("node_groups", self.node_group),
        }
        clusters = {one["id"] for one in found["alloydb_clusters"]}
        found["alloydb_instances"] = [
            one for one in found["alloydb_instances"] if one["id"].rpartition("/")[0] in clusters
        ]
        self._note_sizes(found)
        return found

    def _make(self, name, make):
        found, odd = {}, 0
        for row in self.rows(name):
            try:
                one = make(row)
                found[one["id"]] = one
            except (AttributeError, KeyError, TypeError, ValueError):
                odd += 1
        if odd:
            what = "alloydb" if name.startswith("alloydb") else name
            self.reader.note(what, f"{odd} left out: a value is not usable")
        return [found[one] for one in sorted(found)]

    def _note_sizes(self, found):
        sizes = [one["vcpus"] for one in found["servers"]]
        sizes += [one["memory_gib"] for one in found["sql_instances"]]
        sizes += [one["memory_gib"] for one in found["alloydb_instances"] if one["machine_type"]]
        sizes += [one["node_type"] for one in found["node_groups"]]
        if None in sizes and "sizes" not in self.reader.unread:
            self.reader.note("sizes", f"{sizes.count(None)} without a figure")

    def named(self, name, place, original, start=None):
        """The fields that all lists have."""
        return {
            "id": self._ids.get(name, start or self.key, place, original),
            "name": required(self._names.text(original)),
        }

    def stored(self, name, key):
        value = self._stored.get((name, key))
        return None if value is None else whole(round(value), 0, MAX_STORED)

    def server(self, row):
        zone, kind = zone_of(row), code(row["machineType"])
        size = self._server_types.get((zone, kind)) or {}
        disks = listed(row.get("disks"))
        scheduling = about(row.get("scheduling"))
        gpus, gpu_type = gpus_of(row, size)
        licences = {
            matching(
                ".{1,256}", "/".join(required(self._names.part(one)) for one in licence_path(url))
            )
            for disk in disks
            for url in listed(disk.get("licenses"))
        }
        if len(licences) > MAX_LICENCES:
            raise ValueError("too many licences")
        local = [
            required(whole(one.get("diskSizeGb"), 0, MAX_GIB))
            for one in disks
            if one.get("type") == "SCRATCH"
        ]
        cpu, agent, e2 = (
            about(self.reader.found.get(step)).get(row.get("id"))
            for step in ("cpu", "agent_memory", "e2_memory")
        )
        shared = size.get("isSharedCpu") is True if size else re.fullmatch(SHARED_CORE, kind)
        return {
            **self.named("servers", zone, row["name"]),
            "region": region_of(zone),
            "zone": zone,
            "state": SERVER_STATES.get(row.get("status"), "other"),
            "machine_type": kind,
            "vcpus": whole(size.get("guestCpus"), 1, MAX_VCPUS),
            "memory_gib": gib(size.get("memoryMb")),
            "custom": "custom" in kind.split("-"),
            "shared_core": bool(shared),
            "architecture": {"X86_64": "x64", "ARM64": "arm64"}.get(size.get("architecture")),
            "gpus": gpus,
            "gpu_type": gpu_type,
            "local_ssd_gib": required(whole(sum(local), 0, MAX_GIB)),
            "os": system_of(disks),
            "licences": sorted(licences),
            "spot": scheduling.get("provisioningModel") == "SPOT"
            or scheduling.get("preemptible") is True,
            "sole_tenant": any(
                one.get("operator") == "IN" for one in listed(scheduling.get("nodeAffinities"))
            ),
            "managed_group": self._groups.get((zone, row["name"])),
            "kubernetes": row.get("id") in self._kubernetes,
            "created_at": created(row.get("creationTimestamp")),
            "cpu": cpu,
            "memory": agent or e2,
        }

    def disk(self, row):
        place = disk_place(row)
        zones, region = [place], place
        if row.get("zone"):
            region = region_of(place)
        else:
            zones = sorted({location(one) for one in listed(row.get("replicaZones"))})
            if len(zones) != 2:
                raise ValueError("a disk of a region must be in two zones")
        servers = {resource_path(url) for url in listed(row.get("users"))} - {None}
        attached = {self._ids.find("servers", self.key, *one) for one in servers} - {None}
        if len(attached) > MAX_ATTACHMENTS:
            raise ValueError("too many servers")
        return {
            **self.named("disks", place, row["name"]),
            "region": region,
            "zones": zones,
            "type": code(row["type"]),
            "size_gib": required(whole(row.get("sizeGb"), 1, MAX_GIB)),
            "iops": whole(row.get("provisionedIops"), 0, MAX_RATE),
            "throughput_mibps": whole(row.get("provisionedThroughput"), 0, MAX_RATE),
            "in_storage_pool": bool(row.get("storagePool")),
            "state": code(row["status"]),
            "attached_to": sorted(attached),
            "created_at": created(row.get("creationTimestamp")),
        }

    def commitment(self, row):
        region = location(row["region"])
        amounts = {"VCPU": 0, "MEMORY": 0, "ACCELERATOR": 0, "LOCAL_SSD": 0}
        for one in listed(row.get("resources")):
            if one.get("type") in amounts:
                amounts[one["type"]] += required(whole(one.get("amount", 0), 0, MAX_GIB * 1024))
        vcpus, memory, gpus, local = amounts.values()
        starts, ends = created(row.get("startTimestamp")), created(row.get("endTimestamp"))
        if starts and ends and starts > ends:
            raise ValueError("it ends before it starts")
        return {
            **self.named("commitments", region, row["name"]),
            "region": region,
            "state": COMMITMENT_STATES[row["status"]],
            "category": {"MACHINE": "machine", "LICENSE": "licence"}.get(
                row.get("category"), "unknown"
            ),
            "type": capital_code(row.get("type") or "TYPE_UNSPECIFIED"),
            "months": {"TWELVE_MONTH": 12, "THIRTY_SIX_MONTH": 36}.get(row.get("plan")),
            "vcpus": required(whole(vcpus, 0, MAX_GIB)),
            "memory_gib": round(required(whole(memory, 0, MAX_GIB * 1024)) / 1024, 4),
            "gpus": required(whole(gpus, 0, MAX_GIB)),
            "local_ssd_gib": required(whole(local, 0, MAX_GIB)),
            "licences": required(
                whole(about(row.get("licenseResource")).get("amount", 0), 0, MAX_GIB)
            ),
            "auto_renew": row.get("autoRenew") is True,
            "starts_at": starts,
            "ends_at": ends,
        }

    def node_group(self, row):
        zone = zone_of(row)
        return {
            **self.named("node_groups", zone, row["name"]),
            "region": region_of(zone),
            "zone": zone,
            "state": code(row["status"]),
            "node_type": self._templates.get(resource_path(row.get("nodeTemplate"))),
            "nodes": required(whole(row.get("size", 0), 0, 1_000)),
            "created_at": created(row.get("creationTimestamp")),
        }

    def sql_instance(self, row):
        region = location(row["region"])
        version = capital_code(row["databaseVersion"])
        settings = about(row.get("settings"))
        tier = matching("[A-Za-z0-9-]{1,64}", settings.get("tier"))
        role = SQL_ROLES.get(row.get("instanceType"), "primary")
        state = "running" if row.get("state") == "RUNNABLE" else "other"
        if state == "running" and settings.get("activationPolicy") == "NEVER":
            state = "stopped"
        vcpus, memory = self._tier(tier)
        kind = settings.get("dataDiskType")
        return {
            **self.named("sql_instances", region, row["name"]),
            "region": region,
            "engine": SQL_ENGINES[version.split("_")[0]],
            "version": version,
            "edition": edition_of(settings),
            "role": role,
            "primary_id": None if role == "primary" else self._primary(row),
            "state": state,
            "tier": tier,
            "vcpus": vcpus,
            "memory_gib": memory,
            "shared_core": tier in ("db-f1-micro", "db-g1-small"),
            "storage_type": code(kind) if kind else None,
            "storage_gib": whole(settings.get("dataDiskSizeGb"), 0, MAX_GIB),
            "storage_used_bytes": self.stored("sql_instances", row["name"]),
            "iops": whole(settings.get("dataDiskProvisionedIops"), 0, MAX_RATE),
            "throughput_mibps": whole(settings.get("dataDiskProvisionedThroughput"), 0, MAX_RATE),
            "standby": settings.get("availabilityType") == "REGIONAL",
            "nodes": required(whole(row.get("nodeCount"), 1, 1_000)) if role == "read_pool" else 1,
            "created_at": created(row.get("createTime")),
        }

    def _tier(self, tier):
        """(vCPU, memory in GiB) of one node, each None if it is not known."""
        custom = re.fullmatch("db-custom-(?:.+-)?([0-9]+)-([0-9]+)", tier)
        if custom:
            return whole(custom[1], 1, MAX_VCPUS), gib(custom[2])
        numbers = [one for one in tier.split("-") if re.fullmatch("[0-9]+", one)]
        memory = whole(self._tiers.get(tier), 1024**2, 100_000 * 1024**3)
        if tier.startswith("db-custom-"):  # in a form that is not known
            return None, None
        return (
            whole(numbers[-1], 1, MAX_VCPUS) if numbers else None,
            round(memory / 1024**3, 4) if memory else None,
        )

    def _primary(self, row):
        """The ID of the instance that it follows, or None if that is not in this project."""
        project, _, name = str(row.get("masterInstanceName") or "").rpartition(":")
        here = ("", self.reader.project.id, self.reader.project.number)
        if project not in here or name == row["name"] or not self._regions.get(name):
            return None
        return self._ids.find("sql_instances", self.key, location(self._regions[name]), name)

    def alloydb_cluster(self, row):
        region, name, _ = alloydb_path(row)
        version = row.get("databaseVersion")
        unknown = version in (None, "", "DATABASE_VERSION_UNSPECIFIED")
        return {
            **self.named("alloydb_clusters", region, name),
            "region": region,
            "version": None if unknown else capital_code(version),
            "role": "secondary" if row.get("clusterType") == "SECONDARY" else "primary",
            "state": ALLOYDB_STATES.get(row.get("state"), "other"),
            "trial": row.get("subscriptionType") == "TRIAL",
            "storage_used_bytes": self.stored("alloydb_clusters", (region, name)),
            "created_at": created(row.get("createTime")),
        }

    def alloydb_instance(self, row):
        region, cluster, name = alloydb_path(row)
        start = self._ids.get("alloydb_clusters", self.key, region, cluster)
        machine = about(row.get("machineConfig"))
        kind = code(machine["machineType"]) if machine.get("machineType") else None
        role = ALLOYDB_ROLES.get(row.get("instanceType"), "primary")
        pool = role == "read_pool"
        nodes = about(row.get("readPoolConfig")).get("nodeCount")
        return {
            **self.named("alloydb_instances", "", name, start),
            "region": region,
            "role": role,
            "state": ALLOYDB_STATES.get(row.get("state"), "other"),
            "machine_type": kind,
            "vcpus": whole(machine.get("cpuCount"), 1, MAX_VCPUS),
            "memory_gib": gib(about(self._alloydb_types.get(kind)).get(region)),
            "standby": not pool and row.get("availabilityType") != "ZONAL",
            "nodes": required(whole(nodes, 1, 1_000)) if pool else 1,
            "created_at": created(row.get("createTime")),
        }

    def spanner_config(self, row):
        """Those that a customer made begin with custom-, and can have a name to replace."""
        config = lower(visible(last_part(row["config"])))
        if config.startswith("custom-"):
            config = self._names.part(config)
        return matching(".{1,64}", config)

    def spanner_instance(self, row):
        config, name = self.spanner_config(row), last_part(row["name"])
        kind, _, region = config.partition("-")
        units = whole(row.get("processingUnits"), 0, 100_000_000)
        if units is None and row.get("nodeCount") is not None:
            units = whole(required(whole(row["nodeCount"], 0, 100_000)) * 1_000, 0, 100_000_000)
        return {
            **self.named("spanner_instances", config, name),
            "config": config,
            "region": location(region) if kind == "regional" else None,
            "edition": edition_of(row),
            "processing_units": units,
            "autoscaling": row.get("autoscalingConfig") is not None,
            "free": row.get("instanceType") == "FREE_INSTANCE",
            "state": code(row.get("state") or "STATE_UNSPECIFIED"),
            "storage_used_bytes": self.stored("spanner_instances", name),
            "created_at": created(row.get("createTime")),
        }

    def bucket(self, row):
        place = location(row["location"])
        return {
            **self.named("buckets", place, row["name"]),
            "location": place,
            "location_type": code(row["locationType"]),
            "default_class": capital_code(row["storageClass"]),
            "autoclass": about(row.get("autoclass")).get("enabled") is True,
            "sizes": self._bucket_sizes(row["name"]),
            "created_at": created(row.get("timeCreated")),
        }

    def _bucket_sizes(self, name):
        """None if they could not be read, and an empty list if Google has no figure."""
        if "bucket_sizes" in self.reader.failed and name not in self._sizes:
            return None
        added = {}
        for kind, value in self._sizes.get(name, []):
            key = (
                capital_code(kind.get("storage_class")),
                BUCKET_KINDS.get(kind.get("type"), "other"),
            )
            added[key] = added.get(key, 0) + value
        if len(added) > MAX_SIZES:
            raise ValueError("too many sizes")
        return [
            {
                "storage_class": storage_class,
                "kind": kind,
                "size_bytes": required(whole(round(size), 0, MAX_STORED)),
            }
            for (storage_class, kind), size in sorted(added.items())
        ]


def build(readers, names, ids, server_types, alloydb_types):
    """The lists of the file, in the order of the projects."""
    result = {name: [] for name in LIMITS}
    for reader in readers:
        builder = Builder(reader, names, ids, server_types, alloydb_types)
        builder.give_ids()
        for name, entries in builder.entries().items():
            result[name] += entries
    return result


# --- The bill ---------------------------------------------------------------------------------


BILL_HELP = """
For the cost of each server, MigrateIQ needs Google's detailed billing export:
1. Someone with the role Billing Account Costs Manager or Billing Account Administrator, and the
   role BigQuery User on the project for it, opens Billing > Billing export > BigQuery export
   and switches on the detailed usage cost.
2. Choose a dataset in the multi-region EU or US. Only then Google also fills in the month before,
   within up to five days. In a single region, the export starts on the day of switching it on.
3. Run the collector again when the last month is there.
If the export exists in a project that you cannot see, ask for the role BigQuery Data Viewer on
that one table, and add  --billing-table PROJECT.DATASET.TABLE"""
SIZE_HELP = """
A bill was not read, because its query is above the limit of 100 GiB, or because you did not agree
to read more than 1 TiB. So the file has no cost of today for it. For the total alone, name the
standard export of Google, which is much smaller:
  --billing-table PROJECT.DATASET.gcp_billing_export_v1_..."""
DENIED_HELP = """
Google did not let the collector read the billing export. You need two roles:
- BigQuery Data Viewer on the table of the export, or on its dataset,
- BigQuery Job User on the project of the table, or on one of the first projects of the list above.
Then run the same command again."""
# From harmless to serious. If no table gives the bill, the most serious status counts.
FAILED = ("no_export", "no_data", "not_asked", "denied", "error")


def export_table(text):
    """The Table of a name such as project.dataset.gcp_billing_export_resource_v1_… or None."""
    found = re.fullmatch(rf"({PROJECT_ID})[.:]([A-Za-z0-9_]+)\.({EXPORT_TABLE})", text)
    return Table(*found.group(1, 2, 3)) if found else None


def account_of(table):
    """The ID of the billing account, which the name of the table ends with."""
    return table.name.partition("_v1_")[2].replace("_", "-")


def find_exports(google, projects, wanted):
    """{ID of a billing account: tables with its export}, for the accounts in `wanted`."""
    found, unread, seen = {}, [], []

    def read(call, name, project, **where):
        try:
            rows, gap = read_list(google, call, name, {"project": project, **where})
        except Problem as error:
            rows, gap = [], None if error.off_in is not None else reason(error)
        if gap:
            unread.append(project)
        return rows

    def look(project):
        for row in read(LIST_DATASETS, "datasets", project):
            dataset = about(row.get("datasetReference")).get("datasetId")
            if len(seen) >= MAX_SEARCHED or not isinstance(dataset, str):
                unread.append(project)
                return
            seen.append(dataset)
            for one in read(LIST_TABLES, "tables", project, dataset=dataset):
                name = about(one.get("tableReference")).get("tableId")
                if isinstance(name, str) and re.fullmatch(EXPORT_TABLE, name):
                    table = Table(project, dataset, name)
                    found.setdefault(account_of(table), []).append(table)

    in_threads(google, projects[:MAX_SEARCHED], look, THREADS)
    left = len(set(unread)) + len(projects[MAX_SEARCHED:])
    if left and not wanted <= found.keys():
        say(f"  Could not look for the billing export in all of {left} projects")
    return {account: tables for account, tables in found.items() if account in wanted}


class BillReader:
    """Asks BigQuery for the bill of the last full month, one billing account after the other."""

    def __init__(self, google, projects, month, ask):
        """`projects` are the IDs of the chosen ones, `month` has the form YYYYMM."""
        self._google = google
        self._projects = projects
        self._month = month
        self._ask = ask  # whether the customer can be asked
        self._bytes = 0  # that this run reads in BigQuery
        self._runs_in = []  # the project that worked for the bill before

    def read(self, key, tables):
        """(status, rows, whether they are of RECENT_BILL) of one billing account."""
        usable, failed = [], "no_export"
        for table in tables:
            try:
                usable.append(self._look(table))
            except Problem as error:
                failed = self._failure(key, error, {404: "no_export"})
        # Google keeps the tables of an earlier setting. The one with the newest data is in use.
        usable.sort(key=lambda one: (-one[0], one[1]))
        for detailed in (True, False):
            for _, table, place in usable:
                if is_detailed(table) is not detailed:
                    continue
                try:
                    status, rows, recent = self._question(key, table, place)
                except Problem as error:
                    status, rows, recent = self._failure(key, error, {}), [], False
                if rows:
                    return status, rows, recent
                failed = max(failed, status, key=FAILED.index)
            # The standard export takes its place only if there is no detailed one for the month.
            if failed in ("not_asked", "denied", "error"):
                break
        return failed, [], False

    @staticmethod
    def _failure(key, error, more):
        say(f"  {key}: Could not read the bill ({reason(error)})")
        return {403: "denied", **more}.get(error.status, "error")

    def _look(self, table):
        """(time of the last change, table, location of its dataset)"""
        where = {"project": table.project, "dataset": table.dataset, "table": table.name}
        found = self._google.call(READ_TABLE, where)
        place = found.get("location")
        if found.get("type") != "TABLE" or not re.fullmatch("[A-Za-z0-9-]{1,40}", str(place or "")):
            raise Problem("this is not a table of the export")
        return whole(found.get("lastModifiedTime"), 0, 10**18) or 0, table, place

    def _question(self, key, table, place):
        """(status, rows, whether they are of RECENT_BILL) from one table."""
        try:
            question, size = self._check(table, place, False)
        except Problem as error:
            # The owner of a table can have set that no query may read all of it.
            if error.status != 400 or not is_detailed(table):
                raise
            say(f"  {key}: Google did not accept the query for the whole export. Trying only what")
            say("  Google loaded since the month before.")
            question, size = self._check(table, place, True)
        if size > MAX_BYTES_BILLED and is_detailed(table) and not question.recent:
            say(f"  {key}: the whole export has {size / GIB:,.0f} GiB to read, above the limit of")
            say("  100 GiB. Trying only what Google loaded since the month before.")
            with contextlib.suppress(Problem):
                question, size = self._check(table, place, True)
        say(f"  {key}: the question reads {max(size / GIB, 0.01):,.2f} GiB, in the project")
        say(f"  {question.runs_in}, which has it in its query history")
        if size > MAX_BYTES_BILLED:
            say(f"  {key}: the bill is not read, because the export is too large: a query may read")
            say("  at most 100 GiB")
            return "not_asked", [], False
        if self._bytes + size > FREE_BYTES and not self._agreed():
            say(f"  {key}: the bill is not read, because you did not agree to a query above 1 TiB")
            return "not_asked", [], False
        self._bytes += size
        rows = self._run(question._replace(job=f"migrateiq_{os.urandom(16).hex()}"))
        if all(one.is_total == "1" for one in rows):
            return "no_data", [], False
        return "available" if is_detailed(table) else "standard_only", rows, question.recent

    def _agreed(self):
        say("Together, that is more than the 1 TiB a month that Google does not charge for.")
        say("Above it, Google's price is 6.25 USD for 1 TiB (US, December 2026).")
        return self._ask and yes("Read this bill too? [y/N] ")

    def _check(self, table, place, recent):
        """(question, bytes that it reads), from a test run, which is free.

        It runs in the project of the table, or in the first other one in which this person may ask.
        """
        tried = list(dict.fromkeys([*self._runs_in, table.project, *self._projects]))
        refused = None
        for project in tried[:MAX_RUNS_IN]:
            question = Question(
                table, self._month, sorted(self._projects), project, place, None, recent
            )
            try:
                answer = self._google.call(CHECK_QUESTION, {"project": project}, question=question)
            except Problem as error:
                if error.status != 403:
                    raise
                refused = refused or error
                continue
            facts = about(answer.get("statistics"))
            query = about(facts.get("query"))
            only = [{"projectId": table.project, "datasetId": table.dataset, "tableId": table.name}]
            size = whole(facts.get("totalBytesProcessed"), 0, 10**18)
            if query.get("statementType") != "SELECT" or query.get("referencedTables") != only:
                raise Problem("the question would do something else than read this table")
            if size is None:
                raise Problem("Google does not say how much the question reads")
            self._runs_in = [project]
            return question, size
        raise refused

    def _run(self, question):
        job = {"project": question.runs_in, "job": question.job}
        where = {"location": question.location}
        try:
            try:
                self._google.call(START_QUESTION, {"project": question.runs_in}, question=question)
            except Problem as error:
                if error.status != 409:  # it is there: only the answer to the first try was lost
                    raise
            return self._rows(job, where)
        except BaseException:  # Ctrl+C too. Google would go on without us
            with contextlib.suppress(Exception):
                self._google.call(CANCEL_QUESTION, job, where, most=1)
            raise

    def _rows(self, job, where):
        until = time.monotonic() + MAX_QUESTION_SECONDS
        while True:
            rows, total, same = [], None, {}
            for page in self._google.pages(READ_ROWS, job, where):
                if page.get("jobComplete") is not True:
                    break
                total = whole(page.get("totalRows"), 0, 10**18)
                for row in listed(page.get("rows")):
                    # Each different text once, because most are in many rows.
                    values = [about(one).get("v") for one in listed(about(row).get("f"))]
                    if len(values) != len(Row._fields) or {type(one) for one in values} - {
                        str,
                        type(None),
                    }:
                        raise Problem("Google's answer has another form than expected")
                    rows.append(Row(*(same.setdefault(one, one) for one in values)))
                if len(rows) > MAX_BILL_ROWS:
                    raise Problem(f"the bill has more than {MAX_BILL_ROWS} rows")
            else:
                if len(rows) != total:
                    raise Problem("rows of the bill are missing")
                return rows
            if time.monotonic() > until:
                raise Problem("BigQuery took too long")
            self._google.wait(1)


def read_bills(google, cache, projects, others, accounts, tables, month, ask):
    """({key of a billing account: what `BillReader.read` gives}, {key: what is kept of it}).

    `accounts` is {ID: key}.

    `tables` are those that the customer named, {ID of the account: Table}, and `others` the IDs of
    the projects that this person can see, but that are not read.
    """
    chosen = [one.id for one in projects]
    bills, kept, waiting = {}, {}, []
    for account, key in accounts.items():
        named = tables.get(account)
        saved = cache.open(" ".join(["bill", account, month, *(named or ()), *chosen]))
        kept[key] = saved
        found = saved.take_bill()
        if found:
            say(f"{key}: the bill was read by an earlier run")
            bills[key] = found
        else:
            waiting.append((account, key, saved))
    exports = {account: [table] for account, table in tables.items()}
    for where in (chosen, others):
        detailed = {one for one, found in exports.items() if any(map(is_detailed, found))}
        wanted = {one for one, _, _ in waiting} - detailed - tables.keys()
        if wanted and where:
            say(f"Looking for the billing export in {len(where)} projects")
            for account, found in find_exports(google, where, wanted).items():
                exports[account] = exports.get(account, []) + found
    reader = BillReader(google, chosen, month, ask)
    for account, key, saved in waiting:
        users = [one.key for one in projects if one.account == account]
        more = " and more" if len(users) > 10 else ""
        say(f"{key}: reading the bill of {month[:4]}-{month[4:]} ({', '.join(users[:10])}{more})")
        bills[key] = reader.read(key, sorted(exports.get(account, [])))
        if bills[key][1]:
            saved.keep_bill(*bills[key])
    return bills, kept


# --- The bill in the file ---------------------------------------------------------------------

PRICE_ITEM = "[0-9A-Z]{4}-[0-9A-Z]{4}-[0-9A-Z]{4}"
WITH_RESOURCE = ("usage", "earlier_month", "adjustment")  # and fees, but only of commitments
KINDS = (*WITH_RESOURCE, "commitment_fee", "tax", "rounding", "other")
# The names of resources that Google documents for its APIs. That the bill has the same is not
# documented, so the customer sees how many of them were found.
GLOBAL_NAME = (
    r"//(compute|cloudsql|alloydb|spanner|storage)\.googleapis\.com/(?:projects/([^/]+)/)?(.+)"
)
COMPUTE_NAMES = {
    "servers": "instances",
    "disks": "disks",
    "node_groups": "nodeGroups",
    "commitments": "commitments",
}


class Resources:
    """Finds the resource in the file that a row of the bill is about."""

    def __init__(self, readers, names, ids, lists):
        self._projects = {}  # ID or number: key
        self._found = {}  # (key of the project, service and rest of the name): (list, ID)
        self._named = {}  # (key of the project, zone or region, name): {(list, ID)}
        in_file = {(name, one["id"]) for name, entries in lists.items() for one in entries}
        for reader in readers:
            key = reader.project.key
            self._projects.update({reader.project.id: key, reader.project.number: key})
            config_of = Builder(reader, names, ids, {}, {}).spanner_config
            for name in lists:
                for row in reader.found.get(name) or []:
                    with contextlib.suppress(AttributeError, KeyError, TypeError, ValueError):
                        start, place, title, paths = self._paths(name, key, row, ids, config_of)
                        one = name, ids.get(name, start, place, title)
                        if one in in_file:
                            self._found.update({(key, path): one for path in paths})
                            if paths[0].startswith("compute"):
                                self._named.setdefault((key, place, title), set()).add(one)

    @staticmethod
    def _paths(name, key, row, ids, config_of):
        """(start of the ID, place, name, names that the bill can have for it)"""
        title = last_part(row["name"])
        if name in COMPUTE_NAMES:
            place = location(row.get("zone") or row["region"])
            scope = "zones" if row.get("zone") else "regions"
            path = f"compute/{scope}/{place}/{COMPUTE_NAMES[name]}"
            return key, place, title, [f"{path}/{one}" for one in (title, row.get("id")) if one]
        if name.startswith("alloydb"):
            region, cluster, instance = alloydb_path(row)
            path = f"alloydb/locations/{region}/clusters/{cluster}"
            if name == "alloydb_clusters":
                return key, region, cluster, [path]
            start = ids.get("alloydb_clusters", key, region, cluster)
            return start, "", instance, [f"{path}/instances/{instance}"]
        if name == "sql_instances":
            return key, location(row["region"]), title, [f"cloudsql/instances/{title}"]
        if name == "spanner_instances":
            return key, config_of(row), title, [f"spanner/instances/{title}"]
        return key, location(row["location"]), title, [f"storage/{title}"]

    def find(self, project, row):
        """(list, ID) or (None, None). `project` is the key of the project that pays."""
        one = None
        full = re.fullmatch(GLOBAL_NAME, row.global_name)
        if full and (full[1] == "storage" or self._projects.get(full[2]) == project):
            one = self._found.get((project, f"{full[1]}/{full[3]}"))
        elif row.name and not row.global_name:
            # A disk often has the name of its server. Then nobody can tell which one it is.
            same = self._named.get((project, row.zone or row.region, row.name), ())
            one = next(iter(same)) if len(same) == 1 else None
        fits = one and (
            row.kind in WITH_RESOURCE or (row.kind == "commitment_fee" and one[0] == "commitments")
        )
        return one if fits else (None, None)


def first_of(*texts):
    return min((one for one in texts if one), default="")


def is_price_item(row):
    return all(re.fullmatch(PRICE_ITEM, one) for one in (row.sku_id, row.service_id))


def price_items(bills, names):
    """{ID of a service: its name} and {ID: price item}, for all rows.

    If one has several names, the first in the order of the alphabet counts.
    """
    services, items = {}, {}
    for row in (row for _, rows, _ in bills.values() for row in rows if row.is_total != "1"):
        services[row.service_id] = first_of(services.get(row.service_id), row.service)
        if is_price_item(row):
            service, name = items.get(row.sku_id, (None, None))
            items[row.sku_id] = first_of(service, row.service_id), first_of(name, row.sku)
    services = {one: names.text(text) or "unassigned" for one, text in services.items()}
    return services, {
        one: {
            "id": one,
            "service_id": service,
            "service": services[service],
            "name": names.text(name) or "unassigned",
        }
        for one, (service, name) in items.items()
    }


def exact(value):
    """Google's text for an exact decimal, as a Decimal."""
    return Decimal(matching(r"-?[0-9]{1,29}(\.[0-9]{1,9})?([eE][+-]?[0-9]{1,2})?", value))


def money(value):
    """As a plain text, without an exponent."""
    if abs(value) >= 10**12:
        raise ValueError("the amount is too large")
    text = f"{value:f}"
    text = text.rstrip("0").rstrip(".") if "." in text else text
    return "0" if text in ("", "-0") else text


LineKey = namedtuple("LineKey", "project list id price_item region kind")


class Sum:
    """A line of the file while it grows: cost and credits, in both currencies."""

    def __init__(self):
        self.parts = {}  # type of credit, or "" for the cost: [amount, usd]

    def add(self, credit, amount, usd):
        old = self.parts.get(credit, (Decimal(0), Decimal(0)))
        self.parts[credit] = old[0] + amount, old[1] + usd

    def entry(self, with_usd):
        def both(part):
            return {"amount": money(part[0]), "usd": money(part[1]) if with_usd else None}

        credits = [
            {"type": credit, **both(part)}
            for credit, part in sorted(self.parts.items())
            if credit and (part[0] or (with_usd and part[1]))
        ]
        if len(credits) > MAX_CREDITS:
            raise ValueError("too many types of credit")
        return {**both(self.parts.get("", (Decimal(0), Decimal(0)))), "credits": credits}


EMPTY_BILL = {
    "month": None,
    "currency": None,
    "first_usage": None,
    "last_usage": None,
    "other_projects": None,
    "total": None,
    "total_usd": None,
    "lines": [],
    "counted": [],
    "notes": [],
}


def add_up_small(lines, most):
    """Makes at most this many lines. Returns (how many costs lost their resource, their sum).

    The smallest costs of resources are added to the line of their price item without a resource.
    So no cost is lost, and each resource keeps its largest. A commitment keeps all. The size is
    that before credits, and lines without any cost come first.
    """

    def size(key):
        return lines[key].parts.get("", (Decimal(0),))[0]

    def order(key):
        return size(key), [part or "" for part in key]

    largest = {}
    for key in lines:
        if key.id:
            other = largest.setdefault((key.list, key.id), key)
            largest[key.list, key.id] = max(key, other, key=order)
    small = [
        key
        for key in lines
        if key.id
        and key.kind == "usage"
        and largest[key.list, key.id] != key
        and size(key) >= 0
        # A discount alone would count as one for the whole project.
        and sum(amount for amount, _ in lines[key].parts.values()) >= 0
    ]
    count, moved = 0, Decimal(0)
    for key in sorted(small, key=order):
        if len(lines) <= most:
            break
        if any(any(part) for part in lines[key].parts.values()):
            count, moved = count + 1, moved + size(key)
        rest = lines.setdefault(key._replace(list=None, id=None), Sum())
        for credit, (amount, usd) in lines.pop(key).parts.items():
            rest.add(credit, amount, usd)
    return count, moved


class NoRoomError(ValueError):
    """The file cannot hold the bill. To read it again would not help."""

    def __init__(self):
        super().__init__("the file has no room for it")


def bill_entry(rows, month, projects, resources, services, items, most):
    """The fields of a billing account in the file, and what the screen says about it.

    It has at most `most` lines. `projects` is {ID: key}.
    A value that is not usable ends in a ValueError.
    """
    (total,) = [one for one in rows if one.is_total == "1"]
    if total.first_currency != total.last_currency:
        raise ValueError("more than one currency")
    with_usd = total.unrated == "false"
    lines, counted, seen, found = {}, {}, set(), set()
    for row in rows:
        if row.is_total == "1":
            continue
        project = projects[row.project] if row.project else None
        name, one = resources.find(project, row)
        full_name = row.global_name or row.name
        if row.kind == "usage" and full_name:
            seen.add((project, full_name))
            if one:
                found.add((project, full_name))
            elif row.global_name:
                counted.setdefault((project, services[row.service_id]), set()).add(full_name)
        region = None
        with contextlib.suppress(ValueError):
            region = matching("[a-z0-9-]{1,32}", row.region.lower())
        item = row.sku_id if is_price_item(row) else None
        key = LineKey(project, name, one, item, region, matching("|".join(KINDS), row.kind))
        credit = row.credit
        if credit and not re.fullmatch("[A-Z][A-Z0-9_]{0,63}", credit):
            credit = "UNKNOWN"
        lines.setdefault(key, Sum()).add(credit, exact(row.amount), exact(row.usd))
    small = add_up_small(lines, most)

    entries = []
    for key in sorted(lines, key=lambda one: [part or "" for part in one]):
        entry = lines[key].entry(with_usd)
        if key.id or entry["credits"] or entry["amount"] != "0" or entry["usd"] not in (None, "0"):
            entries.append({**key._asdict(), **entry})
    if len(entries) > most:
        raise NoRoomError
    if len(counted) > MAX_COUNTED:
        raise NoRoomError
    for what, place, limit in (("", 0, "amount"), (" in USD", 1, "usd")):
        if place and not with_usd:
            continue
        added = sum(
            (Decimal(one[limit]) for line in entries for one in (line, *line["credits"])),
            Decimal(0),
        )
        if added != exact((total.amount, total.usd)[place]):
            raise ValueError(f"the lines do not add up to the total{what}")
    bill = {
        "month": f"{month[:4]}-{month[4:]}",
        "currency": matching("[A-Z]{3}", total.first_currency),
        "first_usage": created(total.first_usage),
        "last_usage": created(total.last_usage),
        "other_projects": total.other_projects == "true",
        "total": money(exact(total.amount)),
        "total_usd": money(exact(total.usd)) if with_usd else None,
        "lines": entries,
        "counted": [
            {"project": project, "service": service, "count": len(names)}
            for (project, service), names in sorted(
                counted.items(), key=lambda one: (one[0][0] or "", one[0][1])
            )
        ],
        "notes": ["small_costs_merged"] if small[0] else [],
    }
    return bill, (len(found), len(seen), small)


def show_bill(key, status, bill, about_it, say):
    found, seen, (count, moved) = about_it
    say(f"{key}: the bill of {bill['month']} is {bill['total']} {bill['currency']} for the chosen")
    say("  projects, after all credits and with tax. Compare it with your invoice.")
    if bill["other_projects"]:
        say("  The billing account also has costs of projects that are not in the file.")
    first, last = read_time(bill["first_usage"]), read_time(bill["last_usage"])
    start = datetime.strptime(bill["month"], "%Y-%m").replace(tzinfo=UTC)
    end = (start + timedelta(days=32)).replace(day=1)
    if not first or first >= start + timedelta(hours=32) or last < end - timedelta(hours=16):
        say("  Google has no data for the first or the last day of the month, so this is not all.")
        say("  After the export is switched on, it can take five days until the month is there.")
    if "late_costs_missing" in bill["notes"]:
        say("  Only what Google loaded since the month before was read. Google does not say where")
        say("  it puts late costs, so a few can be missing.")
    if status == "standard_only":
        say("  This is the standard export: the total is exact, but no server has its own cost.")
        return
    if count:
        say(f"  The file has no room for all lines. {count} small costs of resources, together")
        say(
            f"  {money(moved)} {bill['currency']} before credits, are in it without their resource."
        )
        say("  The total is exact.")
    use = [one for one in bill["lines"] if one["kind"] == "usage"]
    cost, matched = (
        sum(Decimal(one["amount"]) for one in use if one["id"] or not only) for only in (0, 1)
    )
    share = f", with {matched / cost:.0%} of the cost of use" if cost > 0 else ""
    say(f"  Resources that the bill names: {seen}. In the lists of the file: {found}{share}.")
    say("  The others are of services that are only counted, or were deleted.")
    if seen and not found:
        say("  Not one was found. Google does not document how it writes these names, so please")
        say("  tell MigrateIQ. The total is not affected.")


def build_bills(bills, month, projects, resources, names, most, say):
    """(billing_accounts, price_items, keys of odd bills), from what `read_bills` gave.

    A bill that does not fit, or has something odd, is left out. The others are not affected.
    """
    services, items = price_items(bills, names)
    keys = {one.id: one.key for one in projects}
    accounts, used, odd = [], set(), []
    for key, (status, rows, recent) in bills.items():
        bill = EMPTY_BILL
        if rows:
            try:
                bill, about_it = bill_entry(rows, month, keys, resources, services, items, most)
                more = used | {one["price_item"] for one in bill["lines"]} - {None}
                if len(more) > MAX_PRICE_ITEMS:
                    raise NoRoomError
            except (ArithmeticError, KeyError, TypeError, ValueError) as error:
                why = error if type(error) in (ValueError, NoRoomError) else type(error).__name__
                say(f"{key}: the bill is left out ({why})")
                if isinstance(error, NoRoomError):
                    say(f"  {FEWER}")
                else:
                    odd.append(key)
                status, bill = "error", EMPTY_BILL
            else:
                used = more
                if recent:
                    bill["notes"].insert(0, "late_costs_missing")
                if not bill["lines"]:
                    status, bill = "no_data", EMPTY_BILL
                else:
                    show_bill(key, status, bill, about_it, say)
        accounts.append({"key": key, "status": status, **bill})
    return accounts, [items[one] for one in sorted(items) if one in used], odd


# --- Files ------------------------------------------------------------------------------------

FEWER = "Choose fewer projects with --project or --folder, or contact MigrateIQ."


def too_many(what, limit):
    return Stop(
        f"There are more than {limit} {what.replace('_', ' ')}, which is all that the file can "
        f"hold. No file was written. {FEWER}"
    )


class Counter:
    """Ends the run as soon as the projects together have too much for one file."""

    def __init__(self):
        self._counts = dict.fromkeys(LIMITS, 0)
        self._lock = threading.Lock()

    def __call__(self, name, rows):
        with self._lock:
            if name in self._counts:
                self._counts[name] += len(rows)
                if self._counts[name] > LIMITS[name]:
                    raise too_many(name, LIMITS[name])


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
    return json.dumps(value, allow_nan=False, separators=(",", ":")).encode()


def content_of(inventory):
    """The file, or None if MigrateIQ would not accept it because of its size."""
    data = encoded(inventory)
    containers, commas = count_parts(inventory)
    fits = len(data) <= MAX_FILE_BYTES and containers <= MAX_CONTAINERS and commas <= MAX_COMMAS
    return data if fits else None


def write_private(path, parts):
    """Write a file in one step, readable only by this user. `parts` are the bytes in it."""
    handle, temporary = tempfile.mkstemp(dir=os.path.dirname(path))  # creates it with mode 0600
    try:
        with os.fdopen(handle, "wb") as file:
            file.writelines(parts)
        os.replace(temporary, path)
    except BaseException:
        os.unlink(temporary)
        raise


def fingerprint(*texts):
    return hashlib.sha256(":".join(["migrateiq", *texts]).lower().encode()).hexdigest()


class Cache:
    """The private folder for what was read, so that a run that was cut off can continue."""

    def __init__(self, folder, account, now):
        self._folder = folder
        self._account = account
        self.started = now  # the time of the first run that saved something here
        self._used = set()
        self.usable = False  # this folder, for this account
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
            self.usable = True
            started = self._read_start(now)
            if started:
                self.started = started
                return
            shutil.rmtree(folder)  # too old, or of another version
            self._make()
        except OSError:
            raise Stop(
                "The collector cannot write in this folder. Run it in your own folder: cd ~"
            ) from None
        start = {"version": VERSION, "started_at": time_text(now)}
        self._write("start.json", [encoded(start)])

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
        return about(found)

    def _read_start(self, now):
        found = self._read("start.json")
        started = read_time(found.get("started_at"))
        usable = started and found.get("version") == VERSION
        return started if usable and started <= now < self._expiry(started) else None

    def _expiry(self, started):
        """The bill in it is that of the last month, so it also ends with the month."""
        next_month = (started.replace(day=1) + timedelta(days=32)).replace(day=1)
        midnight = next_month.replace(hour=0, minute=0, second=0)
        return min(started + timedelta(hours=CACHE_HOURS), midnight)

    def _write(self, name, parts):
        try:
            write_private(os.path.join(self._folder, name), parts)
        except OSError:
            self._full = True
            say("  What was read cannot be kept for a later run. Is the disk full?")

    def open(self, what):
        """The steps that were saved for one project, by this account."""
        name = fingerprint(self._account, what)[:32] + ".json"
        self._used.add(name)
        return Saved(self, name, self._read(name) if self.usable else {})

    def save(self, name, parts):
        with self._lock:
            if self.usable and not self._full:
                self._write(name, parts)

    def forget(self, name):
        if self.usable:
            with contextlib.suppress(OSError):
                os.unlink(os.path.join(self._folder, name))

    def advice(self):
        if not self.usable:
            return "What was read is not kept. The same command starts from the beginning."
        if self._full:
            return "Not everything that was read is kept. The same command reads the rest again."
        until = self._expiry(self.started).strftime("%Y-%m-%d %H:%M UTC")
        return (
            f"What was read is kept until {until}. The same command does not read it again.\n"
            "If you get more rights to see resources, first delete the folder\n"
            f"{os.path.basename(self._folder)}, because the lists from before are kept in it."
        )

    def remove(self):
        """Deletes what this run used, and the folder if nothing of another run is left."""
        if not self.usable:
            return
        with contextlib.suppress(OSError):
            for name in self._used & set(os.listdir(self._folder)):
                os.unlink(os.path.join(self._folder, name))
            others = [name for name in os.listdir(self._folder) if name.endswith(".json")]
            if others in ([], ["start.json"]):
                shutil.rmtree(self._folder)


class Saved:
    """The finished steps of one project, as Google gave them, IDs included.

    They are in a file that only this user can open. A list with a gap is not kept, so that the next
    run reads it again.
    """

    def __init__(self, cache, name, found):
        self._cache = cache
        self._name = name
        self.steps = dict(about(found.get("steps")))

    def keep(self, step, rows):
        self.steps[step] = rows
        self.save()

    def save(self):
        self._cache.save(self._name, [encoded({"steps": self.steps})])

    def keep_bill(self, status, rows, recent):
        """Keeps a bill in parts, because all in one would need a lot of memory."""

        def parts():
            yield b'{"steps":{"bill":[' + encoded(status) + b"," + encoded(recent)
            for start in range(0, len(rows), ROWS_TOGETHER):
                yield b"," + encoded(encoded(rows[start : start + ROWS_TOGETHER]).decode())
            yield b"]}}"

        self._cache.save(self._name, parts())

    def take_bill(self):
        """(status, rows, whether they are of RECENT_BILL), or None."""
        found = self.steps.pop("bill", None)
        if not found:
            return None
        rows, same = [], {}  # each different text once
        for place, text in enumerate(found[2:], 2):
            found[place] = None
            for one in json.loads(text):
                rows.append(Row(*(same.setdefault(value, value) for value in one)))
        return found[0], rows, found[1]

    def forget(self):
        self._cache.forget(self._name)


# --- Main -------------------------------------------------------------------------------------


def label_text(text):
    text = text.strip()
    if not 1 <= len(text) <= SHORT_TEXT or Names(()).text(text) != text:
        raise argparse.ArgumentTypeError(
            "use 1 to 64 ordinary characters, and no e-mail address or ID"
        )
    return text


def folder_number(text):
    if not re.fullmatch("[0-9]{1,20}", text):
        raise argparse.ArgumentTypeError("give only the number")
    return text


def billing_table(text):
    found = export_table(text.strip().strip("`"))
    if not found:
        raise argparse.ArgumentTypeError(
            "give the name as PROJECT.DATASET.TABLE, with a table of Google's export, such as "
            "gcp_billing_export_resource_v1_ and the ID of the billing account"
        )
    return found


def list_projects(google, folders, organizations):
    """(all projects that this person can see, those in the folders and organisations, and the
    numbers of these folders and organisations).

    The first two are {ID: row}. The first is also needed with a folder: a name can hold the ID of
    any project.
    """

    def projects_of(call, query=None):
        rows, _ = read_list(google, call, "projects", None, query)
        found = {one["projectId"]: one for one in rows if one["name"]}
        usable = {one: row for one, row in found.items() if re.fullmatch(PROJECT_ID, one)}
        if len(usable) < len(found):
            say(f"Left out {len(found) - len(usable)} projects: the form of the ID is not known")
        return usable

    try:
        seen, inside, done = projects_of(SEARCH_PROJECTS), {}, set()
        waiting = [f"organizations/{one}" for one in organizations]
        waiting += [f"folders/{one}" for one in folders]
        while waiting:
            query = {"parent": waiting.pop()}
            if query["parent"] in done:
                continue
            done.add(query["parent"])
            if len(done) > MAX_FOLDERS:
                raise Stop(f"There are more than {MAX_FOLDERS} folders. Nothing was read. {FEWER}")
            inside.update(projects_of(LIST_PROJECTS, query))
            rows, _ = read_list(google, LIST_FOLDERS, "folders", None, query)
            waiting += [one["name"] for one in rows if one.get("state") == "ACTIVE"]
    except (Problem, AttributeError, KeyError, TypeError, ValueError) as error:
        raise Stop(
            f"Google did not give the list of projects ({reason(error)}). Nothing was written.\n"
            "For --folder and --organization you need the role Browser there.\n"
            "Check your sign-in and your roles, then run the collector again."
        ) from None
    return {**inside, **seen}, inside, [last_part(one) for one in done]


def choose(seen, chosen, wanted):
    """The rows of the projects to read: `chosen` and those named, in the order of their names."""
    for text in wanted:
        small = text.strip().lower()
        same = [one for one in seen if small in (one, last_part(seen[one]["name"]))]
        same = same or [
            one for one, row in seen.items() if small == str(row.get("displayName")).lower()
        ]
        if not same:
            raise Stop(f'You cannot see a project "{visible(text)}". Nothing was read.')
        if len(same) > 1:
            raise Stop(
                f'More than one project is called "{visible(text)}". '
                "Give its ID instead. Nothing was read."
            )
        chosen = {**chosen, same[0]: seen[same[0]]}
    active = [row for row in chosen.values() if row.get("state") == "ACTIVE"]
    return sorted(active, key=lambda row: (str(row.get("displayName")).lower(), row["projectId"]))


def read_billing_accounts(google, rows):
    """{project ID: ID of its billing account, "" without billing, None if it is not known}"""
    found = {}

    def read(row):
        project = row["projectId"]
        found[project] = None
        with contextlib.suppress(Problem):
            info = google.call(READ_BILLING_INFO, {"project": project})
            if info.get("billingEnabled") is True:
                found[project] = last_part(info.get("billingAccountName")) or None
            elif info.get("projectId"):  # Google can leave out what is false
                found[project] = ""

    in_threads(google, rows, read, THREADS)
    return found


def shown_name(row):
    return visible(row.get("displayName")).strip()[:SHORT_TEXT] or "no name"


def yes(question):
    try:
        return input(question).strip().lower() in ("y", "yes")
    except EOFError:
        return False


def confirm(ask):
    say("This only reads. Nothing in your projects is changed.")
    say("It reads the costs of last month in BigQuery, if Google exports your bill there. That is")
    say("one query for each billing account. It appears in the query history. Google's price: the")
    say("first 1 TiB of a month free, then 6.25 USD for 1 TiB (US, December 2026). The size is")
    say("shown first, and a query of more than 100 GiB (0.61 USD) is not run.")
    say("It reads up to about seven series of figures for each server, and a few for each bucket.")
    say("Google's price in December 2026: 1,000,000 series a month free for each billing account,")
    say("then 0.50 USD for 1,000,000.")
    if ask and not yes("Continue? [y/N] "):
        raise Stop("Stopped. Nothing was read.")


def prepare(google, arguments):
    """([Project] to read, IDs of the other active ones, Names), after the customer agreed."""
    say("Looking for your projects")
    seen, inside, folders = list_projects(google, arguments.folder, arguments.organization)
    named = arguments.project or arguments.folder or arguments.organization
    rows = choose(seen, inside if named else seen, arguments.project)
    if len(rows) > MAX_LOOKED_AT:
        raise Stop(f"There are more than {MAX_LOOKED_AT} projects. Nothing was read. {FEWER}")
    if rows:
        say(f"Looking up which of {len(rows)} projects have billing")
    accounts = read_billing_accounts(google, rows)
    without = [shown_name(one) for one in rows if accounts[one["projectId"]] == ""]
    rows = [one for one in rows if accounts[one["projectId"]] != ""]
    if without:
        more = f" and {len(without) - 20} more" if len(without) > 20 else ""
        say(f"Not read, because they have no billing: {', '.join(without[:20])}{more}")
    if not rows:
        raise Stop("There is no active project with billing that you can see. Nothing was read.")
    if len(rows) > MAX_PROJECTS:
        raise too_many("projects", MAX_PROJECTS)

    numbers = {one: last_part(row["name"]) for one, row in seen.items()}
    # Google's numbers of folders are long. A short one is a mistake, and would change other names.
    folders = [one for one in folders if len(one) >= 8]
    names = Names([*seen, *numbers.values(), *(one.split(":")[-1] for one in seen), *folders])
    if names.text(arguments.label) != arguments.label:
        raise Stop("The label has the ID of a project in it. Choose another. Nothing was read.")
    projects = []
    say("Projects to read:")
    for place, row in enumerate(rows, 1):
        key, project = f"p{place}", row["projectId"]
        name = names.text(row.get("displayName"), SHORT_TEXT) or key
        projects.append(Project(key, project, numbers[project], name, accounts[project]))
        say(f"  {key}  {shown_name(row)} ({project})")
    say("The file has p1, p2 and so on in place of the IDs. Only this list shows which is which.")
    confirm(not arguments.yes)
    chosen = {one.id for one in projects}
    others = [one for one in seen if one not in chosen and seen[one].get("state") == "ACTIVE"]
    return projects, others, names


def read_all(google, cache, projects, now):
    """A Reader for each project, a few at a time, and the sizes of machines."""
    count = Counter()
    readers = {}

    def read(project):
        saved = cache.open(project.id)
        more = " what an earlier run did not" if saved.steps else ""
        say(f"{project.key} {project.name}: reading{more}")
        readers[project.key] = Reader(google, saved, project, count)
        readers[project.key].read(now)

    in_threads(google, projects, read, PROJECTS_AT_ONCE)
    readers = [readers[one.key] for one in projects]
    return readers, read_sizes(google, cache.open("sizes"), readers)


def missing(what, items, total):
    if items:
        say(f"{what}: {len(items)} of {total}")


def summary(inventory):
    projects, servers = inventory["projects"], inventory["servers"]
    unread = [one for one in projects if one["unread"]]
    used = [one for one in servers if one["state"] == "running"]
    say()
    say(f"Projects:           {len(projects)}, {len(unread)} not fully read")
    say(f"Servers:            {len(servers)}, {len(used)} running")
    for name in LIMITS:
        if name != "servers":
            title = name.replace("_", " ").replace("sql", "SQL").replace("alloydb", "AlloyDB")
            say(f"{title[0].upper() + title[1:] + ':':<20}{len(inventory[name])}")
    bills = {one["key"]: one["status"] for one in inventory["billing_accounts"]}
    shown = ", ".join(f"{key} {status.replace('_', ' ')}" for key, status in bills.items())
    say(f"Costs:              {shown or 'no billing account is known'}")
    total = f"{len(used)} running servers"
    missing("Without CPU figures", [one for one in used if not one["cpu"]], total)
    missing("Without memory figures", [one for one in used if not one["memory"]], total)
    missing(
        "Without vCPU and memory of their size",
        [one for one in servers if one["vcpus"] is None],
        f"{len(servers)} servers",
    )
    missing(
        "Without a size",
        [one for one in inventory["buckets"] if not one["sizes"]],
        f"{len(inventory['buckets'])} buckets",
    )
    for one in unread:
        say(f"Not fully read in {one['key']}: {', '.join(one['unread']).replace('_', ' ')}")
    if all("servers" in one["unread"] for one in projects):
        say("The servers could not be read in any project.")
        say("Check that you have the role Viewer, then run the collector again.")
    if "denied" in bills.values():
        say(DENIED_HELP)
    if "not_asked" in bills.values():
        say(SIZE_HELP)
    if {"no_export", "no_data", "standard_only"} & set(bills.values()):
        say(BILL_HELP)
    say()
    say("Google does not name projects that you may not see. Check that these numbers look right.")


def collect(google, cache, projects, others, names, arguments, path, now):
    say("Cloud Shell closes after 40 minutes without a key press. Press Enter now and then.")
    if cache.usable:
        say("If the run is cut off, the same command goes on where it stopped.")
    accounts = {}
    for one in projects:
        if one.account:
            accounts.setdefault(one.account, f"b{len(accounts) + 1}")
    tables = {account_of(one): one for one in arguments.billing_table}
    for one in tables:
        accounts.setdefault(one, f"b{len(accounts) + 1}")
    if len(accounts) > MAX_BILLING_ACCOUNTS:
        raise too_many("billing accounts", MAX_BILLING_ACCOUNTS)
    month = (now.replace(day=1) - timedelta(days=1)).strftime("%Y%m")
    ask = not arguments.yes
    # First, because a question about the price may come, and most of the time follows after it.
    bills, kept = read_bills(google, cache, projects, others, accounts, tables, month, ask)
    readers, sizes = read_all(google, cache, projects, now)
    ids = Ids(names)
    lists = build(readers, names, ids, *sizes)
    resources = Resources(readers, names, ids, lists)
    inventory = {
        "format": "migrateiq-gcp-inventory",
        "version": 1,
        "collector_version": VERSION,
        "label": arguments.label,
        "collected_at": time_text(now),
        "projects": [
            {
                "key": one.project.key,
                "name": one.project.name,
                "billing_account": accounts.get(one.project.account),
                "unread": sorted(
                    one.unread if one.project.account else {*one.unread, "billing_account"}
                ),
            }
            for one in readers
        ],
        "billing_accounts": [],
        "price_items": [],
        **lists,
    }
    # The lists come first. The bills get the room that is left, and in the end none.
    for most in (MAX_LINES, MAX_LINES // 2, MAX_LINES // 4, 0):
        texts = []
        billing_accounts, inventory["price_items"], odd = build_bills(
            bills, month, projects, resources, names, most, texts.append
        )
        inventory["billing_accounts"] = billing_accounts
        content = content_of(inventory)
        if content:
            break
    else:
        raise Stop(f"The result is larger than MigrateIQ accepts. No file was written. {FEWER}")
    for text in texts:
        say(text)
    if now.day <= LAST_DAY_OF_CHANGES and any(one["lines"] for one in billing_accounts):
        say("Google can still change the costs of last month in the first days of this one, so")
        say("they may differ from the invoice. Run the collector again later to be sure.")
    for key in odd:  # so that the next run asks for it again
        kept[key].forget()
    write_private(path, [content])
    summary(inventory)
    unread = any(one["unread"] for one in inventory["projects"])
    if unread or {"denied", "error"} & {one["status"] for one in billing_accounts}:
        say("Something could not be read. To try again, run the same command.")
        say(cache.advice())
    else:
        cache.remove()
    say()
    say(f"Written: {path}")
    say(f"Next: run  cloudshell download {OUTPUT}  and upload the file to MigrateIQ.")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Write an inventory of Google Cloud projects.")
    parser.add_argument("--label", required=True, type=label_text, help="a name for this estate")
    parser.add_argument(
        "--project",
        action="append",
        default=[],
        help="ID or name of a project to read; repeat it for more (default: all with billing)",
    )
    parser.add_argument(
        "--folder",
        action="append",
        default=[],
        type=folder_number,
        help="number of a folder; reads all projects in it and in the folders below",
    )
    parser.add_argument(
        "--organization",
        action="append",
        default=[],
        type=folder_number,
        help="number of an organization; reads all its projects",
    )
    parser.add_argument(
        "--billing-table",
        action="append",
        default=[],
        type=billing_table,
        help="PROJECT.DATASET.TABLE with Google's export of the bill, if the collector does not "
        "find it; repeat it for other billing accounts",
    )
    parser.add_argument("--yes", action="store_true", help="do not ask before starting")
    arguments = parser.parse_args(argv)
    accounts = [account_of(one) for one in arguments.billing_table]
    if len(accounts) > len(set(accounts)):
        parser.error("give only one --billing-table for each billing account")
    now = datetime.now(UTC).replace(microsecond=0)  # the only clock reading for the file
    folder = os.getcwd()
    cache = None
    try:
        google = Google()
        projects, others, names = prepare(google, arguments)
        cache = Cache(os.path.join(folder, CACHE_FOLDER), google.account(), now)
        path = os.path.join(folder, OUTPUT)
        # A run that goes on has lists of the first one, so the file has its time. The cache ends
        # with the month, so the bill is always that of the month before.
        now = cache.started
        collect(google, cache, projects, others, names, arguments, path, now)
        return 0
    except Stop as stop:
        status, text = 1, str(stop)
    except KeyboardInterrupt:
        status, text = 130, "\nStopped."
    except Exception as error:  # never a traceback: it could show Google's messages
        status = 1
        text = f"The collector stopped because of an unexpected problem ({reason(error)})."
    say(text)
    if cache:
        say(cache.advice())
    return status


if __name__ == "__main__":
    sys.exit(main())
