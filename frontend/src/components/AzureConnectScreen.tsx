/**
 * Connect Azure subscriptions: name the connection, run our commands in Azure Cloud Shell, give the two IDs that they show, test
 * and read. What is said about the commands must stay true of connect/azure.ts and docs/azure-connect-design.md.
 */

import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { addAzureConnection, type AzureConnection, type AzureIds, type AzureProblem } from "../api/connections";
import { UUID } from "../api/assessments";
import type { AppConfig, AzureReader } from "../config";
import { AZURE_ROLE_NAME, connectCommands, removeCommands } from "../connect/azure";
import AZURE_ACTIONS from "../connect/azureActions.json";
import type { StartInput } from "../api/assessments";
import { isRegionCode } from "../regions";
import { RouteLink } from "../shell/RouteLink";
import { Connections, Disconnected, ReadQuestion, type Cloud, type ReadQuestionProps } from "./ConnectScreen";
import { grouped } from "./format";
import { Notice } from "./Notice";
import { ESTATE_REGION, RegionField } from "./RegionField";
import { Command, Step } from "./Steps";

const WAIT = "Azure can take up to 10 minutes to accept a new connection.";

const PROBLEM_TEXT: Record<AzureProblem, string> = {
  azure_refused: `Azure did not let MigrateIQ in. ${WAIT} If you have just run the commands, wait and test again. If it still does not work, open the setup steps, check both IDs, and run the commands of this connection again. If the connection worked before and its application was deleted, add a new connection: a new application has another ID.`,
  no_subscriptions: `MigrateIQ could sign in, but it sees no subscription. ${WAIT} Wait and test again. If it still sees none, open the setup steps, run the commands again and choose your subscriptions.`,
  account_too_large:
    "MigrateIQ can see more than 100 subscriptions, too many to read at once. Take its role away from some of them in Azure, then test again. Or run our script in Azure and choose up to 100 subscriptions.",
  try_again:
    "Azure did not answer clearly. Test again in a minute. If this happens again, open the setup steps, check both IDs, and run the commands of this connection again.",
};

function advice({ status, problem, ids, subscriptions }: AzureConnection): ReactNode {
  if (problem !== null && status !== "CONNECTED") return <p>{PROBLEM_TEXT[problem]}</p>;
  if (ids === null) return <p>Open the setup steps, run the commands in Azure, then enter the two IDs there.</p>;
  if (status !== "CONNECTED" || subscriptions === null) return null;
  return (
    <>
      <p>
        MigrateIQ can see{" "}
        <strong>
          {grouped(subscriptions)} {subscriptions === 1 ? "subscription" : "subscriptions"}
        </strong>
        . Compare this number with how many you chose.
      </p>
      <p>
        If it is lower, wait up to 10 minutes and test again. If it is higher, somebody gave MigrateIQ more rights in Azure:
        check them before you go on.
      </p>
    </>
  );
}

function AzureReadQuestion({ onRead, ...props }: ReadQuestionProps) {
  const [region, setRegion] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const select = useRef<HTMLSelectElement>(null);
  return (
    <ReadQuestion
      {...props}
      what="the Azure subscriptions of"
      onYes={() => {
        if (isRegionCode(region)) {
          onRead({ targetRegion: region });
          return;
        }
        setProblem(ESTATE_REGION.problem);
        select.current?.focus();
      }}
      facts={
        <>
          <li>
            <strong>It only reads.</strong> It changes nothing in your subscriptions.
          </li>
          <li>
            <strong>Microsoft usually charges nothing for it.</strong> The first 1,000,000 requests for metrics in a month
            are free, and 1,000 more cost 0.01 USD (December 2026).
          </li>
          <li>
            <strong>It can take up to 15 minutes.</strong> You can close the page meanwhile. Come back within a day to finish
            it: you will find the assessment in History.
          </li>
          <li>
            <strong>Best from day 6 of a month.</strong> The costs are those of the month before, and Microsoft can change
            them until day 5.
          </li>
        </>
      }
    >
      <div className="form-step-body">
        <RegionField
          id="read-region"
          label={ESTATE_REGION.label}
          hint={ESTATE_REGION.connectedHint}
          value={region}
          problem={problem}
          disabled={props.busy}
          selectRef={select}
          onChange={(next) => {
            setRegion(next);
            setProblem(null);
          }}
        />
      </div>
    </ReadQuestion>
  );
}

