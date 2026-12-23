/**
 * Connect an AWS account: add it to the list, make the read-only role in it, test it and read the account. What is said about the
 * role must stay true of connect/role.ts and docs/aws-connect-design.md.
 */

import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import type { StartInput } from "../api/assessments";
import {
  addConnection,
  deleteConnection,
  listConnections,
  MAX_CONNECTIONS,
  readAccount,
  testConnection,
  type Connection,
  type ConnectionProblem,
} from "../api/connections";
import { abortableSleep, FAST_INTERVAL_MS } from "../api/poller";
import type { AppConfig } from "../config";
import { DEPLOY_COMMAND, permissionsPolicy, ROLE_NAME, roleTemplate, TEMPLATE_FILE, trustPolicy } from "../connect/role";
import type { ErrorContext } from "../messages";
import { AlertIcon, ArrowRightIcon, CheckIcon, ClockIcon, DownloadIcon, PlusIcon, TrashIcon } from "../landing/icons";
import { RouteLink } from "../shell/RouteLink";
import { ErrorNotice } from "./ErrorNotice";
import { MoveFields, NO_MOVE, readMove, type MoveProblem } from "./MoveFields";
import { Notice } from "./Notice";
import { Command, Step } from "./Steps";

const MAX_LABEL = 64;
/** How often the result of a test is asked for: about a minute, for a test of a few seconds. */
const TEST_POLLS = 20;

/** A month in letters: no doubt about which number is the day. */
const LOCAL_DATE = new Intl.DateTimeFormat("en-GB", { dateStyle: "medium" });

interface StateView {
  readonly text: string;
  readonly tone: "neutral" | "success" | "error";
  readonly icon: ReactNode;
}

const STATUS: Record<Connection["status"], StateView> = {
  UNTESTED: { text: "Not tested yet", tone: "neutral", icon: <ClockIcon className="icon icon-sm" /> },
  TESTING: { text: "Testing the connection…", tone: "neutral", icon: <span className="spinner" aria-hidden="true" /> },
  CONNECTED: { text: "Connected", tone: "success", icon: <CheckIcon className="icon icon-sm" /> },
  REFUSED: { text: "Access refused", tone: "error", icon: <AlertIcon className="icon icon-sm" /> },
};
const NOT_CLEAR: StateView = { text: "Could not be tested", tone: "neutral", icon: <AlertIcon className="icon icon-sm" /> };

/** The state of a connection, in words. */
function stateOf({ status, problem }: Connection, lost: boolean): StateView {
  if (status === "TESTING" && lost) return { ...NOT_CLEAR, text: "No test result yet" };
  return status === "UNTESTED" && problem !== null ? NOT_CLEAR : STATUS[status];
}

const PROBLEM_TEXT: Record<ConnectionProblem, string> = {
  role_refused: `AWS did not let MigrateIQ use the role. Check that this account has a role with exactly the name ${ROLE_NAME}, made with the template of this connection. If you have just created it, wait a minute and test again.`,
  external_id_not_required:
    "The role also lets others in, because it does not ask for the external ID. Delete the role and create it again with the setup steps here, then test again.",
  try_again: "AWS did not answer clearly. Test again in a minute.",
};

