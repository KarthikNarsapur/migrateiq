/**
 * What "On-Prem to AWS" does, from the inventory to the migration plan. Static text: no data, no
 * request. Every statement describes the product as it is (docs/assessment-flow.md,
 * docs/sizing-rules.md, docs/reports.md); the limits come from the upload screen's own constants.
 */

import type { ReactNode } from "react";
import {
  ArrowRightIcon,
  CoinIcon,
  DownloadIcon,
  GaugeIcon,
  MigrateIcon,
  ReportIcon,
  ScaleIcon,
  ScanIcon,
  ServerIcon,
  SheetIcon,
  UploadIcon,
} from "../landing/icons";
import type { TrackedAssessment } from "../tracker/tracker";
import { RunningPanel } from "./RunningPanel";
import { CSV_LIMIT, MAX_SERVERS, XLSX_LIMIT } from "./UploadScreen";

interface Item {
  readonly title: string;
  readonly text: ReactNode;
  readonly icon: ReactNode;
}

/** `planned` says the same for the options that are not available yet (PlannedScreen.tsx). */
export interface PlanItem extends Item {
  readonly planned: string;
}

/** The CSV template's header row: the parser's CSV_COLUMNS (backend core/inventory.py). A test keeps them equal. */
export const CSV_COLUMNS = [
  "name",
  "os",
  "vcpu",
  "memory_gb",
  "storage_gb",
  "cpu_utilisation_pct",
  "memory_utilisation_pct",
  "environment",
] as const;

/** What `environment` may hold: the parser's _ENVIRONMENTS, tied to it by the same test. */
export const CSV_ENVIRONMENTS = [
  "prod",
  "production",
  "stage",
  "staging",
  "uat",
  "preprod",
  "pre-prod",
  "dev",
  "development",
  "test",
  "testing",
  "qa",
  "dr",
  "disaster recovery",
] as const;

export const STEPS: readonly PlanItem[] = [
  {
    title: "Upload your inventory",
    text: "Add the file, enter what these servers cost you per month today, and choose the AWS Region to price for.",
    planned: "You will add the inventory and enter what these servers cost you per month today.",
    icon: <UploadIcon />,
  },
  {
    title: "Malware scan",
    text: "The file is scanned first. Nothing reads it until the scan is clean. You can use other pages meanwhile, but keep this tab open until the scan is done.",
    planned: "The inventory will be scanned first. Nothing will read it until the scan is clean.",
    icon: <ScanIcon />,
  },
  {
    title: "Sizing and pricing",
    text: "Each server is matched to a current-generation EC2 instance type that covers its needs, where one fits, then priced with its EBS storage.",
    planned: "Each server will be matched to an EC2 instance type that covers its needs, where one fits, then priced with its storage.",
    icon: <GaugeIcon />,
  },
  {
    title: "Results and reports",
    text: "Review the plan in the browser, then download it as a PDF and a CSV. History lists your assessments from the last 7 days.",
    planned: "You will review the plan in the browser and download it.",
    icon: <DownloadIcon />,
  },
];

export const RESULTS: readonly PlanItem[] = [
  {
    title: "A target for each server",
    text: "An EC2 instance type where one fits, with a confidence level. Servers that cannot be sized are listed.",
    planned: "An EC2 instance type where one fits, with a confidence level. Servers that cannot be sized will be listed.",
    icon: <ServerIcon />,
  },
  {
    title: "The monthly cost on AWS",
    text: "On-Demand rates from the AWS Price List for the AWS Region you choose, per server and per AWS service.",
    planned: "What the servers will cost on AWS each month, per server and per AWS service.",
    icon: <CoinIcon />,
  },
  {
    title: "A comparison with today",
    text: "The monthly and annual difference between AWS and the current cost you enter.",
    planned: "The monthly and annual difference between AWS and the current cost you will enter.",
    icon: <ScaleIcon />,
  },
  {
    title: "The assumptions behind it",
    text: "What the estimate assumes, the licences that are not in the price, and the powered-off or suspended servers an RVTools export shows, which are left out of the total.",
    planned: "What the estimate will assume, and what will be left out of the price.",
    icon: <ReportIcon />,
  },
];

