/** The result of a Google Cloud estate: the shared page, with the words and the parts that are only for Google. */

import type { AppConfig } from "../config";
import { NO_ACCOUNT, WITH_COST, type GcpBill, type GcpCommitment, type GcpEstate, type GcpMove } from "../api/gcpEstate";
import { day, Sentences, StackTable, Warning } from "./AwsParts";
import { OTHER_WARNING, say, sayAll } from "./awsWords";
import { EstateResultsView, place, type EstateWords } from "./EstateResultsView";
import { grouped } from "./format";
import * as gcpWords from "./gcpWords";
import { money, Panel } from "./ResultsView";

export const PREVIEW = "The figures have not yet been checked against a real Google Cloud bill.";

const WORDS: EstateWords = {
  code: "gcp",
  cloud: "Google Cloud",
  // Not shown yet: gcpEstate.ts refuses an estimate at list prices until the service can make one.
  aListPrice: "a Google Cloud list price",
  estimate: (date) => `The Google Cloud side is Google's public list prices of ${date}. It is not what you pay.`,
  place: "project",
  storageKind: "buckets",
  members: "instances",
  data: [
    ["Disks", "disksGb", ["disks"]],
    ["Databases", "databasesGb", ["sql_instances", "alloydb", "spanner_instances", "storage_used"]],
    ["Buckets", "blobsGb", ["buckets", "storage_used"]],
  ],
  partOf: { alloydb_clusters: "alloydb", alloydb_instances: "alloydb" },
  named: ["sql_instances", "alloydb_clusters", "spanner_instances"],
  withCost: WITH_COST,
  split: "This is the total from above.",
  shareOf: "the cost of all items and of commitment fees that belong to none of them,",
  preview: PREVIEW,
  without: "After all lasting discounts. Without tax, and one-time credits are not taken off",
  hidden:
    "Google does not name projects that the person who ran the script may not see. If something is missing here, nothing marks it. Check that the numbers look right.",
  codes: {
    ...gcpWords,
    // Counted in the file, but no items of their own.
    KIND: {
      ...gcpWords.KIND,
      alloydb_instances: ["AlloyDB instance", "AlloyDB instances"],
      commitments: ["Commitment for machines or licences", "Commitments for machines or licences"],
    },
    COST_STATUS: { ...gcpWords.COST_STATUS, [NO_ACCOUNT]: "The script could not read which billing account pays for this project." },
  },
};

/** The states of a commitment that is not over. */
const STATE: Readonly<Record<string, string>> = {
  active: "Running",
  not_yet_active: "Has not started yet",
  creating: "Is being created",
};

const upperFirst = (text: string): string => text.charAt(0).toUpperCase() + text.slice(1);
const unsigned = (amount: string): string => amount.replace("-", "");

/** What is wrong with a bill that belongs to no project of the file. The list of projects cannot say it. */
const otherBillWarnings = ({ costStatus, warnings }: GcpBill): string[] =>
  [
    ...(WITH_COST.includes(costStatus) ? [] : [say(costStatus, gcpWords.COST_STATUS, gcpWords.OTHER_COST_STATUS)]),
    ...sayAll(warnings, gcpWords.WARNING, OTHER_WARNING),
  ].map((text) => `For a billing account that none of these projects uses now: ${text}`);

/** What the bill has besides the cost of the month. */
function Beside({ cost }: { readonly cost: GcpEstate["cost"] }) {
  const rows = cost.flatMap(({ currency, notInTotal }) =>
    notInTotal.map(({ code, amount }) => [upperFirst(say(code, gcpWords.BESIDE, gcpWords.OTHER_BESIDE)), money(amount, currency)]),
  );
  return rows.length === 0 ? null : (
    <Panel title="Also on the bill, but not in the cost above" wide>
      <StackTable
        label="Also on the bill, but not in the cost above"
        columns={[{ title: "What" }, { title: "Amount last month", num: true }]}
        rows={rows}
        short
      />
      <p className="muted">An amount below zero makes the bill smaller.</p>
    </Panel>
  );
}

function sizeOf({ vcpus, memoryGib, gpus, localSsdGib, licences }: GcpCommitment): string {
  const parts: ReadonlyArray<readonly [number, string]> = [
    [vcpus, vcpus === 1 ? "vCPU" : "vCPUs"],
    [memoryGib, "GiB of memory"],
    [gpus, gpus === 1 ? "GPU or TPU" : "GPUs or TPUs"],
    [localSsdGib, "GB of Local SSD"],
    [licences, licences === 1 ? "licence" : "licences"],
  ];
  return parts.flatMap(([amount, unit]) => (amount > 0 ? [`${grouped(amount)} ${unit}`] : [])).join(", ");
}

function term(months: number | null): string {
  if (months === null) return "Not known";
  if (months % 12 !== 0) return `${months} ${months === 1 ? "month" : "months"}`;
  return months === 12 ? "1 year" : `${months / 12} years`;
}

function Commitments({ rows, projects }: { readonly rows: readonly GcpCommitment[]; readonly projects: ReadonlyMap<string, string> }) {
  return (
    <StackTable
      label="Commitments that you still pay"
      columns={[{ title: "Commitment" }, { title: "For" }, { title: "Term" }, { title: "Ends on" }]}
      rows={rows.map((one) => {
        const [name, where] = place(one.id, projects);
        const size = sizeOf(one);
        return [
          <>
            <bdi className="resource-name">{name}</bdi>
            <span className="cell-detail">
              <bdi>{where ?? one.region}</bdi>
            </span>
          </>,
          <>
            {say(one.category, gcpWords.COMMITMENT, gcpWords.OTHER_COMMITMENT)}
            {size !== "" && <span className="cell-detail">{size}</span>}
          </>,
          term(one.months),
          <>
            {one.endsAt === null ? "Not known" : day(one.endsAt)}
            <span className="cell-detail">{say(one.state, STATE, "State not known")}</span>
            {one.autoRenew && <Warning>It is set to renew by itself then.</Warning>}
          </>,
        ];
      })}
      short
    />
  );
}

