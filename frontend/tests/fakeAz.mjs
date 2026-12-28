/**
 * Stands in for the Azure CLI in tests of our commands: it keeps a small Azure in the file $STATE and answers as `-o tsv` does.
 * `failAt` makes the call with that number fail; in the subscriptions of `closed` nothing about roles can be read or changed. The queries (JMESPath) are not run: each answer is what the query
 * means, and a test compares every call, with its query and its flags, with the exact text.
 */
import { randomUUID } from "node:crypto";
import { readFileSync, writeFileSync } from "node:fs";
import process from "node:process";

const args = process.argv.slice(2);
const file = process.env.STATE ?? "";
const azure = JSON.parse(readFileSync(file, "utf8"));
azure.log.push(args);

const command = args.slice(0, args.findIndex((arg) => arg.startsWith("-"))).join(" ");
const option = (name) => (args.includes(name) ? args[args.indexOf(name) + 1] : undefined);
const inFilter = () => /eq '([^']*)'$/.exec(option("--filter"))?.[1];
const end = (rows = [], error = "") => {
  writeFileSync(file, JSON.stringify(azure));
  if (error !== "") process.stderr.write(`ERROR: ${error}\n`);
  process.stdout.write(rows.map((row) => `${[row].flat().join("\t")}\n`).join(""));
  process.exit(error === "" ? 0 : 1);
};
const saved = (definition) => ({
  name: definition.id?.split("/").at(-1) ?? randomUUID(),
  roleName: definition.roleName ?? definition.Name,
  actions: definition.Actions,
  dataActions: definition.DataActions,
  notActions: definition.NotActions,
  scopes: definition.AssignableScopes,
});

const COMMANDS = {
  "account show": () => [azure.directory],
  "account list": () => azure.subscriptions,
  "ad app list": () =>
    azure.apps.filter((app) => app.name === inFilter()).map((app) => (option("--query") === "[].appId" ? app.id : [app.id, app.passwords, 0])),
  "ad app create": () => {
    azure.apps.push({ id: randomUUID(), name: option("--display-name"), passwords: 0, trust: [] });
    return [azure.apps.at(-1).id];
  },
  "ad app delete": () => {
    azure.apps = azure.apps.filter((app) => app.id !== option("--id"));
  },
  "ad sp list": () => azure.identities.filter((one) => one.app === inFilter()).map((one) => one.id),
  "ad sp create": () => {
    azure.identities.push({ id: randomUUID(), app: option("--id") });
    return [azure.identities.at(-1).id];
  },
  "ad app federated-credential list": () =>
    azure.apps.find((app) => app.id === option("--id")).trust.map((one) => [one.issuer, one.subject, one.audiences.join(" ")]),
  "ad app federated-credential create": () => {
    azure.apps.find((app) => app.id === option("--id")).trust.push(JSON.parse(option("--parameters")));
  },
  "role definition list": () =>
    azure.roles
      .filter((role) => role.roleName === option("--name") && role.scopes.includes(option("--scope")))
      .map((role) => [role.name, role.dataActions.length, role.notActions.length, role.scopes.join(" "), [...role.actions].sort().join(" ")]),
  "role definition create": () => {
    const role = saved(JSON.parse(option("--role-definition")));
    if (azure.roles.some(({ roleName }) => roleName === role.roleName)) end([], "(RoleDefinitionWithSameNameExists)");
    azure.roles.push(role);
    return [role.name];
  },
  "role definition update": () => {
    const role = saved(JSON.parse(option("--role-definition")));
    azure.roles = azure.roles.map((one) => (one.name === role.name ? role : one));
  },
  "role definition delete": () => {
    if (azure.rights.some(({ role }) => role.endsWith(option("--name")))) end([], "(RoleDefinitionHasAssignments)");
    azure.roles = azure.roles.filter((role) => role.name !== option("--name"));
  },
  "role assignment list": () =>
    azure.rights
      .filter((one) => one.who === option("--assignee-object-id") && one.scope === (option("--scope") ?? `/subscriptions/${option("--subscription")}`))
      .map((one) => one.id),
  "role assignment create": () => {
    const scope = option("--scope");
    azure.rights.push({ id: `${scope}/roleAssignments/${randomUUID()}`, scope, who: option("--assignee-object-id"), role: option("--role") });
  },
  "role assignment delete": () => {
    azure.rights = azure.rights.filter((one) => one.id !== option("--ids"));
  },
};

if (azure.failAt === azure.log.length) end([], "(AuthorizationFailed) a failure for the test");
if (command.startsWith("role") && azure.closed?.some((id) => args.join(" ").includes(id))) end([], "(AuthorizationFailed) closed");
if (!Object.hasOwn(COMMANDS, command)) end([], `unknown command: ${command}`);
end(COMMANDS[command]() ?? []);