const ID_FIELDS = [
  { key: "directoryId", id: "directory-id", label: "Directory ID" },
  { key: "applicationId", id: "application-id", label: "Application ID" },
] as const;

/** The two IDs that the commands show at their end. */
function IdForm({ busy, onTest }: { readonly busy: boolean; readonly onTest: (ids: AzureIds) => void }) {
  const [typed, setTyped] = useState<AzureIds>({ directoryId: "", applicationId: "" });
  const [problem, setProblem] = useState<(typeof ID_FIELDS)[number] | null>(null);
  useEffect(() => {
    if (problem !== null) document.getElementById(problem.id)?.focus();
  }, [problem]);

  function submit(event: FormEvent<HTMLFormElement>): void {
    event.preventDefault();
    const ids: AzureIds = {
      directoryId: typed.directoryId.trim().toLowerCase(),
      applicationId: typed.applicationId.trim().toLowerCase(),
    };
    const wrong = ID_FIELDS.find(({ key }) => !UUID.test(ids[key])) ?? null;
    setProblem(wrong);
    if (wrong === null) onTest(ids);
  }

  return (
    <form className="connect-form" onSubmit={submit} noValidate>
      {ID_FIELDS.map((field) => (
        <div key={field.key} className="form-step-body">
          <label className="field-label" htmlFor={field.id}>
            {field.label}
          </label>
          <input
            id={field.id}
            className="text-input"
            type="text"
            autoComplete="off"
            autoCapitalize="none"
            spellCheck={false}
            maxLength={64}
            value={typed[field.key]}
            aria-invalid={problem?.key === field.key}
            aria-describedby={`${field.id}-problem`}
            onChange={(event) => setTyped({ ...typed, [field.key]: event.target.value })}
          />
          {problem?.key === field.key && (
            <Notice tone="error" id={`${field.id}-problem`}>
              <p>Enter the {field.label.toLowerCase().replace(" id", " ID")} as the commands show it: 36 letters, numbers and dashes.</p>
            </Notice>
          )}
        </div>
      ))}
      <div className="actions">
        <button type="submit" className="lp-btn lp-btn-primary" disabled={busy}>
          Test connection
        </button>
      </div>
    </form>
  );
}

const CLOUD_SHELL = (
  <p>
    Sign in to the Azure portal, open <strong>Cloud Shell</strong> and choose <strong>Bash</strong>. It is a terminal in your
    browser.
  </p>
);

const REMOVAL = (
  <p>
    The commands first remove the rights, which ends our access within about 10 minutes, then delete the application, then the
    role if no other connection uses it. They ask before they change anything, and say at the end what is left.
  </p>
);

