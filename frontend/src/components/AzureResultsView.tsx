/**
 * What an Azure estate costs, and what it would cost on AWS, in the order of docs/azure-assessment-design.md,
 * section 5: nobody should read a saving without its limits. Every name comes from the customer's file.
 */

import type { AppConfig } from "../config";
import type { AzureCount, AzureEstate, AzureItem, AzureMove, AzureSubscription, AzureTotal } from "../api/azureEstate";
import { regionText } from "../regions";
import { day, FilteredTable, Sentences, StackTable, Tile, TileNote, usd, Warning } from "./AwsParts";
import { CostTable, MONTH, TIME } from "./AwsResultsView";
import { OTHER_NOT_INCLUDED, OTHER_REASON, OTHER_WARNING, say, sayAll } from "./awsWords";
import {
  AWS_SERVICE,
  COST_STATUS,
  KIND,
  MOVE_UNAVAILABLE,
  NO_SAVING,
  NOT_PRICED,
  NOTE,
  OTHER_COST_STATUS,
  OTHER_KIND,
  OTHER_UNREAD,
  REASON,
  UNREAD,
  WARNING,
} from "./azureWords";
import { grouped, isAboveZero } from "./format";
import { Notice } from "./Notice";
import { ResultsHead } from "./ResultsHead";
import { money, Panel } from "./ResultsView";

export const PREVIEW = "The figures have not yet been checked against a real Azure bill.";

const COUNTS: readonly AzureCount[] = ["servers", "scale_sets", "disks", "databases", "storage_accounts"];

const kindWords = (kind: string): readonly [string, string] => (Object.hasOwn(KIND, kind) ? KIND[kind] : undefined) ?? OTHER_KIND;
const things = (count: number): string => `${grouped(count)} ${count === 1 ? "item" : "items"}`;

/** Whether a subscription did not give all of `part`: a zero can then be wrong. */
const isUnread = (subscriptions: readonly AzureSubscription[], part: AzureCount): boolean =>
  subscriptions.some(({ unread }) => unread.includes(part));

/** "0.89" as "89%". The API never rounds it up, so a zero can still be a little. */
function sharePercent(share: string, compared: string): string {
  const percent = Number(share.replace(".", ""));
  return percent === 0 && isAboveZero(compared) ? "less than 1%" : `${percent}%`;
}

function Today({ estate: { cost, month, subscriptions } }: { readonly estate: AzureEstate }) {
  const name = month === null ? "" : MONTH.format(new Date(`${month}-01T00:00:00Z`));
  // "no_data" is known: there were no costs.
  const without = subscriptions.filter(({ costStatus }) => costStatus !== "available" && costStatus !== "no_data");
  const warnings = [
    ...(cost.length > 0 && without.length > 0
      ? [
          `The cost of ${grouped(without.length)} ${without.length === 1 ? "subscription is" : "subscriptions are"} not known and not in here. The list of subscriptions below says why.`,
        ]
      : []),
    ...sayAll(subscriptions.flatMap((one) => one.warnings), WARNING, OTHER_WARNING),
  ];
  return (
    <section className="results" aria-labelledby="today-heading">
      <h2 id="today-heading">What you pay today</h2>
      {cost.length === 0 ? (
        <Notice>
          <p>
            <strong>Your cost on Azure is not known.</strong>{" "}
            {sayAll(subscriptions.map((one) => one.costStatus), COST_STATUS, OTHER_COST_STATUS).join(" ")}
          </p>
        </Notice>
      ) : (
        <>
          <dl className="tiles">
            {cost.map(({ currency, total }) => (
              <Tile key={currency} title={`Azure cost in ${currency}, ${name}`} value={money(total, currency)} main>
                <TileNote>Without tax, support plans and credits</TileNote>
              </Tile>
            ))}
          </dl>
          {cost.length > 1 && <p className="muted">Amounts in different currencies are never added together.</p>}
          {warnings.map((warning) => (
            <Warning key={warning}>{warning}</Warning>
          ))}
          <div className="panels">
            {cost.map(({ currency, byService }) => (
              <CostTable
                key={currency}
                title={`Cost by service in ${currency}, ${name}`}
                column="Service"
                rows={byService}
                currency={currency}
              />
            ))}
          </div>
        </>
      )}
    </section>
  );
}