/** Asks before the account is read, because AWS charges for it. The safe choice takes the focus. */
function ReadQuestion({
  connection,
  busy,
  sending,
  onRead,
  onCancel,
}: {
  readonly connection: Connection;
  readonly busy: boolean;
  readonly sending: boolean;
  readonly onRead: (input: StartInput) => void;
  readonly onCancel: () => void;
}) {
  const [move, setMove] = useState(NO_MOVE);
  const [moveProblem, setMoveProblem] = useState<MoveProblem | null>(null);
  const cancel = useRef<HTMLButtonElement>(null);
  useEffect(() => cancel.current?.focus(), []);
  const id = `question-${connection.connectionId}`;
  return (
    <div className="lp-card confirm" role="alertdialog" aria-labelledby={id} aria-describedby={`${id}-facts`}>
      <p id={id}>
        Read the AWS account <bdi>{connection.label}</bdi> now?
      </p>
      <ul id={`${id}-facts`} className="sentences">
        <li>
          <strong>It only reads.</strong> It changes nothing in your account.
        </li>
        <li>
          <strong>AWS charges your account for some of the reads:</strong> about 1 USD at most for one reading.
        </li>
        <li>
          <strong>It can take up to 15 minutes.</strong> You can close the page meanwhile. Come back
          within a day to finish it: you will find the assessment in History.
        </li>
      </ul>
      <MoveFields
        id="read-move"
        connected
        draft={move}
        problem={moveProblem}
        disabled={busy}
        onChange={(next) => {
          setMove(next);
          setMoveProblem(null);
        }}
      />
      <div className="actions">
        <button
          type="button"
          className="lp-btn lp-btn-primary"
          disabled={busy}
          onClick={() => {
            const input = readMove(move);
            if (typeof input === "object" && "field" in input) setMoveProblem(input);
            else onRead(input);
          }}
        >
          {sending ? "Starting…" : "Yes, read it"}
        </button>
        <button ref={cancel} type="button" className="lp-btn btn-secondary" disabled={busy} onClick={onCancel}>
          Cancel
        </button>
      </div>
    </div>
  );
}

interface Problem {
  readonly field: "account-id" | "account-label";
  readonly text: string;
}

/** The three ways to make the role. The heading takes the focus each time the steps are asked for. */
function Setup({ connection, readerRoleArn }: { readonly connection: Connection; readonly readerRoleArn: string }) {
  const { label, accountLast4, externalId } = connection;
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => heading.current?.focus(), [connection]);

  const download = (
    <a
      className="lp-btn btn-secondary"
      href={`data:application/json,${encodeURIComponent(roleTemplate(readerRoleArn, externalId))}`}
      download={TEMPLATE_FILE}
    >
      <DownloadIcon className="icon icon-sm" />
      Download the template
    </a>
  );
  const account = (
    <>
      Sign in to the AWS console with the account ending <strong>{accountLast4}</strong>.
    </>
  );
  return (
    <section className="lp-card setup" aria-labelledby="setup-heading">
      <h2 id="setup-heading" ref={heading} tabIndex={-1}>
        Create the role for <bdi>{label}</bdi>
      </h2>
      <ul className="sentences">
        <li>
          <strong>The role can only read.</strong> It sees lists, sizes, use and costs. It cannot read your files,
          the data in your databases or your passwords.
        </li>
        <li>
          <strong>Costs need one more setting.</strong> The root user of the account must turn on{" "}
          <strong>IAM user and role access to Billing information</strong> on the Account page of the AWS console.
          Without it, your results have no costs.
        </li>
        <li>
          <strong>One connection for each AWS account.</strong> The role always has the same name. If the account
          already has a role {ROLE_NAME} from an earlier connection, delete that one first.
        </li>
      </ul>
      <Notice>
        <p>
          Only use a template that you downloaded yourself from your own MigrateIQ account. Never use one that somebody
          sent you: it could give them access to your account.
        </p>
      </Notice>

      <h3>Recommended: use the template</h3>
      <ol className="aws-steps">
        <Step number={1} title="Download the template">
          <p>A small text file for AWS CloudFormation. It creates the role {ROLE_NAME} and nothing else.</p>
          {download}
        </Step>
        <Step number={2} title="Upload it in CloudFormation">
          <p>
            {account} Open <strong>CloudFormation</strong> and choose{" "}
            <strong>Create stack &gt; With new resources</strong>. Choose <strong>Upload a template file</strong>,
            select the file and choose <strong>Next</strong>.
          </p>
        </Step>
        <Step number={3} title="Create the stack">
          <p>Enter this stack name, and keep all other settings as they are:</p>
          <Command label="the stack name" text={ROLE_NAME} />
          <p>
            AWS asks you to confirm that the stack creates an IAM role with a custom name. Tick the box, then choose{" "}
            <strong>Submit</strong>. The role is ready when the stack shows <strong>CREATE_COMPLETE</strong>.
          </p>
        </Step>
      </ol>

      <details className="more">
        <summary>Other way: one command in CloudShell</summary>
        <ol className="aws-steps">
          <Step number={1} title="Download the same template">
            {download}
          </Step>
          <Step number={2} title="Upload it to CloudShell">
            <p>
              {account} Open <strong>CloudShell</strong>, choose <strong>Actions &gt; Upload file</strong> and select
              the template.
            </p>
          </Step>
          <Step number={3} title="Run this command">
            <Command label="the command" text={DEPLOY_COMMAND} />
          </Step>
        </ol>
      </details>

      <details className="more">
        <summary>Other way: by hand in IAM</summary>
        <ol className="aws-steps">
          <Step number={1} title="Say who may use the role">
            <p>
              {account} Open <strong>IAM &gt; Roles &gt; Create role</strong> and choose{" "}
              <strong>Custom trust policy</strong>. Replace the text there with this one, then choose{" "}
              <strong>Next</strong>.
            </p>
            <Command block label="the trust policy" text={trustPolicy(readerRoleArn, externalId)} />
          </Step>
          <Step number={2} title="Add no AWS policy">
            <p>
              Do not select any policy in the list. Choose <strong>Next</strong>.
            </p>
          </Step>
          <Step number={3} title="Name the role">
            <p>
              Enter exactly this name, then choose <strong>Create role</strong>. MigrateIQ does not find a role with
              another name.
            </p>
            <Command label="the role name" text={ROLE_NAME} />
          </Step>
          <Step number={4} title="Say what the role may do">
            <p>
              Open the new role and choose <strong>Add permissions &gt; Create inline policy &gt; JSON</strong>.
              Replace the text there with this one and choose <strong>Next</strong>. Use {ROLE_NAME} as the policy name
              too, then choose <strong>Create policy</strong>.
            </p>
            <Command block label="the permissions policy" text={permissionsPolicy()} />
          </Step>
        </ol>
      </details>

      <p>
        When the role is ready, choose <strong>Test connection</strong> in the list above.
      </p>
    </section>
  );
}

