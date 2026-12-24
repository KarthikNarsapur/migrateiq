/**
 * How to assess an existing AWS account: run the collector script, upload the file it writes. What is
 * said about the script must stay true of collector/migrateiq_collect.py and docs/aws-collector.md; a
 * test ties the names, the command and the limits to the script.
 */

import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type Dispatch,
  type FormEvent,
  type ReactNode,
  type SetStateAction,
} from "react";
import READ_ACTIONS from "../connect/readActions.json";
import { AlertIcon, ArrowRightIcon, CheckIcon, DownloadIcon, ScanIcon } from "../landing/icons";
import { AWS_GUARD_MESSAGES } from "../messages";
import { RouteLink } from "../shell/RouteLink";
import type { AssessmentTracker, TrackedAssessment } from "../tracker/tracker";
import { AWS_INVENTORY_TYPES, JSON_TYPE } from "../upload/guard";
import { ErrorNotice } from "./ErrorNotice";
import { FileField } from "./FileField";
import { MoveFields, NO_MOVE, readMove, type MoveDraft, type MoveProblem } from "./MoveFields";
import { RunningPanel } from "./RunningPanel";
import { Command, Step } from "./Steps";
import { useUpload } from "./useUpload";

/** Set by collector.plugin.ts: the address of the script on this site, and its SHA-256. */
declare const __COLLECTOR_URL__: string;
declare const __COLLECTOR_SHA256__: string;

const SCRIPT = "migrateiq_collect.py";
const RESULT = "migrateiq-aws-inventory.json";

function Points({ items }: { readonly items: readonly ReactNode[] }) {
  return (
    <ul className="check-list">
      {items.map((item, index) => (
        <li key={index}>
          <CheckIcon className="icon icon-sm" />
          <span>{item}</span>
        </li>
      ))}
    </ul>
  );
}

/** What is filled in but not submitted. The App holds it, so it outlives a visit to another page. */
export interface AwsDraft {
  readonly file: File | null;
  readonly move: MoveDraft;
}

export const EMPTY_AWS_DRAFT: AwsDraft = { file: null, move: NO_MOVE };

