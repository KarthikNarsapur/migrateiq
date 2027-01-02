/**
 * How to assess an Azure estate: run the collector script, upload the file it writes. What is said about
 * the script must stay true of collector/migrateiq_collect_azure.py and docs/azure-collector.md; a test
 * ties the names, the commands and the limits to them.
 */

import { useCallback, useEffect, useRef, useState, type Dispatch, type FormEvent, type SetStateAction } from "react";
import { ArrowRightIcon, DownloadIcon } from "../landing/icons";
import { AZURE_GUARD_MESSAGES } from "../messages";
import { isRegionCode } from "../regions";
import type { AssessmentTracker, TrackedAssessment } from "../tracker/tracker";
import { JSON_TYPE, SCRIPT_FILE_TYPES } from "../upload/guard";
import { PREVIEW } from "./AzureResultsView";
import { ErrorNotice } from "./ErrorNotice";
import { FileField } from "./FileField";
import { ESTATE_REGION, RegionField } from "./RegionField";
import { RunningPanel } from "./RunningPanel";
import { Command, ConnectCard, Points, ScanNote, Step } from "./Steps";
import { useUpload } from "./useUpload";

/** Set by collector.plugin.ts: the address of the script on this site, and its SHA-256. */
declare const __AZURE_COLLECTOR_URL__: string;
declare const __AZURE_COLLECTOR_SHA256__: string;

const SCRIPT = "migrateiq_collect_azure.py";
const RESULT = "migrateiq-azure-inventory.json";
const RUN = `python3 -I ${SCRIPT} --label Production`;

/** What is filled in but not submitted. The App holds it, so it outlives a visit to another page. */
export interface AzureDraft {
  readonly file: File | null;
  /** "" while nothing is chosen. */
  readonly region: string;
}

export const EMPTY_AZURE_DRAFT: AzureDraft = { file: null, region: "" };

type Problem = { readonly field: "region" | "file"; readonly text: string };

