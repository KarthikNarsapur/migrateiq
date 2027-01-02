/**
 * The connected AWS accounts (docs/aws-connect-design.md) and Azure subscriptions (docs/azure-connect-design.md), in one list:
 *
 *   POST /connections {account_id, label}   -> 201 one connection; 409 the account is already in the
 *                                              list, or the list is full
 *   GET  /connections                       -> 200 {connections: [...]}   newest first
 *   DELETE /connections/{id}                -> 200 {connection_id, deleted: true}
 *   POST /connections/{id}/test {}          -> 202 the connection, TESTING; 429 limit_reached (10 an hour)
 *   POST /connections/{id}/assessments {}   -> 202 {assessment_id, status: "READING"}; 409 not CONNECTED;
 *                                              429 limit_reached (5 a day)
 *
 * For Azure, `kind` is "azure" in what is sent and answered. An AWS connection has no `kind`.
 *   POST /connections {kind, label}         -> 201; 400 azure_not_available; 409 too_many_connections
 *   POST /connections/{id}/test {directory_id, application_id}, or {} for the stored ones
 *                                           -> 202; 400 ids_missing, invalid_ids; 409 ids_fixed
 */

import type { AppConfig } from "../config";
import { EXTERNAL_ID } from "../connect/role";
import { UnexpectedResponseError, UUID } from "./assessments";
import { BadValue, check, isRecord, isUtcTimestamp, oneOf, orNull, count, record, SHORT_TEXT, text } from "./check";
import { apiRequest } from "./client";

export const MAX_CONNECTIONS = 10;
/** Two requests at the same moment can go over the limit. The list must still load, so that one can be disconnected. */
const MAX_LISTED = 100;
const STATUSES = ["UNTESTED", "TESTING", "CONNECTED", "REFUSED"] as const;
/** Why the last test did not end in CONNECTED. */
const PROBLEMS = ["role_refused", "external_id_not_required", "try_again"] as const;
export type ConnectionProblem = (typeof PROBLEMS)[number];
const AZURE_PROBLEMS = ["azure_refused", "no_subscriptions", "account_too_large", "try_again"] as const;
export type AzureProblem = (typeof AZURE_PROBLEMS)[number];

interface AnyConnection {
  readonly connectionId: string;
  readonly externalId: string;
  /** Chosen by the customer: render as text only. */
  readonly label: string;
  readonly status: (typeof STATUSES)[number];
  /** UTC, exactly YYYY-MM-DDTHH:MM:SSZ. */
  readonly createdAt: string;
  /** The last finished test, in the same form. */
  readonly testedAt: string | null;
}

export interface AwsConnection extends AnyConnection {
  readonly kind?: undefined;
  readonly accountLast4: string;
  readonly problem: ConnectionProblem | null;
}

export interface AzureConnection extends AnyConnection {
  readonly kind: "azure";
  /** The ends of the two IDs. Null until the first test. */
  readonly ids: { readonly directoryLast4: string; readonly applicationLast4: string } | null;
  /** How many the last good test found. */
  readonly subscriptions: number | null;
  readonly problem: AzureProblem | null;
}

export type Connection = AwsConnection | AzureConnection;

/** Of the customer's directory and of the application in it. Both are UUIDs in small letters. */
export interface AzureIds {
  readonly directoryId: string;
  readonly applicationId: string;
}

function parseAzure(value: Record<string, unknown>, common: AnyConnection): AzureConnection {
  const { directory_last4: directory, application_last4: application } = value;
  const last4 = (one: unknown): string => {
    check(typeof one === "string" && /^[0-9a-f]{4}$/.test(one));
    return one;
  };
  check((directory === null) === (application === null));
  return {
    ...common,
    kind: "azure",
    ids: directory === null ? null : { directoryLast4: last4(directory), applicationLast4: last4(application) },
    subscriptions: orNull(value.subscriptions, count),
    problem: orNull(value.problem, (one) => oneOf(one, AZURE_PROBLEMS)),
  };
}

