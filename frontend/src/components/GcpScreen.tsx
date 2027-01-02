/**
 * How to assess a Google Cloud estate: switch on the billing export, run the collector script, upload the
 * file it writes. What is said about the script must stay true of collector/migrateiq_collect_gcp.py and
 * docs/gcp-collector.md; a test ties the names, the commands, the roles and the limits to them.
 */

import { useCallback, useEffect, useRef, useState, type Dispatch, type FormEvent, type SetStateAction } from "react";
import { ArrowRightIcon, DownloadIcon } from "../landing/icons";
import { GCP_GUARD_MESSAGES } from "../messages";
import { isRegionCode } from "../regions";
import type { AssessmentTracker, TrackedAssessment } from "../tracker/tracker";
import { JSON_TYPE, SCRIPT_FILE_TYPES } from "../upload/guard";
import { ErrorNotice } from "./ErrorNotice";
import { FileField } from "./FileField";
import { PREVIEW } from "./GcpResultsView";
import { ESTATE_REGION, RegionField } from "./RegionField";
import { RunningPanel } from "./RunningPanel";
import { Command, Points, ScanNote, Step } from "./Steps";
import { useUpload } from "./useUpload";

/** Set by collector.plugin.ts: the address of the script on this site, and its SHA-256. */
declare const __GCP_COLLECTOR_URL__: string;
declare const __GCP_COLLECTOR_SHA256__: string;

const SCRIPT = "migrateiq_collect_gcp.py";
const RESULT = "migrateiq-gcp-inventory.json";
const RUN = `python3 -I ${SCRIPT} --label Production`;

/** What is filled in but not submitted. The App holds it, so it outlives a visit to another page. */
export interface GcpDraft {
  readonly file: File | null;
  /** "" while nothing is chosen. */
  readonly region: string;
}

export const EMPTY_GCP_DRAFT: GcpDraft = { file: null, region: "" };

type Problem = { readonly field: "region" | "file"; readonly text: string };