/** Shown once the connection is gone here: only the customer can delete the role. It takes the focus. */
function Disconnected({ connection }: { readonly connection: Connection }) {
  const box = useRef<HTMLElement>(null);
  useEffect(() => box.current?.focus(), []);
  return (
    <section ref={box} tabIndex={-1} className="lp-card" aria-labelledby="gone-heading">
      <h2 id="gone-heading">
        <bdi>{connection.label}</bdi> is disconnected
      </h2>
      <p>
        The role is still in your AWS account, if you created it. To delete it, sign in to the AWS console with the
        account ending {connection.accountLast4}:
      </p>
      <ul className="sentences">
        <li>
          <strong>If you used the template or the command:</strong> open CloudFormation in the Region where you
          created the stack, select {ROLE_NAME} and choose <strong>Delete</strong>.
        </li>
        <li>
          <strong>If you created the role by hand:</strong> open IAM &gt; Roles, select {ROLE_NAME} and choose{" "}
          <strong>Delete</strong>.
        </li>
      </ul>
    </section>
  );
}

export function ConnectScreen({
  config,
  readerRoleArn,
  onReading,
  onOpen,
}: {
  readonly config: AppConfig;
  readonly readerRoleArn: string;
  /** A reading has started. Also called once the user has left the page. */
  readonly onReading: (assessmentId: string, label: string, input: StartInput) => void;
  /** Go to an assessment. */
  readonly onOpen: (assessmentId: string) => void;
}) {
  /** Null until the list has been loaded once. */
  const [connections, setConnections] = useState<readonly Connection[] | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [busy, setBusy] = useState<"loading" | "adding" | "testing" | "reading" | "disconnecting" | null>("loading");
  const [listError, setListError] = useState<unknown>(null);

  const [accountId, setAccountId] = useState("");
  const [label, setLabel] = useState("");
  const [problem, setProblem] = useState<Problem | null>(null);
  const [addError, setAddError] = useState<unknown>(null);

  /** The connection whose steps are shown. */
  const [setup, setSetup] = useState<Connection | null>(null);
  /** The connection to confirm the end or the reading of. */
  const [asked, setAsked] = useState<{ readonly id: string; readonly what: "disconnect" | "read" } | null>(null);
  /** Of what was asked for in the list. */
  const [actionError, setActionError] = useState<{ readonly error: unknown; readonly context: ErrorContext } | null>(null);
  /** The result of a test did not come in time: nothing is asked any more until the next test. */
  const [lost, setLost] = useState(false);
  const shown = useRef(false);
  const [gone, setGone] = useState<Connection | null>(null);
  const cancel = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    listConnections(config, signal)
      .then((next) => {
        if (signal.aborted) return;
        setConnections(next);
        setBusy(null);
      })
      .catch((caught: unknown) => {
        if (signal.aborted) return;
        setListError(caught);
        setBusy(null);
      });
    return () => controller.abort();
  }, [config, attempt]);

  useEffect(() => {
    shown.current = true;
    return () => {
      shown.current = false;
    };
  }, []);

  // Ask for the result of a test. Leaving the page ends it, and in a hidden tab nothing is asked.
  const waiting = !lost && busy !== "testing" && connections?.some(({ status }) => status === "TESTING") === true;
  useEffect(() => {
    if (!waiting) return undefined;
    const controller = new AbortController();
    const { signal } = controller;
    const ask = async (): Promise<void> => {
      let polls = 0;
      while (polls < TEST_POLLS) {
        await abortableSleep(FAST_INTERVAL_MS, signal);
        if (document.visibilityState === "hidden") continue;
        polls += 1;
        // One failed question does not matter: the next one follows.
        const next = await listConnections(config, signal).catch(() => []);
        signal.throwIfAborted();
        // Only the tested ones: the answer can be older than what was done to the others here.
        setConnections(
          (now) =>
            now?.map((one) =>
              one.status === "TESTING" ? (next.find((n) => n.connectionId === one.connectionId) ?? one) : one,
            ) ?? null,
        );
      }
      setLost(true);
    };
    ask().catch(() => undefined); // only ever aborted
    return () => controller.abort();
  }, [config, waiting]);

  // After a refused submit, go to the field to correct.
  useEffect(() => {
    if (problem !== null) document.getElementById(problem.field)?.focus();
  }, [problem]);

  // The safe choice takes the focus, so Enter or Space cannot disconnect by accident. Afterwards the
  // focus goes back to the button that asked, while there is one. (The question about reading does the first part itself.)
  useEffect(() => {
    if (asked === null) return undefined;
    cancel.current?.focus();
    return () => document.getElementById(`${asked.what}-${asked.id}`)?.focus();
  }, [asked]);

  function load(): void {
    setListError(null);
    setBusy("loading");
    setAttempt((n) => n + 1);
  }

  function submit(event: FormEvent<HTMLFormElement>): void {
    event.preventDefault();
    setAddError(null);
    // The AWS console shows an account ID as 1111-2222-3333.
    const digits = accountId.replace(/[\s-]/g, "");
    const name = label.trim();
    if (!/^[0-9]{12}$/.test(digits)) {
      setProblem({ field: "account-id", text: "Enter the 12 digits of the AWS account ID." });
      return;
    }
    // Counted in code points, as the backend does.
    if (name === "" || [...name].length > MAX_LABEL) {
      setProblem({ field: "account-label", text: `Enter a name of 1 to ${MAX_LABEL} characters.` });
      return;
    }
    setProblem(null);
    setBusy("adding");
    addConnection(config, digits, name)
      .then((added) => {
        setConnections((now) => [added, ...(now ?? [])]);
        setAccountId("");
        setLabel("");
        setGone(null);
        setSetup(added);
        setBusy(null);
      })
      .catch((caught: unknown) => {
        setAddError(caught);
        // It may have been added all the same, here or in another window.
        load();
      });
  }

  function test({ connectionId }: Connection): void {
    setActionError(null);
    setLost(false);
    setBusy("testing");
    testConnection(config, connectionId)
      .then((next) => {
        setConnections((now) => now?.map((one) => (one.connectionId === connectionId ? next : one)) ?? null);
        setBusy(null);
      })
      .catch((error: unknown) => {
        setActionError({ error, context: "connection-test" });
        load();
      });
  }

  function read({ connectionId, label: name }: Connection, input: StartInput): void {
    setActionError(null);
    setBusy("reading");
    readAccount(config, connectionId)
      .then((assessmentId) => {
        onReading(assessmentId, name, input);
        if (shown.current) onOpen(assessmentId);
      })
      .catch((error: unknown) => {
        setActionError({ error, context: "connection-read" });
        setAsked(null);
        load();
      });
  }

  function disconnect(connection: Connection): void {
    setActionError(null);
    setBusy("disconnecting");
    deleteConnection(config, connection.connectionId)
      .then(() => {
        setConnections((now) => (now ?? []).filter((one) => one.connectionId !== connection.connectionId));
        setSetup((now) => (now?.connectionId === connection.connectionId ? null : now));
        setAsked(null);
        setGone(connection);
        setBusy(null);
      })
      .catch((error: unknown) => {
        setActionError({ error, context: "connections" });
        setAsked(null);
        load();
      });
  }

  const problemOf = (field: Problem["field"]) =>
    problem?.field === field && (
      <Notice tone="error" id={`${field}-problem`}>
        <p>{problem.text}</p>
      </Notice>
    );

  return (
    <div className="screen">
      <header className="page-head">
        <div className="page-head-text">
          <RouteLink to={{ name: "aws-to-aws" }} className="back-link">
            Back to AWS to AWS
          </RouteLink>
          <h1>Connect an AWS account</h1>
          <p className="muted">
            Add your account here, then create a read-only role in it. You never give us a password or an access key.
          </p>
        </div>
      </header>

      <section className="lp-card" aria-labelledby="add-heading">
        <h2 id="add-heading">Add an account</h2>
        <form className="connect-form" onSubmit={submit} noValidate>
          <div className="form-step-body">
            <label className="field-label" htmlFor="account-id">
              AWS account ID
            </label>
            <p id="account-id-hint" className="field-hint">
              12 digits. Choose your account name at the top right of the AWS console to see it.
            </p>
            <input
              id="account-id"
              className="text-input"
              type="text"
              inputMode="numeric"
              autoComplete="off"
              maxLength={20}
              value={accountId}
              aria-invalid={problem?.field === "account-id"}
              aria-describedby="account-id-hint account-id-problem"
              onChange={(event) => setAccountId(event.target.value)}
            />
            {problemOf("account-id")}
          </div>
          <div className="form-step-body">
            <label className="field-label" htmlFor="account-label">
              Name
            </label>
            <p id="account-label-hint" className="field-hint">
              Your own name for this account, for example Production. Start with a letter or a number.
            </p>
            <input
              id="account-label"
              className="text-input"
              type="text"
              autoComplete="off"
              value={label}
              aria-invalid={problem?.field === "account-label"}
              aria-describedby="account-label-hint account-label-problem"
              onChange={(event) => setLabel(event.target.value)}
            />
            {problemOf("account-label")}
          </div>
          <div className="actions">
            <button type="submit" className="lp-btn lp-btn-primary" disabled={busy !== null || connections === null}>
              {busy === "adding" ? <span className="spinner" aria-hidden="true" /> : <PlusIcon className="icon icon-sm" />}
              Add account
            </button>
          </div>
          {addError !== null && <ErrorNotice error={addError} context="connections" />}
        </form>
      </section>

      {gone !== null && <Disconnected key={gone.connectionId} connection={gone} />}

      <section className="lp-card" aria-labelledby="list-heading">
        <h2 id="list-heading">Your connections</h2>
        {actionError !== null && <ErrorNotice {...actionError} />}
        <div className="history-summary">
          {busy === "loading" && <span className="spinner" aria-hidden="true" />}
          <p role="status">
            {busy === "loading"
              ? "Loading your connections…"
              : listError !== null || connections === null
                ? ""
                : connections.length === 0
                  ? "You have no connections yet."
                  : `${connections.length} of ${MAX_CONNECTIONS} connections.`}
          </p>
        </div>
        {listError !== null && (
          <>
            <ErrorNotice error={listError} context="connections" />
            <div className="actions">
              <button type="button" className="lp-btn btn-secondary" onClick={load}>
                Try again
              </button>
            </div>
          </>
        )}
        <ul>
          {connections?.map((connection) => {
            const { connectionId, label: name, accountLast4, status, createdAt, testedAt, problem: trouble } = connection;
            const { text, tone, icon } = stateOf(connection, lost);
            const questionId = `question-${connectionId}`;
            const question = asked?.id === connectionId ? asked.what : null;
            const cannotTest = busy !== null || (status === "TESTING" && !lost);
            return (
              <li key={connectionId} className="connection">
                <div className="page-head">
                  <div className="page-head-text">
                    <h3>
                      <bdi>{name}</bdi>
                    </h3>
                    <p className="muted">
                      Account ending {accountLast4}. Added{" "}
                      <time dateTime={createdAt}>{LOCAL_DATE.format(new Date(createdAt))}</time>.
                    </p>
                  </div>
                  {question === null && (
                    <div className="actions">
                      <button type="button" className="lp-btn btn-secondary" onClick={() => setSetup({ ...connection })}>
                        Setup steps<span className="visually-hidden"> for {name}</span>
                      </button>
                      <button
                        id={`disconnect-${connectionId}`}
                        type="button"
                        className="lp-btn btn-secondary btn-danger-text"
                        disabled={busy !== null}
                        onClick={() => {
                          setActionError(null);
                          setAsked({ id: connectionId, what: "disconnect" });
                        }}
                      >
                        <TrashIcon className="icon icon-sm" />
                        Disconnect<span className="visually-hidden"> {name}</span>
                      </button>
                    </div>
                  )}
                </div>
                {/* Always there, so that a change of the state is announced, with the name it belongs to. */}
                <div role="status" className="connection-state">
                  <p className={`history-status history-status-${tone}`}>
                    {icon}
                    <span>
                      <span className="visually-hidden">{name}: </span>
                      {text}
                      {status === "CONNECTED" && testedAt !== null && (
                        <>
                          . Last test: <time dateTime={testedAt}>{LOCAL_DATE.format(new Date(testedAt))}</time>.
                        </>
                      )}
                    </span>
                  </p>
                  {(status === "REFUSED" || status === "UNTESTED") && trouble !== null && <p>{PROBLEM_TEXT[trouble]}</p>}
                  {status === "TESTING" && lost && <p>The test takes longer than expected. Test again.</p>}
                  {status === "CONNECTED" && (
                    <p>
                      The test cannot check costs. To see them, the root user of the account must have turned on{" "}
                      <strong>IAM user and role access to Billing information</strong>.
                    </p>
                  )}
                </div>
                {question === null && (
                  <div className="actions">
                    {status === "CONNECTED" && (
                      <button
                        id={`read-${connectionId}`}
                        type="button"
                        className="lp-btn lp-btn-primary"
                        disabled={busy !== null}
                        onClick={() => {
                          setActionError(null);
                          setAsked({ id: connectionId, what: "read" });
                        }}
                      >
                        Read my account<span className="visually-hidden"> {name}</span>
                        <ArrowRightIcon className="icon icon-sm" />
                      </button>
                    )}
                    {/* Not `disabled`, which would take the focus away during a test. */}
                    <button
                      type="button"
                      className="lp-btn btn-secondary"
                      aria-disabled={cannotTest}
                      onClick={() => {
                        if (!cannotTest) test(connection);
                      }}
                    >
                      Test connection<span className="visually-hidden"> {name}</span>
                    </button>
                  </div>
                )}
                {question === "read" && (
                  <ReadQuestion
                    connection={connection}
                    busy={busy !== null}
                    sending={busy === "reading"}
                    onRead={(input) => read(connection, input)}
                    onCancel={() => setAsked(null)}
                  />
                )}
                {question === "disconnect" && (
                  <div className="lp-card confirm" role="alertdialog" aria-labelledby={questionId}>
                    <p id={questionId}>
                      Disconnect <bdi>{name}</bdi>? MigrateIQ can then no longer read this account; a reading that
                      already runs can take up to 15 more minutes. To connect it again
                      later, you must delete the role and create a new one.
                    </p>
                    <div className="actions">
                      <button
                        type="button"
                        className="lp-btn btn-danger"
                        disabled={busy !== null}
                        onClick={() => disconnect(connection)}
                      >
                        {busy === "disconnecting" ? "Disconnecting…" : "Yes, disconnect"}
                      </button>
                      <button
                        ref={cancel}
                        type="button"
                        className="lp-btn btn-secondary"
                        disabled={busy !== null}
                        onClick={() => setAsked(null)}
                      >
                        Cancel
                      </button>
                    </div>
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      </section>

      {setup !== null && <Setup key={setup.connectionId} connection={setup} readerRoleArn={readerRoleArn} />}
    </div>
  );
}
