/** How to pay less for what is in an AWS account. Every name comes from the customer's file. */

import { useState } from "react";
import type { AwsAccount, AwsCost } from "../api/awsAccount";
import type { Savings, Suggestion } from "../api/awsAdvice";
import { Cut, counted, day, regionList, RegionCell, Sentences, StackTable, Tile, TileNote, usd, Warning } from "./AwsParts";
import {
  CHECK_ENGINE,
  CONFIDENCE,
  databaseText,
  KIND,
  KIND_REASON,
  LIMIT,
  NO_PLAN,
  OTHER_KIND,
  OTHER_REASON,
  OTHER_UNMATCHED,
  OTHER_WARNING,
  SAVINGS_UNAVAILABLE,
  say,
  sayAll,
  SKIPPED,
  SUGGESTION_NOTE,
  UNMATCHED,
} from "./awsWords";
import { grouped, shareOf } from "./format";
import { Notice } from "./Notice";
import { Panel } from "./ResultsView";

const NEW_TYPE: ReadonlySet<string> = new Set(["smaller_size", "newer_generation", "graviton"]);

const COLUMNS = [
  { title: "Resource" },
  { title: "Change" },
  { title: "Today", num: true },
  { title: "After", num: true },
  { title: "Saving", num: true },
  { title: "Why, and what to check" },
  { title: "Confidence" },
];

function Resource({ resource: { kind, region, id, name } }: { readonly resource: Suggestion["resource"] }) {
  if (kind === "account") return <>Whole account</>;
  return (
    <>
      <bdi className="resource-name">{name ?? (id === null ? counted(1, kind) : kind === "database_class" ? databaseText(id) : id)}</bdi>
      <span className="cell-detail">
        {name !== null && id !== null && (
          <>
            <bdi>{id}</bdi>
            <br />
          </>
        )}
        {region}
      </span>
    </>
  );
}

/** The measured use behind a new type. */
function useText({ cpuP95, cpuMaximum, memoryMaximum }: Suggestion): string | null {
  const parts = [
    cpuP95 !== null && `CPU peak ${cpuP95.toFixed(1)}%`,
    cpuMaximum !== null && `highest CPU ${cpuMaximum.toFixed(1)}%`,
    memoryMaximum !== null && `highest memory ${memoryMaximum.toFixed(1)}%`,
  ].filter((part) => part !== false);
  return parts.length === 0 ? null : `Use in the last 14 days: ${parts.join(", ")}.`;
}

function Reason({ suggestion }: { readonly suggestion: Suggestion }) {
  const { kind, resource, upfront, notes } = suggestion;
  const use = useText(suggestion);
  return (
    <>
      <span>
        {say(kind, KIND_REASON, OTHER_REASON)} {resource.kind === "database" && NEW_TYPE.has(kind) && CHECK_ENGINE}
      </span>
      {use !== null && <span className="cell-detail">{use}</span>}
      {upfront !== null && <Warning>{usd(upfront, "Not known")} is due at the start.</Warning>}
      {sayAll(notes, SUGGESTION_NOTE, OTHER_WARNING).map((note) => (
        <Warning key={note}>{note}</Warning>
      ))}
    </>
  );
}

const row = (one: Suggestion) => [
  <Resource key="resource" resource={one.resource} />,
  <>
    <strong>{say(one.kind, KIND, OTHER_KIND)}</strong>
    <span className="cell-detail">
      <bdi>{one.current}</bdi> <span aria-hidden="true">→</span>
      <span className="visually-hidden">becomes</span> <bdi>{one.proposed}</bdi>
    </span>
  </>,
  usd(one.today, "Not priced"),
  usd(one.after, "Not priced"),
  <strong key="saving">{usd(one.saving, "Not known")}</strong>,
  <Reason key="reason" suggestion={one} />,
  say(one.confidence, CONFIDENCE, "Not known"),
];