function parseConnection(value: Record<string, unknown>): Connection {
  const { connection_id: id, external_id: externalId, account_last4: last4, created_at: createdAt, tested_at: testedAt } = value;
  check(typeof id === "string" && UUID.test(id));
  check(typeof externalId === "string" && EXTERNAL_ID.test(externalId));
  check(value.kind === undefined || value.kind === "azure");
  check(isUtcTimestamp(createdAt));
  check(testedAt === null || isUtcTimestamp(testedAt));
  const common = {
    connectionId: id,
    externalId,
    label: text(value.label, SHORT_TEXT),
    status: oneOf(value.status, STATUSES),
    createdAt,
    testedAt,
  };
  if (value.kind === "azure") return parseAzure(value, common);
  check(typeof last4 === "string" && /^[0-9]{4}$/.test(last4));
  return {
    ...common,
    accountLast4: last4,
    problem: orNull(value.problem, (one) => oneOf(one, PROBLEMS)),
  };
}

/** Whatever breaks the contract makes the whole answer unexpected. */
function parsed<T>(parse: () => T): T {
  try {
    return parse();
  } catch (error) {
    if (error instanceof BadValue) throw new UnexpectedResponseError("connections");
    throw error;
  }
}

export interface Listed<C extends Connection> {
  /** Of the kind that was asked for. */
  readonly connections: readonly C[];
  /** How many there are of other kinds. They count for the same limit. */
  readonly others: number;
}

/** Those of one kind. A row of another kind is only counted: whatever is in it must not break this page. */
export async function listConnections<C extends Connection>(
  config: AppConfig,
  kind: C["kind"],
  signal: AbortSignal,
): Promise<Listed<C>> {
  const { body } = await apiRequest(config, { method: "GET", path: "/connections", signal });
  return parsed(() => {
    const { connections: rows } = record(body);
    check(Array.isArray(rows) && rows.length <= MAX_LISTED);
    const own = rows.filter((row: unknown) => (isRecord(row) ? row.kind : undefined) === kind);
    const connections = own.map((row: unknown) => parseConnection(record(row))).filter((one): one is C => one.kind === kind);
    return { connections, others: rows.length - own.length };
  });
}

export async function addConnection(config: AppConfig, accountId: string, label: string): Promise<AwsConnection> {
  const { body } = await apiRequest(config, {
    method: "POST",
    path: "/connections",
    body: { account_id: accountId, label },
  });
  return parsed(() => {
    const added = parseConnection(record(body));
    check(added.kind === undefined && accountId.endsWith(added.accountLast4));
    return added;
  });
}

export async function addAzureConnection(config: AppConfig, label: string): Promise<AzureConnection> {
  const { body } = await apiRequest(config, { method: "POST", path: "/connections", body: { kind: "azure", label } });
  return parsed(() => {
    const added = parseConnection(record(body));
    check(added.kind === "azure");
    return added;
  });
}

function connectionPath(connectionId: string, suffix = ""): string {
  if (!UUID.test(connectionId)) throw new Error("invalid connection id");
  return `/connections/${connectionId}${suffix}`;
}

/** Starts a test, for Azure with new IDs or with the stored ones. Its result comes with the list, a few seconds later. */
export async function testConnection(config: AppConfig, connectionId: string, ids?: AzureIds): Promise<Connection> {
  if (ids !== undefined && !(UUID.test(ids.directoryId) && UUID.test(ids.applicationId))) throw new Error("invalid ids");
  const { body } = await apiRequest(config, {
    method: "POST",
    path: connectionPath(connectionId, "/test"),
    body: ids === undefined ? {} : { directory_id: ids.directoryId, application_id: ids.applicationId },
  });
  return parsed(() => {
    const tested = parseConnection(record(body));
    check(tested.connectionId === connectionId);
    return tested;
  });
}

/** Starts a reading of the account, for which AWS charges the customer, or of the subscriptions. Resolves with the ID of its assessment. */
export async function readAccount(config: AppConfig, connectionId: string): Promise<string> {
  const { body } = await apiRequest(config, {
    method: "POST",
    path: connectionPath(connectionId, "/assessments"),
    body: {},
  });
  return parsed(() => {
    const { assessment_id: id, status } = record(body);
    check(typeof id === "string" && UUID.test(id) && status === "READING");
    return id;
  });
}

/** Resolves only on the exact success answer. */
export async function deleteConnection(config: AppConfig, connectionId: string): Promise<void> {
  const { body } = await apiRequest(config, { method: "DELETE", path: connectionPath(connectionId) });
  parsed(() => {
    const answer = record(body);
    check(answer.connection_id === connectionId && answer.deleted === true);
  });
}