export function Items({ items }: { readonly items: readonly Item[] }) {
  return items.map((item) => (
    <li key={item.title}>
      <span className="lp-icon-tile">{item.icon}</span>
      <div>
        <h3>{item.title}</h3>
        <p>{item.text}</p>
      </div>
    </li>
  ));
}

export function Steps({ items }: { readonly items: readonly Item[] }) {
  return (
    <section className="start-steps overview-steps" aria-labelledby="steps-heading">
      <h2 id="steps-heading">From inventory to plan</h2>
      <ol>
        {items.map((step, index) => (
          <li key={step.title} className="lp-card">
            <span className="lp-icon-tile">{step.icon}</span>
            <div>
              <h3>
                {index + 1}. {step.title}
              </h3>
              <p>{step.text}</p>
            </div>
          </li>
        ))}
      </ol>
    </section>
  );
}

export function OverviewScreen({
  assessments,
  onStart,
}: {
  readonly assessments: readonly TrackedAssessment[];
  readonly onStart: () => void;
}) {
  return (
    <div className="start">
      <header className="start-hero">
        <h1>On-Prem to AWS</h1>
        <p>
          Turn your on-premises server inventory into an AWS migration plan: which EC2 instance type
          suits each server, what the estate would cost on AWS each month, and how that compares with
          what you pay today.
        </p>
        <button type="button" className="lp-btn lp-btn-lg btn-on-band" onClick={onStart}>
          Start a new assessment
          <ArrowRightIcon className="icon icon-sm" />
        </button>
      </header>

      <RunningPanel option="on-prem-to-aws" assessments={assessments} />

      <Steps items={STEPS} />

      <div className="overview-grid">
        <section className="lp-card" aria-labelledby="supply-heading">
          <h2 id="supply-heading">What you supply</h2>
          <ul className="side-list">
            <li>
              <span className="lp-icon-tile">
                <SheetIcon />
              </span>
              <div>
                <h3>A server inventory file</h3>
                <p>
                  An RVTools export of your VMware estate (.xlsx, up to {XLSX_LIMIT}), or a CSV with
                  one row per server (up to {CSV_LIMIT}). Up to {MAX_SERVERS.toLocaleString("en-US")}{" "}
                  servers in one file. A file with formulas or macros is rejected.
                </p>
              </div>
            </li>
            <li>
              <span className="lp-icon-tile">
                <CoinIcon />
              </span>
              <div>
                <h3>Your current monthly cost</h3>
                <p>One figure in US dollars for all the servers in the file.</p>
              </div>
            </li>
            <li>
              <span className="lp-icon-tile">
                <MigrateIcon />
              </span>
              <div>
                <h3>The AWS Region to price for</h3>
                <p>You choose it from a list. Prices, and the instance types on offer, differ between Regions.</p>
              </div>
            </li>
          </ul>
          <div className="overview-csv">
            <h3>Columns for a CSV</h3>
            <p>
              The RVTools vInfo tab saved as CSV is accepted with its own columns. If you write the CSV
              yourself, its header row needs all of these names:
            </p>
            <ul className="column-list">
              {CSV_COLUMNS.map((column) => (
                <li key={column}>
                  <code>{column}</code>
                </li>
              ))}
            </ul>
            <p>
              The two utilisation values can be left blank. With peak figures there, servers are
              right-sized to what they use plus headroom. Without them, and for every RVTools export,
              servers are sized on the vCPU and memory allocated to them.
            </p>
            <p>
              <code>environment</code> can be blank too. If you fill it in, use one of these, in any
              letter case: {CSV_ENVIRONMENTS.join(", ")}. Any other value makes the file invalid.
            </p>
          </div>
        </section>

        <section className="lp-card" aria-labelledby="get-heading">
          <h2 id="get-heading">What you get</h2>
          <ul className="side-list">
            <Items items={RESULTS} />
          </ul>
          <div className="overview-scope">
            <h3>What it does not do</h3>
            <p>
              MigrateIQ reads only the file you upload: it does not connect to your servers or to
              vCenter. The plan covers sizing and cost: it does not schedule or carry out the move.
            </p>
          </div>
        </section>
      </div>
    </div>
  );
}