export function GcpScreen({
  tracker,
  assessments,
  draft: { file, region },
  onDraft,
  onUploaded,
}: {
  readonly tracker: AssessmentTracker;
  readonly assessments: readonly TrackedAssessment[];
  readonly draft: GcpDraft;
  readonly onDraft: Dispatch<SetStateAction<GcpDraft>>;
  readonly onUploaded: (assessmentId: string) => void;
}) {
  const [problem, setProblem] = useState<Problem | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const regionSelect = useRef<HTMLSelectElement>(null);
  const clearDraft = useCallback(() => onDraft(EMPTY_GCP_DRAFT), [onDraft]);
  const { busy, status, error, clearError, uploading, upload } = useUpload(tracker, clearDraft, onUploaded);

  // After a refused submit, go to the field to correct (once it is enabled again).
  useEffect(() => {
    if (problem !== null && !busy) (problem.field === "file" ? fileInput : regionSelect).current?.focus();
  }, [problem, busy]);

  const setFileProblem = (text: string | null): void => setProblem(text === null ? null : { field: "file", text });
  const problemOf = (field: Problem["field"]): string | null => (problem?.field === field ? problem.text : null);

  async function submit(event: FormEvent<HTMLFormElement>): Promise<void> {
    event.preventDefault();
    setProblem(null);
    clearError();
    if (!isRegionCode(region)) {
      setProblem({ field: "region", text: ESTATE_REGION.problem });
      return;
    }
    if (file === null) {
      setFileProblem("Choose a file to upload.");
      return;
    }
    const failure = await upload(file, SCRIPT_FILE_TYPES, "gcp-to-aws", { targetRegion: region });
    if (failure !== null) setFileProblem(GCP_GUARD_MESSAGES[failure]);
  }

  return (
    <div className="start">
      <header className="start-hero">
        <h1>GCP to AWS</h1>
        <p className="planned-badge">Preview</p>
        <p>
          See what your Google Cloud projects cost, which AWS services can replace what is in them, and what
          those would cost. You run our read-only script in Google Cloud, then upload the file it writes. {PREVIEW}
        </p>
      </header>

      <RunningPanel option="gcp-to-aws" assessments={assessments} except={uploading} />

      <div className="start-grid">
        <section className="lp-card start-form" aria-labelledby="steps-heading">
          <h2 id="steps-heading">New assessment</h2>
          <ol className="aws-steps">
            <Step number={1} title="Switch on the detailed billing export">
              <p>
                <strong>Do this first.</strong> Google shows what each server and disk costs only in this export. Without it
                the script still works, and you see sizes and AWS prices, but <strong>no saving</strong>.
              </p>
              <ol className="sentences">
                <li>
                  In the Google Cloud console, open <strong>BigQuery</strong> and choose a project that uses the same billing
                  account. Choose <strong>Create dataset</strong> there. As the data location, select the multi-region{" "}
                  <strong>EU</strong> or <strong>US</strong>.
                </li>
                <li>
                  Open <strong>Billing</strong>, then <strong>Billing export</strong>. On the tab{" "}
                  <strong>BigQuery export</strong>, switch on <strong>Detailed usage cost</strong> with that project and
                  dataset, and choose <strong>Save</strong>.
                </li>
                <li>
                  Wait until Google has filled in the month before. That can take up to five days. Then go on here.
                </li>
              </ol>
              <p>
                <strong>Only with EU or US</strong> does Google fill in the month before. In a single region, such as Mumbai,
                the export starts on the day you switch it on, and you have to wait for a full calendar month. You cannot
                change the location later.
              </p>
              <details className="more">
                <summary>Who can switch it on, and what it costs</summary>
                <ul className="sentences">
                  <li>
                    The person needs <strong>Billing Account Costs Manager</strong> or{" "}
                    <strong>Billing Account Administrator</strong> on the billing account, and <strong>BigQuery User</strong>{" "}
                    on the project with the dataset. To create the dataset, that role is enough.
                  </li>
                  <li>Google charges its normal BigQuery price for keeping the exported data.</li>
                  <li>If the export is on already, check that it is the detailed one. The standard export has no cost of single servers.</li>
                </ul>
              </details>
            </Step>

            <Step number={2} title="Check your roles">
              <p>
                You need these roles on each project, or on the folder or organisation above it. They can read, and change
                nothing:
              </p>
              <ul className="sentences">
                <li>
                  <strong>Browser</strong>, for the list of projects
                </li>
                <li>
                  <strong>Compute Viewer</strong>, for servers, disks and commitments
                </li>
                <li>
                  <strong>Cloud SQL Viewer</strong>, <strong>AlloyDB Viewer</strong> and{" "}
                  <strong>Cloud Spanner Viewer</strong>, for databases
                </li>
                <li>
                  <strong>Storage Bucket Viewer</strong>, for the list of buckets, not what is in them
                </li>
                <li>
                  <strong>Monitoring Viewer</strong>, for CPU, memory and storage in use
                </li>
              </ul>
              <p>
                For the bill, you also need <strong>BigQuery Data Viewer</strong> on the dataset with the export, and{" "}
                <strong>BigQuery Job User</strong> on the project of that dataset or on one of the first projects that the script lists.
              </p>
              <details className="more">
                <summary>If you may see only the table with the bill</summary>
                <p>
                  With that role on the table alone, the script cannot find the table. Ask for its full name, and give it in the
                  command of step 4:
                </p>
                <Command label="the command with the table" text={`${RUN} --billing-table PROJECT.DATASET.TABLE`} />
              </details>
              <details className="more">
                <summary>What can still be missing</summary>
                <ul className="sentences">
                  <li>
                    <strong>Projects that you may not see.</strong> Google does not say that they are missing. Compare the
                    numbers at the end of the run with what you expect.
                  </li>
                  <li>
                    <strong>Memory use.</strong> Google has it only for servers with its Ops Agent and for E2 servers. All
                    others keep the memory size that they have today.
                  </li>
                </ul>
              </details>
            </Step>

            <Step number={3} title="Download the script">
              <p>One Python file that you can read before you run it.</p>
              <a className="lp-btn btn-secondary" href={__GCP_COLLECTOR_URL__} download={SCRIPT}>
                <DownloadIcon className="icon icon-sm" />
                Download the script
              </a>
            </Step>

            <Step number={4} title="Run it in Google Cloud Shell">
              <p>
                In the Google Cloud console, choose <strong>Activate Cloud Shell</strong>. It is a terminal in your browser.
                Choose <strong>More &gt; Upload</strong> there and select the script. Then paste this command and press
                Enter:
              </p>
              <Command label="the command" text={RUN} />
              <p>
                <strong>Production</strong> is the name of this estate in your results. You can change it. If Cloud Shell
                asks, choose <strong>Authorize</strong>. The script lists the projects that it will read, and starts when you
                answer <strong>y</strong>.
              </p>
              <details className="more">
                <summary>Read only some projects</summary>
                <p>
                  Without more, the script reads every active project that you can see and that has billing. To choose, name
                  them, or give the number of a folder or of an organisation:
                </p>
                <Command label="the command for some projects" text={`${RUN} --project shop-prod --project shop-test`} />
                <Command label="the command for a folder" text={`${RUN} --folder 123`} />
                <Command label="the command for an organisation" text={`${RUN} --organization 123`} />
                <p>
                  One file can have at most 500 projects and 5,000 servers. Each run writes a file with the same name in the
                  same folder, so download the first one before.
                </p>
              </details>
              <details className="more">
                <summary>Check that the script is ours (optional)</summary>
                <p>Before you run it, run this in Cloud Shell:</p>
                <Command label="the check" text={`sha256sum ${SCRIPT}`} />
                <p>The answer must start with this checksum (SHA-256):</p>
                <Command label="the checksum" text={__GCP_COLLECTOR_SHA256__} />
                <p>If it is different, do not run the script. Reload this page and download it again.</p>
              </details>
            </Step>

            <Step number={5} title="Download the result">
              <p>When the script has finished, run this in Cloud Shell:</p>
              <Command label="the download command" text={`cloudshell download ${RESULT}`} />
              <p>It is a text file. You can open it and read it before you upload it.</p>
            </Step>

            <Step number={6} title="Upload it here">
              <form onSubmit={(event) => void submit(event)} noValidate>
                <RegionField
                  id="gcp-region"
                  label={ESTATE_REGION.label}
                  hint={ESTATE_REGION.hint}
                  value={region}
                  problem={problemOf("region")}
                  disabled={busy}
                  selectRef={regionSelect}
                  onChange={(next) => {
                    onDraft((draft) => ({ ...draft, region: next }));
                    setProblem(null);
                  }}
                />
                <FileField
                  label="Inventory file"
                  hint={`${RESULT}, up to 20 MiB.`}
                  accept={`.json,${JSON_TYPE}`}
                  file={file}
                  problem={problemOf("file")}
                  disabled={busy}
                  inputRef={fileInput}
                  onChoose={(next) => {
                    onDraft((draft) => ({ ...draft, file: next }));
                    setProblem(null);
                  }}
                  onProblem={setFileProblem}
                />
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
                {error !== null && <ErrorNotice error={error} context="gcp" />}
              </form>
            </Step>
          </ol>
        </section>

        <div className="start-side">
          <section className="lp-card" aria-labelledby="safe-heading">
            <h2 id="safe-heading">Before you run it</h2>
            <Points
              items={[
                <>
                  <strong>It only reads.</strong> It changes no resource and no setting in your projects, and switches no
                  service on.
                </>,
                <>
                  <strong>It sends nothing</strong> to us or anyone else, only its questions to Google. It writes one file, and
                  you decide whether to upload it.
                </>,
                <>
                  <strong>Reading the bill runs a query</strong> for each billing account. You will see it in your query history in
                  BigQuery. It is normally within the 1 TiB that Google lets you read free of charge each month. The script shows
                  first how much it will read.
                </>,
                <>
                  <strong>The cost of a query has a limit.</strong> It reads at most 100 GiB for each billing account. Above the
                  free amount, that costs at most 0.61 USD (US price, December 2026). If it needs more than 1 TiB in one run, it
                  asks you first.
                </>,
                <>
                  <strong>If the export is larger than 100 GiB,</strong> it reads only what Google loaded since one month before
                  the month of the bill, and a few costs can be missing. If that is still too much, it does not read the bill,
                  and says so.
                </>,
                <>
                  <strong>Run it from day 6 of a month.</strong> The costs are those of the last full month, and Google can still
                  change them in the first days.
                </>,
                <>
                  <strong>Keep Cloud Shell awake.</strong> It closes after 40 minutes without a key press, also while the script
                  is running, and after 12 hours in any case. Press Enter now and then. Do not use the ephemeral mode: its
                  files are lost when it closes.
                </>,
                <>
                  <strong>If it is cut off, run the same command again.</strong> For 24 hours, but not
                  past the end of the month, it reads only what is missing.
                </>,
                <>
                  <strong>Got more rights since the last run?</strong> Delete the folder{" "}
                  <code>.migrateiq-gcp-collector-cache</code> first. Otherwise the short lists from before are used again.
                </>,
                <>
                  <strong>Google usually charges nothing for the figures.</strong> The first 1,000,000 series of a month are
                  free for each billing account, then 1,000,000 cost 0.50 USD (December 2026). For 5,000 servers, one run reads
                  at most about 35,000.
                </>,
              ]}
            />
          </section>
          <section className="lp-card" aria-labelledby="reads-heading">
            <h2 id="reads-heading">What it reads</h2>
            <Points
              items={[
                "The names of your projects, and which of them share a billing account",
                "Which servers belong to Google Kubernetes Engine",
                "Servers, disks, Cloud SQL, AlloyDB and Spanner instances, buckets, commitments and sole-tenant nodes: names, regions, sizes, states and licences",
                "CPU and memory use of the last 14 days, and how much databases and buckets store",
                "Last month's cost from the billing export, by service, price item and resource, with credits and tax. In a very large bill, the smallest costs are added up without their resource",
              ]}
            />
            <h3>What it never reads</h3>
            <p>
              What is in a bucket or a database, metadata, startup scripts, labels, tags, descriptions, IP addresses, service
              accounts and passwords.
            </p>
            <h3>What stays in names</h3>
            <p>
              Project IDs and numbers, billing account IDs and e-mail addresses are replaced, also inside other names. All else
              in a name stays as you typed it: the names of projects, servers, disks, databases and buckets. The ID of a project
              that you cannot see, or the number of an organisation or folder that you did not name, stays if someone used it in a name.
            </p>
            <ScanNote />
          </section>
        </div>
      </div>
    </div>
  );
}