function Setup({
  asked,
  current,
  reader,
  busy,
  onTest,
}: {
  readonly asked: AzureConnection;
  readonly current: AzureConnection;
  readonly reader: AzureReader;
  readonly busy: boolean;
  readonly onTest: (ids: AzureIds) => void;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => heading.current?.focus(), [asked]);
  return (
    <section className="lp-card setup" aria-labelledby="setup-heading">
      <h2 id="setup-heading" ref={heading} tabIndex={-1}>
        Set up <bdi>{asked.label}</bdi>
      </h2>
      <ul className="sentences">
        <li>
          <strong>MigrateIQ can only read.</strong> It sees names, sizes, states, use and costs in the subscriptions that you
          choose. It cannot read your files, the data in your databases, your passwords or your keys.
        </li>
        <li>
          <strong>What you need.</strong> The right to register an application, and the role <strong>Owner</strong> or{" "}
          <strong>User Access Administrator</strong> on each of these subscriptions.
        </li>
        <li>
          <strong>Costs can be hidden.</strong> With an Enterprise Agreement, an administrator must allow{" "}
          <strong>AO view charges</strong>. Without it, your results have no costs.
        </li>
      </ul>
      <Notice>
        <p>
          Only run commands that you copied yourself from your own MigrateIQ account. Never run commands that somebody sent you:
          they could give them access to your Azure.
        </p>
      </Notice>
      <ol className="aws-steps">
        <Step number={1} title="Open Azure Cloud Shell">
          {CLOUD_SHELL}
        </Step>
        <Step number={2} title="Copy the commands and run them there">
          <p>
            Paste them and press Enter. They list your subscriptions, ask which ones MigrateIQ may read, and change something only
              after you type <code>yes</code>. If they stop, they
            say why, and you can run them again.
          </p>
          <Command block label="the commands" text={connectCommands(reader, asked.externalId)} />
          <details className="more">
            <summary>What the commands do</summary>
            <ul className="sentences">
              <li>They make an application in your directory. It has no password and no other rights.</li>
              <li>The application trusts only MigrateIQ, and only for this connection.</li>
              <li>
                They make the role {AZURE_ROLE_NAME}. If it is already there, they add the missing subscriptions. If its
                permissions are not these, they ask before they set them back, for all connections that use it.
              </li>
              <li>They give this role to the application, in the subscriptions that you choose.</li>
            </ul>
            <p>The role allows this and nothing else:</p>
            <ul className="column-list">
              {AZURE_ACTIONS.map((action) => (
                <li key={action}>
                  <code>{action}</code>
                </li>
              ))}
            </ul>
          </details>
          <details className="more">
            <summary>Your subscriptions are in another directory</summary>
            <p>
              The commands work in the directory that Cloud Shell is signed in to. For another one, run{" "}
              <code>az login --tenant</code> with its name first.
            </p>
          </details>
        </Step>
        <Step number={3} title="Enter the two IDs and test">
          {current.status === "CONNECTED" ? (
            <p>This connection works, so its IDs cannot be changed any more. You can test it in the list above.</p>
          ) : (
            <>
              <p>The commands show both IDs at the end. They are not secret. {WAIT}</p>
              <IdForm busy={busy || current.status === "TESTING"} onTest={onTest} />
            </>
          )}
        </Step>
      </ol>
      <details className="more">
        <summary>Add or remove a subscription later</summary>
        <p>
          To add one, run the same commands again and choose it. To remove one, open it in the Azure portal, choose{" "}
          <strong>Access control (IAM) &gt; Role assignments</strong> and remove the role {AZURE_ROLE_NAME}. Then test the
          connection again to see the new number.
        </p>
      </details>
      <details className="more">
        <summary>Remove MigrateIQ from your Azure</summary>
        {REMOVAL}
        <Command block label="the commands for removal" text={removeCommands(reader, asked.externalId)} />
      </details>
    </section>
  );
}

const azureCloud = (reader: AzureReader): Cloud<AzureConnection> => ({
  kind: "azure",
  otherName: "AWS",
  errors: { list: "azure-connections", test: "azure-connection-test", read: "azure-connection-read" },
  back: (
    <RouteLink to={{ name: "azure-to-aws" }} className="back-link">
      Back to Azure to AWS
    </RouteLink>
  ),
  title: "Connect Azure",
  intro:
    "Name the connection here, then run our commands in your Azure. They give MigrateIQ a role that can only read. You never give us a password or a key.",
  addTitle: "Add a connection",
  addButton: "Add connection",
  byAccount: false,
  nameHint: "Your own name for these subscriptions, for example Production. Start with a letter or a number.",
  add: addAzureConnection,
  facts: ({ ids }) =>
    ids === null ? "No IDs yet." : `Directory ending ${ids.directoryLast4}, application ending ${ids.applicationLast4}.`,
  canTest: ({ ids }) => ids !== null,
  advice,
  readButton: "Read my subscriptions",
  Question: AzureReadQuestion,
  disconnectText:
    "MigrateIQ can then no longer read these subscriptions; a reading that already runs can take up to 15 more minutes. To connect them again later, you add a new connection and run its commands.",
  setup: (asked, current, busy, onTest) => (
    <Setup asked={asked} current={current} reader={reader} busy={busy} onTest={onTest} />
  ),
  gone: (connection) => (
    <Disconnected connection={connection}>
      <p>
        If you ran the setup commands, the application and the role are still in your Azure. To delete them, run these commands
        in Azure Cloud Shell. Copy them now: this page does not show them again.
      </p>
      {CLOUD_SHELL}
      {REMOVAL}
      <Command block label="the commands for removal" text={removeCommands(reader, connection.externalId)} />
    </Disconnected>
  ),
});

export function AzureConnectScreen({
  reader,
  ...props
}: {
  readonly config: AppConfig;
  readonly reader: AzureReader;
  readonly onReading: (assessmentId: string, label: string, input: StartInput) => void;
  readonly onOpen: (assessmentId: string) => void;
}) {
  return <Connections {...props} cloud={azureCloud(reader)} />;
}