/** What the Azure side is when the file has no cost. It comes before any figure. */
function Estimate({ asOf }: { readonly asOf: string }) {
  return (
    <Notice>
      <p>
        <strong>This is an estimate.</strong> The file has no cost, so the Azure side is Microsoft's public list prices of{" "}
        {day(asOf)}, for a full month of 730 hours. It is not what you pay. Discounts, reservations, savings plans, disk
        operations, storage requests, backups and network traffic are not in it. For a real comparison, run the script with a
        role that can read costs.
      </p>
    </Notice>
  );
}

/** What `share` is a part of. An item without a list price is not in it. */
function shareNote({ currency, compared, comparedShare }: AzureTotal, isEstimate: boolean): string {
  if (comparedShare === null) {
    return isEstimate ? "There was no Azure list price of an item to compare" : `In ${currency}, there was no cost of an item to compare`;
  }
  const share = sharePercent(comparedShare, compared);
  return isEstimate ? `Compares ${share} of the sum of the Azure list prices that we found` : `Compares ${share} of the cost of all items in ${currency}`;
}

/** One saving, with what limits it beside it. */
function SavingTile({ title, saving, move }: { readonly title: string; readonly saving: string; readonly move: AzureMove }) {
  const { lowConfidenceUsd, todayUsd } = move.comparison;
  const more = saving.startsWith("-");
  const none = !more && !isAboveZero(saving);
  return (
    <Tile
      title={`${more ? "AWS costs more" : none ? "No difference" : "Possible saving"}, ${title}`}
      value={`${money(more ? saving.slice(1) : saving, "USD")} a month`}
      main={!more && !none}
    >
      {move.totals.map((total) => (
        <TileNote key={total.currency}>{shareNote(total, move.azurePricesAsOf !== null)}</TileNote>
      ))}
      <TileNote>
        {lowConfidenceUsd !== null && isAboveZero(lowConfidenceUsd) ? (
          <Warning>
            For {usd(lowConfidenceUsd, "Not known")} of the {usd(todayUsd, "Not known")} compared, the AWS price has low
            confidence
          </Warning>
        ) : (
          "No compared item has an AWS price with low confidence"
        )}
      </TileNote>
    </Tile>
  );
}

function Comparison({ move }: { readonly move: AzureMove }) {
  const { items, todayUsd, awsOnDemand, awsSavingsPlan, savingOnDemand, savingSavingsPlan, noSaving } = move.comparison;
  const isEstimate = move.azurePricesAsOf !== null;
  return (
    <>
      {move.azurePricesAsOf !== null && <Estimate asOf={move.azurePricesAsOf} />}
      {savingOnDemand === null ? (
        <Notice>
          <p>
            <strong>We state no saving.</strong> {say(noSaving ?? "", NO_SAVING, OTHER_REASON)}
          </p>
        </Notice>
      ) : (
        <>
          <dl className="tiles">
            <SavingTile title="on demand" saving={savingOnDemand} move={move} />
            {savingSavingsPlan === null ? (
              <Tile title="With a Savings Plan" value="Not known">
                <TileNote>There is no Savings Plan price for at least one server</TileNote>
              </Tile>
            ) : (
              <SavingTile title="with a Savings Plan" saving={savingSavingsPlan} move={move} />
            )}
          </dl>
          <Panel title="The two sides">
            <p>
              This counts only the {things(items)} that {items === 1 ? "has" : "have"}{" "}
              {isEstimate ? "an Azure list price" : "a known cost today"} and an AWS price that fits it.
            </p>
            <table className="key-values">
              <tbody>
                <tr>
                  <th scope="row">{isEstimate ? "On Azure a month, at list prices" : "On Azure, last month"}</th>
                  <td>{usd(todayUsd, "Not known")}</td>
                </tr>
                <tr>
                  <th scope="row">On AWS a month, on demand</th>
                  <td>{usd(awsOnDemand, "Not priced")}</td>
                </tr>
                <tr>
                  <th scope="row">On AWS a month, with a Savings Plan</th>
                  <td>{usd(awsSavingsPlan, "Not priced")}</td>
                </tr>
              </tbody>
            </table>
            <p className="muted">
              AWS amounts are public list prices for a month of 730 hours. The Savings Plan is a Compute Savings Plan for one
              year without upfront payment. It is for servers; everything else stays on demand.
            </p>
          </Panel>
        </>
      )}
    </>
  );
}