/** What limits the saving, right beside it. */
function KeepInMind({ estate, move }: { readonly estate: GcpEstate; readonly move: GcpMove }) {
  const { commitments, spendBasedCommitments, comparison, data } = move;
  const amounts = (code: string, below: boolean): string =>
    estate.cost
      .flatMap(({ currency, notInTotal }) =>
        notInTotal
          .filter((one) => one.code === code && one.amount.startsWith("-") === below)
          .map(({ amount }) => money(unsigned(amount), currency)),
      )
      .join(" and ");
  const credits = amounts("one_time_credits", true);
  const tax = amounts("tax", false);
  const left = move.itemsCount - comparison.items;
  const early = [...estate.subscriptions, ...estate.otherBills].some(({ warnings }) => warnings.includes("month_not_final"));
  const noDiscount = move.notCompared.some(({ reason }) => reason === "discount_not_final");
  const noCommitments = estate.subscriptions.filter(({ unread }) => unread.includes("commitments")).length;
  const points = [
    ...(left > 0
      ? [`${grouped(left)} of ${grouped(move.itemsCount)} items ${left === 1 ? "is" : "are"} not compared. The next part says why.`]
      : []),
    ...(early || noDiscount
      ? [`${gcpWords.WARNING.month_not_final ?? ""} Run the script again after the 5th of the month, and upload the new file${noDiscount ? ", to compare more servers" : ""}.`]
      : []),
    ...(credits !== "" ? [`One-time credits of ${credits} lowered your last bill. We did not take them off, because they end.`] : []),
    estate.month === null
      ? "Tax is not in the AWS prices."
      : `Tax${tax === "" ? "" : `, ${tax} on your last bill,`} is not in the cost of today and not in the AWS prices.`,
    `Google can charge for sending your data out${isZero(data.totalGb) ? "" : `, here up to ${grouped(data.totalGb)} GB`}. That is not in any figure here. Google waives it only for a customer who leaves Google Cloud, and only on request.`,
    ...(spendBasedCommitments ? [gcpWords.SPEND_BASED_COMMITMENTS] : []),
  ];
  return (
    <Panel title={comparison.savingOnDemand === null ? "What else to know" : "What the saving does not show"} wide>
      {commitments.length > 0 && (
        <>
          <p>
            <strong>
              You have {grouped(commitments.length)} {commitments.length === 1 ? "commitment" : "commitments"} for machines or licences.
            </strong>{" "}
            {comparison.savingOnDemand === null
              ? "Google bills a commitment until it ends, also after a move to AWS."
              : gcpWords.COMMITMENTS}
          </p>
          <Commitments rows={commitments} projects={new Map(estate.subscriptions.map(({ key, name }) => [key, name]))} />
        </>
      )}
      {noCommitments > 0 && (
        <Warning>
          The script could not read the running commitments of {grouped(noCommitments)} {noCommitments === 1 ? "project" : "projects"}.
          Google bills a commitment until it ends, so their fees can go on after a move.
        </Warning>
      )}
      {estate.subscriptions.some(({ unread }) => unread.length > 0) && (
        <Warning>
          The script could not read everything, so items can be missing on both sides. The list of projects below says what is
          missing.
        </Warning>
      )}
      <Sentences items={points} />
    </Panel>
  );
}

const isZero = (amount: string): boolean => /^0+\.00$/.test(amount);

/** What the file has no list of. */
function Counted({ rows }: { readonly rows: GcpMove["counted"] }) {
  return rows.length === 0 ? null : (
    <Panel title="Only named in the bill" wide>
      <p>{gcpWords.COUNTED}</p>
      <StackTable
        label="Only named in the bill"
        columns={[{ title: "Google Cloud service" }, { title: "Resources", num: true }]}
        rows={rows.map(({ service, count }) => [<bdi key="name">{service}</bdi>, grouped(count)])}
        short
      />
    </Panel>
  );
}

export function GcpResultsView({
  estate,
  ...props
}: {
  readonly config: AppConfig;
  readonly assessmentId: string;
  readonly estate: GcpEstate;
}) {
  const { move } = estate;
  // The shared page has one list of what is not analysed.
  const shown = move && {
    ...move,
    notAnalysed: [
      ...move.notAnalysed,
      ...move.otherCosts.map(({ currency, code, amount }) => ({
        currency,
        category: say(code, gcpWords.OTHER_COST, gcpWords.OTHER_OTHER_COST),
        amount,
      })),
    ],
  };
  return (
    <EstateResultsView
      {...props}
      estate={{ ...estate, move: shown }}
      words={WORDS}
      extras={{
        warnings: [...new Set([...estate.otherBills.flatMap(otherBillWarnings), ...(estate.otherProjects ? [gcpWords.OTHER_PROJECTS] : [])])],
        today: <Beside cost={estate.cost} />,
        saving: move && <KeepInMind estate={estate} move={move} />,
        outside: move && <Counted rows={move.counted} />,
      }}
    />
  );
}
