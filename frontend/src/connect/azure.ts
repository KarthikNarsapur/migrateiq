/**
 * The commands that let MigrateIQ read a customer's Azure subscriptions, and those that end it (docs/azure-connect-design.md,
 * section 2), for Azure Cloud Shell. They run with the customer's own rights, as Owner. So they are fixed text, in the .sh
 * files here, below a few settings, and only values with a strict pattern get into those, each checked here again right
 * before use. Never put a name that somebody typed into them.
 */

import { AZURE_ISSUER, AZURE_READER_ROLE_ARN, type AzureReader } from "../config";
import ACTIONS from "./azureActions.json";
import COMMON from "./azureCommon.sh?raw";
import CONNECT from "./azureConnect.sh?raw";
import REMOVE from "./azureRemove.sh?raw";
import { EXTERNAL_ID } from "./role";

export const AZURE_ROLE_NAME = "MigrateIQ Inventory Reader";

const WARNING = "# Only run this if you copied it yourself from your own MigrateIQ account.";

/** In single quotes nothing has a meaning for the shell. The text must have none itself. */
function quoted(text: string): string {
  if (!/^[\x20-\x7e]*$/.test(text) || text.includes("'")) throw new Error("not safe in a command");
  return `'${text}'`;
}

/** The part of a role definition that never changes. The .sh file adds the subscriptions. */
const ROLE = JSON.stringify({
  Description: "Lets MigrateIQ read what is in these subscriptions, its use and its cost. No files, no data, no keys.",
  Actions: ACTIONS,
  NotActions: [],
  DataActions: [],
  NotDataActions: [],
}).slice(1, -1);

function commands({ issuer, roleArn }: AzureReader, externalId: string, remove: boolean): string {
  const environment = AZURE_READER_ROLE_ARN.exec(roleArn)?.[1];
  if (environment === undefined) throw new Error("invalid reader role");
  if (!AZURE_ISSUER.test(issuer)) throw new Error("invalid issuer");
  if (!EXTERNAL_ID.test(externalId)) throw new Error("invalid external id");
  const audience = `migrateiq-${environment}-azure-${externalId}`;
  const names = {
    // With the code of the connection, so that running the commands again finds the same application.
    APP_NAME: `MigrateIQ ${environment} reader ${externalId}`,
    ROLE_NAME: AZURE_ROLE_NAME,
  };
  const settings = remove ? names : {
    ...names,
    ISSUER: issuer,
    SUBJECT: roleArn,
    AUDIENCE: audience,
    CREDENTIAL: JSON.stringify({ name: `migrateiq-${environment}`, issuer, subject: roleArn, audiences: [audience] }),
    ACTIONS: ACTIONS.join(" "),
    ROLE_JSON: ROLE,
  };
  const lines = Object.entries(settings).map(([name, value]) => `${name}=${quoted(value)}`);
  // In parentheses: the shell reads all of it before it starts, and a stop does not close Cloud Shell.
  return `${WARNING}\n(\n${lines.join("\n")}\n${COMMON}${remove ? REMOVE : CONNECT})\n`;
}

export const connectCommands = (reader: AzureReader, externalId: string): string => commands(reader, externalId, false);

export const removeCommands = (reader: AzureReader, externalId: string): string => commands(reader, externalId, true);