function NotCompared({ move }: { readonly move: AzureMove }) {
  const { totals, notCompared, notAnalysed } = move;
  const isEstimate = move.azurePricesAsOf !== null;
  const split = isEstimate ? "How the Azure list prices are split" : "How your cost is split";
  return (
    <section className="results" aria-labelledby="outside-heading">
      <h2 id="outside-heading">What is not in the comparison</h2>
      <Panel title={split} wide>
        {totals.length === 0 ? (
          <p>{isEstimate ? "There is no Azure list price to split." : "There is no cost to split."}</p>
        ) : (
          <>
            <StackTable
              label={split}
              columns={[
                { title: "Currency" },
                { title: "Compared", num: true },
                { title: "Not compared", num: true },
                // An estimate has nothing of this. A zero would look like a cost of zero.
                ...(isEstimate ? [] : [{ title: "Not analysed", num: true }]),
                { title: "Total", num: true },
              ]}
              rows={totals.map(({ currency, compared, notCompared: left, notAnalysed: rest, total }) => [
                currency,
                money(compared, currency),
                money(left, currency),
                ...(isEstimate ? [] : [money(rest, currency)]),
                <strong key="total">{money(total, currency)}</strong>,
              ])}
            />
            <p className="muted">
              {isEstimate
                ? "This total adds up the Azure list prices that we found. An item without one is not in it."
                : "This total adds up the cost of each resource. It can differ a little from the total above, which adds up the cost of each service."}{" "}
              Each amount is rounded to cents, so a sum can differ by a few cents.
            </p>
          </>
        )}
      </Panel>
      <Panel title="Not compared, and why" wide>
        {notCompared.length === 0 ? (
          <p>Every item is compared.</p>
        ) : (
          <>
            <p>
              One item can have several reasons and is then in several rows. The list of items below{" "}
              {isEstimate ? "shows each of them" : "has the cost of each"}.
            </p>
            <StackTable
              label="Not compared, and why"
              columns={[{ title: "Items" }, { title: "Why" }]}
              rows={notCompared.map(({ kind, reason, items }) => [
                `${grouped(items)} ${(items === 1 ? kindWords(kind)[0] : kindWords(kind)[1]).toLowerCase()}`,
                say(reason, REASON, OTHER_REASON),
              ])}
              short
            />
          </>
        )}
      </Panel>
      {notAnalysed.length > 0 && (
        <Panel title="Not analysed" wide>
          <p>Costs of Azure that belong to none of the items, such as network traffic. We did not look for an AWS price.</p>
          <StackTable
            label="Not analysed"
            columns={[{ title: "Azure service" }, { title: "Cost last month", num: true }]}
            rows={notAnalysed.map(({ currency, category, amount }) => [<bdi key="name">{category}</bdi>, money(amount, currency)])}
            short
          />
        </Panel>
      )}
    </section>
  );
}

const columns = (isEstimate: boolean) => [
  { title: "Azure resource" },
  { title: isEstimate ? "Azure list price, a month" : "Azure, last month", num: true },
  { title: "On AWS" },
  { title: "AWS, a month", num: true },
  { title: "Compared, and what to know", wide: true },
];

/** The name of an ID like "s1/shop/web-1", and where it is. */
function place(id: string, subscriptions: ReadonlyMap<string, string>): readonly [string, string | null] {
  const [key = "", group, ...rest] = id.split("/");
  const subscription = subscriptions.get(key);
  return subscription === undefined || rest.length === 0 ? [id, null] : [rest.join("/"), `${subscription}, ${group}`];
}

