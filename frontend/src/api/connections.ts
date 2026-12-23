/**
 * The connected AWS accounts (docs/aws-connect-design.md):
 *
 *   POST /connections {account_id, label}   -> 201 one connection; 409 the account is already in the
 *                                              list, or the list is full
 *   GET  /connections                       -> 200 {connections: [...]}   newest first
 *   DELETE /connections/{id}                -> 200 {connection_id, deleted: true}
 */

import type { AppConfig } from "../config";
import { EXTERNAL_ID } from "../connect/role";
import { UnexpectedResponseError, UUID } from "./assessments";
import { BadValue, check, isUtcTimestamp, list, oneOf, record, SHORT_TEXT, text } from "./check";
import { apiRequest } from "./client";

export const MAX_CONNECTIONS = 10;
/** Two requests at the same moment can go over the limit. The list must still load, so that one can be disconnected. */
const MAX_LISTED = 100;
const STATUSES = ["UNTESTED", "CONNECTED", "REFUSED"] as const;

export interface Connection {
  readonly connectionId: string;
  readonly externalId: string;
  /** Chosen by the customer: render as text only. */
  readonly label: string;
  readonly accountLast4: string;
  readonly status: (typeof STATUSES)[number];
  /** UTC, exactly YYYY-MM-DDTHH:MM:SSZ. */
  readonly createdAt: string;
}

function parseConnection(value: Record<string, unknown>): Connection {
  const { connection_id: id, external_id: externalId, account_last4: last4, created_at: createdAt, tested_at: testedAt } = value;
  check(typeof id === "string" && UUID.test(id));
  check(typeof externalId === "string" && EXTERNAL_ID.test(externalId));
  check(typeof last4 === "string" && /^[0-9]{4}$/.test(last4));
  check(isUtcTimestamp(createdAt));
  check(testedAt === null || isUtcTimestamp(testedAt));
  return {
    connectionId: id,
    externalId,
    label: text(value.label, SHORT_TEXT),
    accountLast4: last4,
    status: oneOf(value.status, STATUSES),
    createdAt,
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

export async function listConnections(config: AppConfig, signal: AbortSignal): Promise<readonly Connection[]> {
  const { body } = await apiRequest(config, { method: "GET", path: "/connections", signal });
  return parsed(() => list(record(body).connections, MAX_LISTED, parseConnection));
}

export async function addConnection(config: AppConfig, accountId: string, label: string): Promise<Connection> {
  const { body } = await apiRequest(config, {
    method: "POST",
    path: "/connections",
    body: { account_id: accountId, label },
  });
  return parsed(() => {
    const added = parseConnection(record(body));
    check(accountId.endsWith(added.accountLast4));
    return added;
  });
}

/** Resolves only on the exact success answer. */
export async function deleteConnection(config: AppConfig, connectionId: string): Promise<void> {
  if (!UUID.test(connectionId)) throw new Error("invalid connection id");
  const { body } = await apiRequest(config, { method: "DELETE", path: `/connections/${connectionId}` });
  parsed(() => {
    const answer = record(body);
    check(answer.connection_id === connectionId && answer.deleted === true);
  });
}
