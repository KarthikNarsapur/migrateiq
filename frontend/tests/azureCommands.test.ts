// @vitest-environment node
/** The commands that customers run as Owner of their Azure: what can get into them, and what they do to a small pretended Azure. */
import { spawnSync } from "node:child_process";
import { chmodSync, existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { connectCommands, removeCommands } from "../src/connect/azure";
import ACTIONS from "../src/connect/azureActions.json";
import { AZURE_READER, BAD_AZURE_ROLE_ARNS, BAD_ISSUERS } from "./helpers";

const CODE = "7d1f0c52-93ab-4c1e-8f00-000000000001";
const DIRECTORY = "aaaaaaaa-0000-4000-8000-000000000000";
const sub = (n: number) => `11111111-0000-4000-8000-00000000000${n}`;
const scope = (n: number) => `/subscriptions/${sub(n)}`;
const CONNECT = connectCommands(AZURE_READER, CODE);
const REMOVE = removeCommands(AZURE_READER, CODE);
const BOTH = [
  ["connect", CONNECT],
  ["remove", REMOVE],
] as const;

describe("the permissions", () => {
  it("are 17 read permissions, sorted, exact and without a wildcard", () => {
    expect(ACTIONS).toHaveLength(17);
    expect(ACTIONS).toEqual([...new Set(ACTIONS)].sort());
    for (const action of ACTIONS) expect(action).toMatch(/^Microsoft\.[A-Za-z]+(\/[A-Za-z]+)+\/read$/);
  });
});

describe("what gets into the commands", () => {
  it.each(BOTH)("%s: starts with the warning, and is safe to paste", (_name, text) => {
    expect(text.split("\n")[0]).toBe("# Only run this if you copied it yourself from your own MigrateIQ account.");
    // A tab completes, and "!" brings back an old command, also inside double quotes.
    expect(text).toMatch(/^[\n\x20-\x7e]+$/);
    expect(text).not.toContain("!");
    expect(text.split("\n")[1]).toBe("(");
    expect(text.endsWith("\n)\n")).toBe(true);
    expect(Math.max(...text.split("\n").map((line) => line.length))).toBeLessThan(2000);
    expect(spawnSync("bash", ["-n"], { input: text, encoding: "utf8" })).toMatchObject({ status: 0, stderr: "" });
  });

  it("no secret, no other right, and nothing from another address", () => {
    expect(CONNECT).not.toMatch(/credential reset|create-for-rbac|admin-consent|permission add|curl|wget|\beval\b/);
    expect([...CONNECT.matchAll(/https?:\/\/[^"']*/g)].every(([url]) => url === AZURE_READER.issuer)).toBe(true);
  });

  it("only the three values, each with its exact form", () => {
    for (const make of [connectCommands, removeCommands]) {
      for (const issuer of BAD_ISSUERS) expect(() => make({ ...AZURE_READER, issuer }, CODE), issuer).toThrow("invalid issuer");
      for (const roleArn of BAD_AZURE_ROLE_ARNS) expect(() => make({ ...AZURE_READER, roleArn }, CODE), roleArn).toThrow("invalid reader role");
      for (const bad of ["", "x", `${CODE}\n`, `${CODE}'`, `${CODE}$(id)`, "$(id)", "`id`", "';id;'", CODE.toUpperCase(), CODE.replace("-4", "-1")]) {
        expect(() => make(AZURE_READER, bad), bad).toThrow("invalid external id");
      }
    }
  });
});

interface Azure {
  directory: string;
  subscriptions: [string, string][];
  apps: { id: string; name: string; passwords: number; trust: { issuer: string; subject: string; audiences: string[] }[] }[];
  identities: { id: string; app: string }[];
  roles: { name: string; roleName: string; actions: string[]; dataActions: string[]; notActions: string[]; scopes: string[] }[];
  rights: { id: string; scope: string; who: string; role: string }[];
  log: string[][];
  failAt?: number;
}

describe("what the commands do", () => {
  let folder: string;
  const state = () => join(folder, "azure.json");
  const azure = (): Azure => JSON.parse(readFileSync(state(), "utf8")) as Azure;
  const change = (over: Partial<Azure>) => writeFileSync(state(), JSON.stringify({ ...azure(), log: [], ...over }));

  beforeEach(() => {
    folder = mkdtempSync(join(tmpdir(), "azure-commands-"));
    const program = (name: string, text: string) => {
      writeFileSync(join(folder, name), `#!/bin/sh\n${text}\n`);
      chmodSync(join(folder, name), 0o755);
    };
    program("az", `exec "${process.execPath}" "${join(import.meta.dirname, "fakeAz.mjs")}" "$@"`);
    program("sleep", "exit 0");
    writeFileSync(
      state(),
      JSON.stringify({
        directory: DIRECTORY,
        subscriptions: [
          [sub(1), "Shop"],
          [sub(2), "$(touch hacked) `touch hacked`"],
          [sub(3), "Third"],
        ],
        apps: [],
        identities: [],
        roles: [],
        rights: [],
        log: [],
      }),
    );
  });
  afterEach(() => rmSync(folder, { recursive: true }));

  const run = (text: string, answer: string) => {
    writeFileSync(join(folder, "commands.sh"), text);
    const { status, stdout, stderr } = spawnSync("bash", ["commands.sh"], {
      cwd: folder,
      input: `${answer}\n`,
      encoding: "utf8",
      env: { PATH: `${folder}:${process.env.PATH ?? ""}`, STATE: state() },
    });
    expect(existsSync(join(folder, "hacked"))).toBe(false);
    return { status, stdout, stderr };
  };
  /** The calls that change something. */
  const changes = () => azure().log.map((call) => call.join(" ")).filter((call) => /^[a-z -]*\b(create|update|delete)\b/.test(call));
  const rights = () => azure().rights.map((one) => one.scope).sort();

  it("one subscription: everything as in the design, and the two IDs", () => {
    const { status, stdout, stderr } = run(CONNECT, "2");
    expect([status, stderr]).toEqual([0, ""]);
    const { apps, identities, roles, log } = azure();
    expect(apps).toEqual([
      {
        id: expect.any(String),
        name: `MigrateIQ dev reader ${CODE}`,
        passwords: 0,
        trust: [
          { name: "migrateiq-dev", issuer: AZURE_READER.issuer, subject: AZURE_READER.roleArn, audiences: [`migrateiq-dev-azure-${CODE}`] },
        ],
      },
    ]);
    expect(roles).toEqual([
      { name: expect.any(String), roleName: "MigrateIQ Inventory Reader", actions: ACTIONS, dataActions: [], notActions: [], scopes: [scope(2)] },
    ]);
    expect(azure().rights).toEqual([
      { id: expect.any(String), scope: scope(2), who: identities[0]?.id, role: `${scope(2)}/providers/Microsoft.Authorization/roleDefinitions/${roles[0]?.name}` },
    ]);
    expect(log.find((call) => call.join(" ").startsWith("ad app create"))).toContain("AzureADMyOrg");
    expect(changes()).toHaveLength(5);
    expect(stdout).toMatch(new RegExp(`Directory ID: +${DIRECTORY}\n +Application ID: +${apps[0]?.id}\n`));
  });

  it("several, and run again: nothing is made twice", () => {
    expect(run(CONNECT, "1, 3").status).toBe(0);
    expect(rights()).toEqual([scope(1), scope(3)]);
    const before = azure();
    change({});
    expect(run(CONNECT, "1 3").status).toBe(0);
    expect(changes()).toEqual([]);
    expect({ ...azure(), log: [] }).toEqual({ ...before, log: [] });
  });

  it("a role that is only there for another subscription gets the new ones too, and keeps the old", () => {
    run(CONNECT, "3");
    expect(run(CONNECT, "1 2").status).toBe(0);
    expect(azure().roles).toHaveLength(1);
    expect(azure().roles[0]?.scopes).toEqual([scope(3), scope(1), scope(2)]);
    expect(rights()).toEqual([scope(1), scope(2), scope(3)]);
  });

  it("a role with other permissions gets exactly ours", () => {
    run(CONNECT, "1");
    const role = azure().roles[0] as Azure["roles"][number];
    for (const over of [{ actions: ["*"] }, { actions: ACTIONS.slice(1) }, { dataActions: ["Microsoft.Storage/*"] }, { notActions: ["*/read"] }]) {
      change({ roles: [{ ...role, ...over }] });
      expect(run(CONNECT, "1").status).toBe(0);
      expect(azure().roles).toEqual([role]);
    }
  });

  it("an application that is not only ours is never given a role", () => {
    run(CONNECT, "1");
    const app = azure().apps[0] as Azure["apps"][number];
    const trust = app.trust[0] as Azure["apps"][number]["trust"][number];
    for (const apps of [
      [{ ...app, passwords: 1 }],
      [app, { ...app, id: sub(9) }],
      [{ ...app, trust: [{ ...trust, subject: "somebody" }] }],
      [{ ...app, trust: [trust, { ...trust, issuer: "https://evil.example.com" }] }],
    ]) {
      change({ apps });
      expect(run(CONNECT, "2")).toMatchObject({ status: 1, stderr: expect.stringContaining("Stopped: ") });
      expect(changes()).toEqual([]);
    }
  });

  it.each(["", "0", "4", "all 1", "1 x", "*", "$(touch hacked)", "a[$(touch hacked)]", "1;touch hacked"])(
    "changes nothing after the answer %j",
    (answer) => {
      expect(run(CONNECT, answer)).toMatchObject({ status: 1, stderr: expect.stringContaining("Nothing was changed.") });
      expect(changes()).toEqual([]);
    },
  );

  it.each([
    ["connect", CONNECT, "1", 12],
    ["remove", REMOVE, "yes", 11],
  ])("%s: stops at the first error with a clear text, and works when it is run again", (name, text, answer, calls) => {
    if (name === "remove") run(CONNECT, "1");
    const start = azure();
    change({});
    expect(run(text, answer).status).toBe(0);
    const good = azure();
    expect(good.log).toHaveLength(calls);
    for (let failAt = 1; failAt <= calls; failAt += 1) {
      change({ ...start, log: [], failAt });
      const { status, stderr, stdout } = run(text, answer);
      const failed = good.log[failAt - 1]?.join(" ") ?? "";
      expect(status, failed).toBe(1);
      expect(stderr, failed).toMatch(/\nStopped: [A-Z][^\n]+\n$/);
      expect(stdout, failed).not.toContain("Done.");
      // After the failed call nothing is changed any more.
      const after = azure().log.slice(failAt).filter((call) => call.some((word) => ["create", "update", "delete"].includes(word)));
      expect(after, failed).toEqual([]);
      const now = azure();
      delete now.failAt;
      writeFileSync(state(), JSON.stringify(now));
      expect(run(text, answer).status, failed).toBe(0);
      const { apps, roles, rights: given } = azure();
      expect([apps.length, roles.length, given.length], failed).toEqual([good.apps.length, good.roles.length, good.rights.length]);
    }
  });

  it("removal: rights, application, role, in this order, and only of this connection", () => {
    run(CONNECT, "1 2");
    const other = connectCommands(AZURE_READER, CODE.replace(/1$/, "2"));
    run(other, "2");
    change({});
    expect(run(REMOVE, "no").status).toBe(1);
    expect(changes()).toEqual([]);

    // The role is still used by the other connection.
    expect(run(REMOVE, "yes")).toMatchObject({ status: 1, stderr: expect.stringContaining("MigrateIQ has no access any more") });
    expect(azure().apps.map(({ name }) => name)).toEqual([`MigrateIQ dev reader ${CODE.replace(/1$/, "2")}`]);
    expect(rights()).toEqual([scope(2)]);
    expect(azure().roles).toHaveLength(1);

    change({});
    expect(run(removeCommands(AZURE_READER, CODE.replace(/1$/, "2")), "yes").status).toBe(0);
    expect(changes().map((call) => call.split(" --")[0])).toEqual(["role assignment delete", "ad app delete", "role definition delete"]);
    expect(azure()).toMatchObject({ apps: [], rights: [], roles: [] });
    // Nothing is left: it does not claim more than it knows.
    expect(run(REMOVE, "yes")).toMatchObject({ status: 0, stdout: expect.stringContaining("Nothing of this connection is in this directory") });
  });
});