/** The suggestions of all kinds, or of the one that is chosen. */
function Suggestions({
  id,
  label,
  rows,
  all,
}: {
  readonly id: string;
  readonly label: string;
  readonly rows: readonly Suggestion[];
  readonly all: number;
}) {
  const [chosen, setChosen] = useState("");
  const kinds = new Map<string, number>();
  for (const { kind } of rows) {
    const name = say(kind, KIND, OTHER_KIND);
    kinds.set(name, (kinds.get(name) ?? 0) + 1);
  }
  const visible = chosen === "" ? rows : rows.filter(({ kind }) => say(kind, KIND, OTHER_KIND) === chosen);
  return (
    <>
      {kinds.size > 1 && (
        <div className="filter">
          <label className="field-label" htmlFor={id}>
            Show
          </label>
          <select id={id} className="region-select" value={chosen} onChange={(event) => setChosen(event.target.value)}>
            <option value="">All kinds ({rows.length})</option>
            {[...kinds].map(([name, count]) => (
              <option key={name} value={name}>
                {name} ({count})
              </option>
            ))}
          </select>
          <p className="visually-hidden" role="status">
            {chosen !== "" && `${visible.length} of ${rows.length} shown`}
          </p>
        </div>
      )}
      <Cut shown={rows.length} all={all} order="largest" />
      {/* Another filter starts again at the first page. */}
      <StackTable key={chosen} label={label} columns={COLUMNS} rows={visible.map(row)} short />
    </>
  );
}

/** What the total of the bill is, which the savings are taken from. */
const discounted = (cost: AwsCost): string =>
  cost.status === "available" && cost.netTotal !== null ? " after your discounts" : "";

function NotAnalysed({
  savings: { skipped, unmatched, regionsNotPriced },
  complete,
}: {
  readonly savings: Savings;
  /** Whether the script could read everything. */
  readonly complete: boolean;
}) {
  return (
    <Panel title="What we could not decide or did not analyse" wide>
      <details className="more">
        <summary>Show the reasons</summary>
        {skipped.length > 0 && (
          <StackTable
            label="Resources without a full answer"
            columns={[{ title: "Resources" }, { title: "Why" }]}
            rows={skipped.map(({ resourceKind, reason, count }) => [
              counted(count, resourceKind),
              say(reason, SKIPPED, OTHER_REASON),
            ])}
          />
        )}
        {skipped.length > 1 && <p className="muted">One resource can be in more than one row.</p>}
        {unmatched !== null && unmatched.count > 0 && (
          <>
            <p>
              <strong>{usd(unmatched.total, "Not known")}</strong> of your bill belongs to no server, disk, database or
              bucket in the file. It is in your cost today. We have only a few suggestions for it, such as things that seem unused.
            </p>
            <StackTable
              label="Cost that we did not analyse"
              columns={[{ title: "Part of the bill" }, { title: "Cost", num: true }]}
              rows={unmatched.byReason.map(({ reason, amount }) => [
                say(reason, UNMATCHED, OTHER_UNMATCHED),
                usd(amount, "Not known"),
              ])}
            />
            <details className="more">
              <summary>Show it by service</summary>
              <Cut shown={unmatched.rows.length} all={unmatched.count} order="largest" />
              <StackTable
                label="Cost that we did not analyse, by service"
                columns={[{ title: "Service" }, { title: "Region" }, { title: "Why" }, { title: "Cost", num: true }]}
                rows={unmatched.rows.map((one) => [
                  <bdi key="service">{one.service}</bdi>,
                  <RegionCell key="region" region={one.region} />,
                  say(one.reason ?? "", UNMATCHED, OTHER_UNMATCHED),
                  usd(one.amount, "Not known"),
                ])}
              />
            </details>
          </>
        )}
        {skipped.length === 0 && (unmatched === null || unmatched.count === 0) && (
          <p>
            {complete && regionsNotPriced.length === 0
              ? "Nothing: everything in the file was analysed."
              : "Nothing to list."}
          </p>
        )}
      </details>
    </Panel>
  );
}

/** What the savings add to the summary: the figure. */
export function SavingTile({
  savings: { basis, today, saving },
  cost,
}: {
  readonly savings: Savings;
  readonly cost: AwsCost;
}) {
  const share = saving !== null && today !== null ? shareOf(saving, today) : null;
  return (
    <Tile title="You could save, a month" value={usd(saving, "Not priced")}>
      {share !== null && (
        <TileNote>
          {share} of {usd(today, "Not known")}
          {basis === "bill" && discounted(cost)}
        </TileNote>
      )}
      <TileNote>{basis === "list" ? "An estimate from AWS list prices, not your bill" : "An estimate from your bill"}</TileNote>
    </Tile>
  );
}