function itemRow(one: AzureItem, subscriptions: ReadonlyMap<string, string>, isEstimate: boolean) {
  const [name, where] = place(one.id, subscriptions);
  const more = one.resourcesCount - one.resources.length;
  const isStorage = one.kind === "storage_accounts" && one.awsOnDemand !== null;
  return [
    <>
      <bdi className="resource-name">{name}</bdi>
      <span className="cell-detail">
        {kindWords(one.kind)[0]}, {one.region}
      </span>
      {where !== null && (
        <span className="cell-detail">
          <bdi>{where}</bdi>
        </span>
      )}
      {one.resourcesCount > 1 && (
        <details className="more">
          <summary>{grouped(one.resourcesCount)} databases and pools</summary>
          <Sentences
            items={[
              ...one.resources.map((resource) => <bdi key={resource}>{resource.split("/").at(-1)}</bdi>),
              ...(more > 0 ? [`and ${grouped(more)} more`] : []),
            ]}
          />
        </details>
      )}
    </>,
    <>
      {one.today === null || one.currency === null ? (isEstimate ? "Not priced" : "Not known") : money(one.today, one.currency)}
      {one.todayUsd !== null && one.currency !== "USD" && <span className="cell-detail">{usd(one.todayUsd, "Not known")}</span>}
    </>,
    one.target === null && !isStorage ? (
      "No match"
    ) : (
      <>
        {one.count > 1 && `${grouped(one.count)} × `}
        {one.target !== null && <bdi className="lp-chip">{one.target}</bdi>}
        <span className={one.target === null ? undefined : "cell-detail"}>
          {say(one.kind, AWS_SERVICE, "AWS")}
          {one.multiAz && ", Multi-AZ"}
        </span>
      </>
    ),
    <>
      {usd(one.awsOnDemand, "Not priced")}
      {one.awsSavingsPlan !== null && (
        <span className="cell-detail">{usd(one.awsSavingsPlan, "Not priced")} with a Savings Plan</span>
      )}
    </>,
    <>
      {one.reasons.length === 0 ? (
        "Compared"
      ) : (
        <>
          <strong>Not compared</strong>
          {sayAll(one.reasons, REASON, OTHER_REASON).map((reason) => (
            <Warning key={reason}>{reason}</Warning>
          ))}
        </>
      )}
      {one.confidence === "low" && one.awsOnDemand !== null && <Warning>The AWS price has low confidence.</Warning>}
      {one.notes.length > 0 && <Sentences items={sayAll(one.notes, NOTE, OTHER_WARNING)} />}
    </>,
  ];
}

function Items({ move, subscriptions }: { readonly move: AzureMove; readonly subscriptions: readonly AzureSubscription[] }) {
  const names = new Map(subscriptions.map(({ key, name }) => [key, name]));
  const { items, itemsCount, awsOnDemand, awsSavingsPlan, withoutAwsPrice } = move;
  const isEstimate = move.azurePricesAsOf !== null;
  return (
    <section className="results" aria-labelledby="items-heading">
      <h2 id="items-heading">Every item</h2>
      <Panel title="Azure resources and what replaces them" wide>
        {items.length === 0 ? (
          <p>There are no items.</p>
        ) : (
          <>
            <p>
              Everything with an AWS price, compared or not: {usd(awsOnDemand, "Not priced")} a month on demand
              {awsSavingsPlan !== null && `, ${usd(awsSavingsPlan, "Not priced")} with a Savings Plan`}.{" "}
              {withoutAwsPrice > 0 && `${things(withoutAwsPrice)} ${withoutAwsPrice === 1 ? "has" : "have"} no AWS price.`}
            </p>
            <FilteredTable
              id="azure-kind"
              label="Azure resources and what replaces them"
              columns={columns(isEstimate)}
              items={items}
              all={itemsCount}
              order="most expensive"
              kindOf={({ kind }) => kindWords(kind)[1]}
              row={(one) => itemRow(one, names, isEstimate)}
            />
          </>
        )}
      </Panel>
    </section>
  );
}