export function AzureScreen({
  canConnect,
  tracker,
  assessments,
  draft: { file, region },
  onDraft,
  onUploaded,
}: {
  /** Whether the subscriptions can be connected instead. */
  readonly canConnect: boolean;
  readonly tracker: AssessmentTracker;
  readonly assessments: readonly TrackedAssessment[];
  readonly draft: AzureDraft;
  readonly onDraft: Dispatch<SetStateAction<AzureDraft>>;
  readonly onUploaded: (assessmentId: string) => void;
}) {
  const [problem, setProblem] = useState<Problem | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const regionSelect = useRef<HTMLSelectElement>(null);
  const clearDraft = useCallback(() => onDraft(EMPTY_AZURE_DRAFT), [onDraft]);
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
    const failure = await upload(file, SCRIPT_FILE_TYPES, "azure-to-aws", { targetRegion: region });
    if (failure !== null) setFileProblem(AZURE_GUARD_MESSAGES[failure]);
  }

  return (
    <div className="start">
      <header className="start-hero">
        <h1>Azure to AWS</h1>
        <p className="planned-badge">Preview</p>
        <p>
          See what your Azure subscriptions cost, which AWS services can replace what is in them, and what
          those would cost. You run our read-only script in Azure, then upload the file it writes. {PREVIEW}
        </p>
      </header>

      <RunningPanel option="azure-to-aws" assessments={assessments} except={uploading} />

      <div className="start-grid">
        <section className="lp-card start-form" aria-labelledby="steps-heading">
          <h2 id="steps-heading">New assessment</h2>
          <ol className="aws-steps">
            <Step number={1} title="Download the script">
              <p>One Python file that you can read before you run it.</p>
              <a className="lp-btn btn-secondary" href={__AZURE_COLLECTOR_URL__} download={SCRIPT}>
                <DownloadIcon className="icon icon-sm" />
                Download the script
              </a>
            </Step>

            <Step number={2} title="Open Azure Cloud Shell">
              <p>
                Sign in to the Azure portal, open <strong>Cloud Shell</strong> and choose{" "}
                <strong>Bash</strong>. It is a terminal in your browser.
              </p>
              <p>
                You need the role <strong>Reader</strong> on each subscription. It is enough for resources,
                metrics and costs.
              </p>
              <details className="more">
                <summary>What can still be missing</summary>
                <ul className="sentences">
                  <li>
                    <strong>Costs.</strong> With an Enterprise Agreement, an administrator can switch off that
                    readers see them (<strong>AO view charges</strong>). With a Microsoft Customer Agreement or
                    a partner there are similar settings. Without costs, the comparison is an estimate from
                    Microsoft's public list prices.
                  </li>
                  <li>
                    <strong>Reservations and savings plans.</strong> With pay-as-you-go, Azure does not give
                    their cost. If you use them, the total is too low.
                  </li>
                  <li>
                    <strong>Resources that you may not see.</strong> Azure does not say that they are missing.
                    Compare the numbers at the end of the run with what you expect.
                  </li>
                </ul>
              </details>
            </Step>

            <Step number={3} title="Upload the script there and run it">
              <p>
                In Cloud Shell, choose <strong>Manage files &gt; Upload</strong> and select the script. Then
                paste this command and press Enter:
              </p>
              <Command label="the command" text={RUN} />
              <p>
                <strong>Production</strong> is the name of this estate in your results. You can change it. The
                script lists the subscriptions that it will read, and starts when you answer{" "}
                <strong>y</strong>.
              </p>
              <details className="more">
                <summary>Read only some subscriptions, or those of another tenant</summary>
                <p>
                  Without more, the script reads every enabled subscription that you can see. To choose, name
                  them, or give their IDs:
                </p>
                <Command label="the command for some subscriptions" text={`${RUN} --subscription "Shop" --subscription "Shop test"`} />
                <p>
                  Only the tenant that you are signed in to is read. For another one, run{" "}
                  <code>az login --tenant</code> with its name, and then the script again. Each run
                  writes a file with the same name in the same folder, so download the first one before.
                </p>
              </details>
              <details className="more">
                <summary>Check that the script is ours (optional)</summary>
                <p>Before you run it, run this in Cloud Shell:</p>
                <Command label="the check" text={`sha256sum ${SCRIPT}`} />
                <p>The answer must start with this checksum (SHA-256):</p>
                <Command label="the checksum" text={__AZURE_COLLECTOR_SHA256__} />
                <p>If it is different, do not run the script. Reload this page and download it again.</p>
              </details>
            </Step>

            <Step number={4} title="Download the result at once">
              <p>
                When the script has finished, choose <strong>Manage files &gt; Download</strong> and enter this
                name, or the full path that the script shows:
              </p>
              <Command label="the file name" text={RESULT} />
              <p>
                Cloud Shell can delete the file when it closes. It is a text file. You can open it and read it
                before you upload it.
              </p>
            </Step>

            <Step number={5} title="Upload it here">
              <form onSubmit={(event) => void submit(event)} noValidate>
                <RegionField
                  id="azure-region"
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
                {error !== null && <ErrorNotice error={error} context="azure" />}
              </form>
            </Step>
          </ol>
        </section>

        <div className="start-side">
          {canConnect && (
            <ConnectCard to={{ name: "azure-connect" }} link="Connect Azure">
              Give MigrateIQ a read-only role in your Azure subscriptions, and it can read them itself.
            </ConnectCard>
          )}
          <section className="lp-card" aria-labelledby="safe-heading">
            <h2 id="safe-heading">Before you run it</h2>
            <Points
              items={[
                <>
                  <strong>It only reads.</strong> It changes nothing in your subscriptions.
                </>,
                <>
                  <strong>It sends nothing</strong> to us or anyone else, only its questions to Azure. It writes
                  one file, and you decide whether to upload it.
                </>,
                <>
                  <strong>Run it from day 6 of a month.</strong> The costs are those of the month before, and
                  Microsoft can change them until day 5.
                </>,
                <>
                  <strong>Keep Cloud Shell awake.</strong> It closes after 20 minutes without a key press, also
                  while the script is running. Press Enter now and then. For 100 subscriptions and 5,000 servers,
                  expect about a quarter of an hour.
                </>,
                <>
                  <strong>If it is cut off, run the same command again.</strong> For 24 hours, but not beyond the
                  end of the month, it reads only what is missing. A session without storage (ephemeral) loses
                  its files, so choose one with a storage account for many subscriptions.
                </>,
                <>
                  <strong>Got more rights since the last run?</strong> Delete the folder{" "}
                  <code>.migrateiq-azure-collector-cache</code> first. Otherwise the short lists from before are used
                  again.
                </>,
                <>
                  <strong>Microsoft usually charges nothing for it.</strong> The first 1,000,000 requests for
                  metrics in a month are free, and 1,000 more cost 0.01 USD (December 2026). The script sends one
                  or two for each running server and one for each storage account. A Cloud Shell session with
                  storage uses a storage account of yours, at its normal price.
                </>,
                <>Azure Government, Azure in China and other special clouds are not supported.</>,
              ]}
            />
          </section>
          <section className="lp-card" aria-labelledby="reads-heading">
            <h2 id="reads-heading">What it reads</h2>
            <Points
              items={[
                "The names of your subscriptions",
                "Servers, scale sets, managed disks, Azure SQL, PostgreSQL and MySQL databases, and storage accounts: names, sizes, states and licences",
                "CPU and memory use of running servers in the last 14 days, and the size of blobs in each tier",
                "Last month's cost, by service, region, kind of charge and resource. Support plans, tax and credits are not included",
              ]}
            />
            <h3>What it does not read</h3>
            <p>
              It does not ask for tags, IP addresses, administrator names, user data, custom data, keys,
              connection strings or settings of extensions. Subscription IDs and other GUIDs with dashes are
              replaced. Other names are written as you typed them.
            </p>
            <ScanNote />
          </section>
        </div>
      </div>
    </div>
  );
}