export function AwsScreen({
  canConnect,
  tracker,
  assessments,
  draft: { file, move },
  onDraft,
  onUploaded,
}: {
  /** Whether an account can be connected instead. */
  readonly canConnect: boolean;
  readonly tracker: AssessmentTracker;
  readonly assessments: readonly TrackedAssessment[];
  readonly draft: AwsDraft;
  readonly onDraft: Dispatch<SetStateAction<AwsDraft>>;
  readonly onUploaded: (assessmentId: string) => void;
}) {
  const [problem, setProblem] = useState<string | null>(null);
  const [moveProblem, setMoveProblem] = useState<MoveProblem | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const clearDraft = useCallback(() => onDraft(EMPTY_AWS_DRAFT), [onDraft]);
  const { busy, status, error, clearError, uploading, upload } = useUpload(tracker, clearDraft, onUploaded);

  // After a refused submit, go to the field to correct (once it is enabled again).
  useEffect(() => {
    if (problem !== null && !busy) fileInput.current?.focus();
  }, [problem, busy]);

  async function submit(event: FormEvent<HTMLFormElement>): Promise<void> {
    event.preventDefault();
    setProblem(null);
    setMoveProblem(null);
    clearError();
    if (file === null) {
      setProblem("Choose a file to upload.");
      return;
    }
    const input = readMove(move);
    if (typeof input === "object" && "field" in input) {
      setMoveProblem(input);
      return;
    }
    const failure = await upload(file, AWS_INVENTORY_TYPES, "aws-to-aws", input);
    if (failure !== null) setProblem(AWS_GUARD_MESSAGES[failure]);
  }

  return (
    <div className="start">
      <header className="start-hero">
        <h1>AWS to AWS</h1>
        <p>
          See what is in your AWS account, what it costs, how to pay less, and what a move to another
          Region or account would cost. You run our read-only script in your account, then upload the
          file it writes.
        </p>
      </header>

      <RunningPanel option="aws-to-aws" assessments={assessments} except={uploading} />

      <div className="start-grid">
        <section className="lp-card start-form" aria-labelledby="steps-heading">
          <h2 id="steps-heading">New assessment</h2>
          <ol className="aws-steps">
            <Step number={1} title="Download the script">
              <p>One Python file that you can read before you run it.</p>
              <a className="lp-btn btn-secondary" href={__COLLECTOR_URL__} download={SCRIPT}>
                <DownloadIcon className="icon icon-sm" />
                Download {SCRIPT}
              </a>
            </Step>

            <Step number={2} title="Open AWS CloudShell">
              <p>
                Sign in to the AWS console with the account you want to assess. Choose the CloudShell
                icon in the bar at the top, or search for CloudShell. It is a terminal in your browser.
              </p>
              <details className="more">
                <summary>If you are not an administrator</summary>
                <p>
                  Ask yours for access to CloudShell and for these read permissions, on all resources
                  (<code>*</code>):
                </p>
                <ul className="column-list">
                  {READ_ACTIONS.map((action) => (
                    <li key={action}>
                      <code>{action}</code>
                    </li>
                  ))}
                </ul>
                <p>
                  To see costs, the account&rsquo;s root user must also have turned on{" "}
                  <strong>IAM user and role access to Billing information</strong>. What the script may
                  not read is left out, and your results say so.
                </p>
              </details>
            </Step>

            <Step number={3} title="Upload the script there and run it">
              <p>
                In CloudShell, choose <strong>Actions &gt; Upload file</strong> and select the script.
                Then paste this command and press Enter:
              </p>
              <Command label="the command" text={`python3 ${SCRIPT} --label Production`} />
              <p>
                <strong>Production</strong> is the name of this account in your results. You can change
                it. The script shows the most that AWS can charge, and starts when you answer{" "}
                <strong>y</strong>.
              </p>
              <details className="more">
                <summary>Check that the script is ours (optional)</summary>
                <p>Before you run it, run this in CloudShell:</p>
                <Command label="the check" text={`sha256sum ${SCRIPT}`} />
                <p>The answer must start with this checksum (SHA-256):</p>
                <Command label="the checksum" text={__COLLECTOR_SHA256__} />
                <p>
                  If it is different, do not run the script. Reload this page and download it again.
                </p>
              </details>
            </Step>

            <Step number={4} title="Download the result">
              <p>
                When the script has finished, choose <strong>Actions &gt; Download file</strong> and
                enter this name:
              </p>
              <Command label="the file name" text={RESULT} />
              <p>It is a text file. You can open it and read it before you upload it.</p>
            </Step>

            <Step number={5} title="Upload it here">
              <form onSubmit={(event) => void submit(event)} noValidate>
                <FileField
                  label="Inventory file"
                  hint={`${RESULT}, up to 10 MiB.`}
                  accept={`.json,${JSON_TYPE}`}
                  file={file}
                  problem={problem}
                  disabled={busy}
                  inputRef={fileInput}
                  onChoose={(next) => {
                    onDraft((draft) => ({ ...draft, file: next }));
                    setProblem(null);
                  }}
                  onProblem={setProblem}
                />
                {file !== null && (
                  <MoveFields
                    id="move"
                    draft={move}
                    problem={moveProblem}
                    disabled={busy}
                    onChange={(next) => {
                      onDraft((draft) => ({ ...draft, move: next }));
                      setMoveProblem(null);
                    }}
                  />
                )}
                <div className="form-submit">
                  <button type="submit" className="lp-btn lp-btn-primary lp-btn-lg" disabled={busy}>
                    {busy && <span className="spinner" aria-hidden="true" />}
                    Upload and assess
                    {!busy && <ArrowRightIcon className="icon icon-sm" />}
                  </button>
                  <p className="form-status" role="status">
                    {status}
                  </p>
                </div>
                {error !== null && <ErrorNotice error={error} context="aws" />}
              </form>
            </Step>
          </ol>
        </section>

        <div className="start-side">
          {canConnect && (
            <section className="lp-card" aria-labelledby="connect-heading">
              <h2 id="connect-heading">Without a script</h2>
              <p>Create a read-only role in your AWS account, and MigrateIQ can read the account itself.</p>
              <div className="actions connect-link">
                <RouteLink to={{ name: "aws-connect" }} className="lp-btn btn-secondary">
                  Connect an AWS account
                  <ArrowRightIcon className="icon icon-sm" />
                </RouteLink>
              </div>
            </section>
          )}
          <section className="lp-card" aria-labelledby="safe-heading">
            <h2 id="safe-heading">Before you run it</h2>
            <Points
              items={[
                <>
                  <strong>It only reads.</strong> It changes nothing in your account.
                </>,
                <>
                  <strong>It sends nothing</strong> to us or anyone else. It writes one file, and you
                  decide whether to upload it.
                </>,
                <>
                  <strong>AWS charges about 1.00 USD at most per run</strong>, and usually a few cents, for
                  reading costs and CPU use.
                </>,
                <>
                  <strong>It can take several minutes.</strong> It reads every Region, and some are
                  slow. If CloudShell closes, run the same command again: Regions that are finished are not read again.
                </>,
                <>
                  <strong>One account per run.</strong> AWS GovCloud and AWS China are not supported.
                </>,
              ]}
            />
          </section>
          <section className="lp-card" aria-labelledby="reads-heading">
            <h2 id="reads-heading">What it reads</h2>
            <Points
              items={[
                "Servers, disks, databases, S3 buckets, Savings Plans and Reserved Instances: names, types and sizes",
                "Load balancers, NAT gateways, Elastic IP addresses, snapshots and file systems (EFS): what they are and how large, never the IP address",
                "CPU use, memory use and network traffic of the last 14 days, where AWS has them",
                "Last month's cost, by service and Region",
              ]}
            />
            <h3>What it does not read</h3>
            <p>
              Passwords, the contents of files or databases, environment variables, or server
              start-up scripts (user data). IP addresses and tags other than Name are not written to the
              file, and account IDs are replaced. DocumentDB and Neptune appear in the costs only.
            </p>
            <p className="scan-note">
              <ScanIcon className="icon icon-sm" />
              Your file is scanned for malware before it is read. The uploaded file is not kept: it is
              usually gone within 2 days after the assessment has ended, and otherwise within about 9 days
              after the upload.
            </p>
          </section>
          <section className="lp-card" aria-labelledby="explorer-heading">
            <h2 id="explorer-heading">Never opened Cost Explorer?</h2>
            <p>
              You can still run the script now. The list of servers, disks, databases and buckets works,
              but without your real cost. To add it, open Cost Explorer once in the AWS console, give AWS
              a few days to prepare the data, and run the script again.
            </p>
            <p className="scan-note">
              <AlertIcon className="icon icon-sm" />
              Your sign-in also needs permission to see costs. If it has none, the rest still works.
            </p>
          </section>
        </div>
      </div>
    </div>
  );
}