function Subscriptions({ estate: { subscriptions, counts } }: { readonly estate: AzureEstate }) {
  return (
    <section className="results" aria-labelledby="subscriptions-heading">
      <h2 id="subscriptions-heading">What was read</h2>
      <div className="panels">
        <Panel title="Subscriptions" wide>
          <p>
            <Warning>
              Azure does not say what the person who ran the script may not see. If something is missing here, nothing marks
              it. Check that the numbers look right.
            </Warning>
          </p>
          <StackTable
            label="Subscriptions"
            columns={[{ title: "Subscription" }, { title: "Could not be read, or only in part" }, { title: "Cost" }]}
            rows={subscriptions.map(({ name, unread, warnings, costStatus }) => [
              <bdi key="name">{name}</bdi>,
              unread.length === 0 ? "Nothing" : <Warning key="unread">{sayAll(unread, UNREAD, OTHER_UNREAD).join(", ")}</Warning>,
              <>
                {costStatus === "available" ? COST_STATUS.available : <Warning>{say(costStatus, COST_STATUS, OTHER_COST_STATUS)}</Warning>}
                {sayAll(warnings, WARNING, OTHER_WARNING).map((warning) => (
                  <Warning key={warning}>{warning}</Warning>
                ))}
              </>,
            ])}
            short
          />
        </Panel>
        <Panel title="What is in the file">
          <table className="key-values">
            <tbody>
              {COUNTS.map((kind) => (
                <tr key={kind}>
                  <th scope="row">{kindWords(kind)[1]}</th>
                  <td>{counts[kind] === 0 && isUnread(subscriptions, kind) ? "Not known" : grouped(counts[kind])}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Panel>
      </div>
    </section>
  );
}

function Rest({
  move: { data, notPriced },
  subscriptions,
}: {
  readonly move: AzureMove;
  readonly subscriptions: readonly AzureSubscription[];
}) {
  const sizes: ReadonlyArray<readonly [string, string, readonly AzureCount[]]> = [
    ["Disks", data.disksGb, ["disks"]],
    ["Databases", data.databasesGb, ["databases"]],
    ["Blobs", data.blobsGb, ["storage_accounts"]],
    ["Total", data.totalGb, ["disks", "databases", "storage_accounts"]],
  ];
  return (
    <section className="results" aria-labelledby="rest-heading">
      <h2 id="rest-heading">What else a move needs</h2>
      <div className="panels">
        <Panel title="Data to move">
          <table className="key-values">
            <tbody>
              {sizes.map(([name, size, parts]) => (
                <tr key={name}>
                  <th scope="row">{name}</th>
                  <td>{size === "0.00" && parts.some((part) => isUnread(subscriptions, part)) ? "Not known" : `${grouped(size)} GB`}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <p className="muted">The most it can be for one copy: disks and databases count in full, also the space that is free.</p>
          {data.unknownSizes > 0 && <Warning>Without {things(data.unknownSizes)} of unknown size</Warning>}
        </Panel>
        <Panel title="Not in any AWS price here">
          <Sentences items={sayAll(notPriced, NOT_PRICED, OTHER_NOT_INCLUDED)} />
        </Panel>
      </div>
    </section>
  );
}

export function AzureResultsView({
  config,
  assessmentId,
  estate,
}: {
  readonly config: AppConfig;
  readonly assessmentId: string;
  readonly estate: AzureEstate;
}) {
  const { label, collectedAt, targetRegion, subscriptions, move, moveUnavailable } = estate;
  return (
    <section className="results" aria-labelledby="results-heading">
      <ResultsHead config={config} assessmentId={assessmentId} reports={estate.reports} />
      <p className="results-region">
        <strong className="preview-badge">Preview</strong>
        {PREVIEW}
      </p>
      <p className="results-region">
        Azure estate <bdi className="account-label">{label}</bdi>, read on {TIME.format(new Date(collectedAt))} UTC. To{" "}
        <strong>{regionText(targetRegion)}</strong>
        {move !== null && `, with AWS prices of ${day(move.pricesAsOf)}`}. MigrateIQ only recommends: it changes nothing in
        your subscriptions.
      </p>
      {subscriptions.some(({ unread }) => unread.length > 0) && (
        <Notice>
          <p>
            <strong>These results are incomplete.</strong> The script could not read everything. The list of subscriptions
            below says what is missing.
          </p>
        </Notice>
      )}

      <Today estate={estate} />
      <section className="results" aria-labelledby="comparison-heading">
        <h2 id="comparison-heading">Comparison with AWS</h2>
        {move === null ? (
          <Notice>
            <p>
              <strong>There is no comparison with AWS.</strong> {say(moveUnavailable ?? "", MOVE_UNAVAILABLE, OTHER_REASON)}{" "}
              The rest of these results is not affected.
            </p>
          </Notice>
        ) : (
          <Comparison move={move} />
        )}
      </section>
      {move !== null && (
        <>
          <NotCompared move={move} />
          <Items move={move} subscriptions={subscriptions} />
        </>
      )}
      <Subscriptions estate={estate} />
      {move !== null && <Rest move={move} subscriptions={subscriptions} />}
    </section>
  );
}