/** Every limit of the saving, in the summary with it. */
export function SavingLimits({ savings: { basis, limits, regionsNotPriced } }: { readonly savings: Savings }) {
  // The tile says that one already.
  const shown = limits.filter((limit) => !(basis === "list" && limit === "estimated_from_list_prices"));
  const warnings = [
    ...sayAll(shown, LIMIT, OTHER_WARNING),
    ...(regionsNotPriced.length > 0
      ? [`We have no AWS prices for ${regionList(regionsNotPriced)}, so we suggest nothing there.`]
      : []),
  ];
  return warnings.length === 0 ? null : (
    <Notice>
      <p>
        <strong>What to know about the saving</strong>
      </p>
      <Sentences items={warnings} />
    </Notice>
  );
}

function SavingsFigures({
  savings,
  account: { cost, unread },
  month,
}: {
  readonly savings: Savings;
  readonly account: AwsAccount;
  readonly month: string;
}) {
  const { basis, today, after, noPlan } = savings;
  const byList = basis === "list";
  return (
    <>
      <p className="results-region">
        {byList ? (
          <>
            <strong>Estimated from AWS list prices, not your bill.</strong> The figures cover only what has a list
            price.
          </>
        ) : (
          <>From your bill{month !== "" && ` for ${month}`}, before credits.</>
        )}{" "}
        AWS prices of {day(savings.pricesAsOf)}.
      </p>
      <dl className="tiles">
        <Tile title="Today, a month" value={usd(today, "Not priced")}>
          <TileNote>{byList ? "AWS list prices" : `Your whole bill${discounted(cost)}, before credits`}</TileNote>
        </Tile>
        <Tile title="After the suggestions, a month" value={usd(after, "Not priced")}>
          <TileNote>Without the other options</TileNote>
        </Tile>
      </dl>
      <div className="panels">
        <Panel title="Suggestions" wide>
          {savings.suggestions.length === 0 ? (
            <p>We found no change that we are sure enough about to put in the total.</p>
          ) : (
            <Suggestions
              id="suggestion-kind"
              label="Suggestions"
              rows={savings.suggestions}
              all={savings.suggestionsCount}
            />
          )}
          {savings.suggestionsCount > savings.suggestions.length && (
            <p>The saving at the top counts all {grouped(savings.suggestionsCount)}.</p>
          )}
          {noPlan !== null && (
            <p>
              <strong>No Savings Plan is in the total.</strong> {say(noPlan, NO_PLAN, OTHER_REASON)}
            </p>
          )}
        </Panel>
        {savings.options.length > 0 && (
          <Panel title="Other options, not in the total" wide>
            <p>
              <strong>Do not add these up.</strong> Many of them replace a suggestion above, or each other. Check each
              one before you use it.
            </p>
            <Suggestions id="option-kind" label="Other options" rows={savings.options} all={savings.optionsCount} />
          </Panel>
        )}
        <NotAnalysed savings={savings} complete={unread.length === 0} />
      </div>
    </>
  );
}

export function AwsSavingsView({
  account,
  month,
}: {
  readonly account: AwsAccount;
  /** Of the bill, in words. "" without one. */
  readonly month: string;
}) {
  const { savings, savingsUnavailable, cost } = account;
  return (
    <section className="results" aria-labelledby="savings-heading">
      <h2 id="savings-heading">How to pay less</h2>
      {savings !== null ? (
        <SavingsFigures savings={savings} account={account} month={month} />
      ) : (
        <Notice>
          <p>
            <strong>There are no savings to show.</strong> {say(savingsUnavailable ?? "", SAVINGS_UNAVAILABLE, OTHER_REASON)}
          </p>
          <p>What you have {cost.status === "available" && "and what it costs "}is still shown.</p>
        </Notice>
      )}
    </section>
  );
}
