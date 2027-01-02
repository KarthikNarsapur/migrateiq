/**
 * What an estate in another cloud costs, and what it would cost on AWS, in the order of
 * docs/azure-assessment-design.md, section 5: nobody should read a saving without its limits. Every name comes
 * from the customer's file.
 *
 * A caller gives the parsed result in the form of AzureEstate, whatever the cloud calls its subscriptions, and
 * one `EstateWords`. An estimate must have `azurePricesAsOf`: without it the list prices are shown as a bill.
 * AzureResultsView.tsx is the example.
 */

import type { ReactNode } from "react";
import type { AppConfig } from "../config";
import type { AzureEstate, AzureItem, AzureMove, AzureSubscription, AzureTotal } from "../api/azureEstate";
import { regionText } from "../regions";
import { day, FilteredTable, Sentences, StackTable, Tile, TileNote, usd, Warning } from "./AwsParts";
import { CostTable, MONTH, TIME } from "./AwsResultsView";
import { OTHER_NOT_INCLUDED, OTHER_REASON, OTHER_WARNING, say, sayAll } from "./awsWords";
import { sizeNotes } from "./estateWords";
import { grouped, isAboveZero } from "./format";
import { Notice } from "./Notice";
import { ResultsHead } from "./ResultsHead";
import { money, Panel } from "./ResultsView";

type Estate = Omit<AzureEstate, "kind" | "counts"> & { readonly counts: Readonly<Record<string, number>> };

/** What differs from cloud to cloud. */
export interface EstateWords {
  /** "azure", for the IDs in the page. */
  readonly code: string;
  readonly cloud: string;
  /** "an Azure list price" */
  readonly aListPrice: string;
  /** "subscription" */
  readonly place: string;
  /** The kind that becomes S3, which has no type to name. */
  readonly storageKind: string;
  /** What one item can stand for several of. */
  readonly members: string;
  /** The label, the amount and the parts of the file of each row. */
  readonly data: ReadonlyArray<readonly [string, "disksGb" | "databasesGb" | "blobsGb", readonly string[]]>;
  /** The part of the file that a list belongs to, where its name is another one. */
  readonly partOf?: Readonly<Record<string, string>>;
  /** Kinds whose words begin with a name, such as "Cloud SQL instance". */
  readonly named?: readonly string[];
  /** The cost statuses with a cost. Only "available" when left out. */
  readonly withCost?: readonly string[];
  /** How the total of the split and the total of today belong together. */
  readonly split?: string;
  /** What the compared share is a part of, when that is not only "the cost of all items". */
  readonly shareOf?: string;
  readonly preview: string;
  /** What is not in the cost of today. */
  readonly without: string;
  /** What follows "This is an estimate.", with the day of the list prices. */
  readonly estimate: (day: string) => string;
  /** What the cloud does not say about missing rights. */
  readonly hidden: string;
  /** The words for the codes: the exports of azureWords.ts. */
  readonly codes: Readonly<
    Record<
      "AWS_SERVICE" | "COST_STATUS" | "MOVE_UNAVAILABLE" | "NO_SAVING" | "NOT_PRICED" | "NOTE" | "REASON" | "UNREAD" | "WARNING",
      Readonly<Record<string, string>>
    >
  > & {
    readonly KIND: Readonly<Record<string, readonly [string, string]>>;
    readonly OTHER_KIND: readonly [string, string];
    readonly OTHER_UNREAD: string;
    readonly OTHER_COST_STATUS: string;
  };
}

const kindWords = ({ codes: { KIND, OTHER_KIND } }: EstateWords, kind: string): readonly [string, string] =>
  (Object.hasOwn(KIND, kind) ? KIND[kind] : undefined) ?? OTHER_KIND;
/** The same inside a sentence. */
function kindText(words: EstateWords, kind: string, count: number): string {
  const text = kindWords(words, kind)[count === 1 ? 0 : 1];
  return words.named?.includes(kind) ? text : text.toLowerCase();
}

/** What only one cloud has, at its place in the page. */
export interface EstateExtras {
  /** Warnings about the cost of today that belong to no place. */
  readonly warnings?: readonly string[];
  /** After the cost of today. */
  readonly today?: ReactNode;
  /** Right after the saving, or what stands in its place. */
  readonly saving?: ReactNode;
  /** After what is not analysed. */
  readonly outside?: ReactNode;
}

const things = (count: number): string => `${grouped(count)} ${count === 1 ? "item" : "items"}`;

/** Whether a subscription did not give all of `part`: a zero can then be wrong. */
const isUnread = (subscriptions: readonly AzureSubscription[], part: string): boolean =>
  subscriptions.some(({ unread }) => unread.includes(part));

/** "0.89" as "89%". The API never rounds it up, so a zero can still be a little. */
function sharePercent(share: string, compared: string): string {
  const percent = Number(share.replace(".", ""));
  return percent === 0 && isAboveZero(compared) ? "less than 1%" : `${percent}%`;
}

function Today({
  estate: { cost, month, subscriptions },
  words,
  extras,
}: {
  readonly estate: Estate;
  readonly words: EstateWords;
  readonly extras: EstateExtras;
}) {
  const name = month === null ? "" : MONTH.format(new Date(`${month}-01T00:00:00Z`));
  // "no_data" is known: there were no costs.
  const { withCost = ["available"] } = words;
  const without = subscriptions.filter(({ costStatus }) => !withCost.includes(costStatus) && costStatus !== "no_data");
  const warnings = [
    ...(cost.length > 0 && without.length > 0
      ? [
          `The cost of ${grouped(without.length)} ${words.place}${without.length === 1 ? " is" : "s are"} not known and not in here. The list of ${words.place}s below says why.`,
        ]
      : []),
    ...sayAll(subscriptions.flatMap((one) => one.warnings), words.codes.WARNING, OTHER_WARNING),
    ...(extras.warnings ?? []),
  ];
  return (
    <section className="results" aria-labelledby="today-heading">
      <h2 id="today-heading">What you pay today</h2>
      {cost.length === 0 ? (
        <Notice>
          <p>
            <strong>Your cost on {words.cloud} is not known.</strong>{" "}
            {sayAll(subscriptions.map((one) => one.costStatus), words.codes.COST_STATUS, words.codes.OTHER_COST_STATUS).join(" ")}
          </p>
        </Notice>
      ) : (
        <>
          <dl className="tiles">
            {cost.map(({ currency, total }) => (
              <Tile key={currency} title={`${words.cloud} cost in ${currency}, ${name}`} value={money(total, currency)} main>
                <TileNote>{words.without}</TileNote>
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
          {extras.today}
        </>
      )}
    </section>
  );
}

/** What `share` is a part of. An item without a list price is not in it. */
function shareNote({ currency, compared, comparedShare }: AzureTotal, isEstimate: boolean, { cloud, shareOf = "the cost of all items" }: EstateWords): string {
  if (comparedShare === null) {
    return isEstimate ? `There was no ${cloud} list price of an item to compare` : `In ${currency}, there was no cost of an item to compare`;
  }
  const share = sharePercent(comparedShare, compared);
  return isEstimate ? `Compares ${share} of the sum of the ${cloud} list prices that we found` : `Compares ${share} of ${shareOf} in ${currency}`;
}

/** One saving, with what limits it beside it. */
function SavingTile({
  title,
  saving,
  move,
  words,
}: {
  readonly title: string;
  readonly saving: string;
  readonly move: AzureMove;
  readonly words: EstateWords;
}) {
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
        <TileNote key={total.currency}>{shareNote(total, move.azurePricesAsOf !== null, words)}</TileNote>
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

function Comparison({ move, words }: { readonly move: AzureMove; readonly words: EstateWords }) {
  const { items, todayUsd, awsOnDemand, awsSavingsPlan, savingOnDemand, savingSavingsPlan, noSaving } = move.comparison;
  const isEstimate = move.azurePricesAsOf !== null;
  return (
    <>
      {move.azurePricesAsOf !== null && (
        <Notice>
          <p>
            <strong>This is an estimate.</strong> {words.estimate(day(move.azurePricesAsOf))}
          </p>
        </Notice>
      )}
      {savingOnDemand === null ? (
        <Notice>
          <p>
            <strong>We state no saving.</strong> {say(noSaving ?? "", words.codes.NO_SAVING, OTHER_REASON)}
          </p>
        </Notice>
      ) : (
        <>
          <dl className="tiles">
            <SavingTile title="on demand" saving={savingOnDemand} move={move} words={words} />
            {savingSavingsPlan === null ? (
              <Tile title="With a Savings Plan" value="Not known">
                <TileNote>There is no Savings Plan price for at least one server</TileNote>
              </Tile>
            ) : (
              <SavingTile title="with a Savings Plan" saving={savingSavingsPlan} move={move} words={words} />
            )}
          </dl>
          <Panel title="The two sides">
            <p>
              This counts only the {things(items)} that {items === 1 ? "has" : "have"}{" "}
              {isEstimate ? words.aListPrice : "a known cost today"} and an AWS price that fits it.
            </p>
            <table className="key-values">
              <tbody>
                <tr>
                  <th scope="row">{isEstimate ? `On ${words.cloud} a month, at list prices` : `On ${words.cloud}, last month`}</th>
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
      {sizeNotes(move.madeSmaller, savingOnDemand !== null && !isEstimate).map((note) => (
        <p key={note}>{note}</p>
      ))}
    </>
  );
}

function NotCompared({
  move,
  words,
  children,
}: {
  readonly move: AzureMove;
  readonly words: EstateWords;
  readonly children: ReactNode;
}) {
  const { totals, notCompared, notAnalysed } = move;
  const isEstimate = move.azurePricesAsOf !== null;
  const split = isEstimate ? `How the ${words.cloud} list prices are split` : "How your cost is split";
  return (
    <section className="results" aria-labelledby="outside-heading">
      <h2 id="outside-heading">What is not in the comparison</h2>
      <Panel title={split} wide>
        {totals.length === 0 ? (
          <p>{isEstimate ? `There is no ${words.cloud} list price to split.` : "There is no cost to split."}</p>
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
                ? `This total adds up the ${words.cloud} list prices that we found. An item without one is not in it.`
                : (words.split ?? "This total adds up the cost of each resource. It can differ a little from the total above, which adds up the cost of each service.")}{" "}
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
                `${grouped(items)} ${kindText(words, kind, items)}`,
                say(reason, words.codes.REASON, OTHER_REASON),
              ])}
              short
            />
          </>
        )}
      </Panel>
      {notAnalysed.length > 0 && (
        <Panel title="Not analysed" wide>
          <p>Costs of {words.cloud} that belong to none of the items, such as network traffic. We did not look for an AWS price.</p>
          <StackTable
            label="Not analysed"
            columns={[{ title: `${words.cloud} service` }, { title: "Cost last month", num: true }]}
            rows={notAnalysed.map(({ currency, category, amount }) => [<bdi key="name">{category}</bdi>, money(amount, currency)])}
            short
          />
        </Panel>
      )}
      {children}
    </section>
  );
}

const columns = (isEstimate: boolean, cloud: string) => [
  { title: `${cloud} resource` },
  { title: isEstimate ? `${cloud} list price, a month` : `${cloud}, last month`, num: true },
  { title: "On AWS" },
  { title: "AWS, a month", num: true },
  { title: "Compared, and what to know", wide: true },
];

/** The name of an ID like "s1/shop/web-1", and where it is. */
export function place(id: string, subscriptions: ReadonlyMap<string, string>): readonly [string, string | null] {
  const [key = "", group, ...rest] = id.split("/");
  const subscription = subscriptions.get(key);
  return subscription === undefined || rest.length === 0 ? [id, null] : [rest.join("/"), `${subscription}, ${group}`];
}

function itemRow(one: AzureItem, subscriptions: ReadonlyMap<string, string>, isEstimate: boolean, words: EstateWords) {
  const [name, where] = place(one.id, subscriptions);
  const more = one.resourcesCount - one.resources.length;
  const isStorage = one.kind === words.storageKind && one.awsOnDemand !== null;
  return [
    <>
      <bdi className="resource-name">{name}</bdi>
      <span className="cell-detail">
        {kindWords(words, one.kind)[0]}, {one.region}
      </span>
      {where !== null && (
        <span className="cell-detail">
          <bdi>{where}</bdi>
        </span>
      )}
      {one.resourcesCount > 1 && (
        <details className="more">
          <summary>{grouped(one.resourcesCount)} {words.members}</summary>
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
          {say(one.kind, words.codes.AWS_SERVICE, "AWS")}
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
          {sayAll(one.reasons, words.codes.REASON, OTHER_REASON).map((reason) => (
            <Warning key={reason}>{reason}</Warning>
          ))}
        </>
      )}
      {one.confidence === "low" && one.awsOnDemand !== null && <Warning>The AWS price has low confidence.</Warning>}
      {one.notes.length > 0 && <Sentences items={sayAll(one.notes, words.codes.NOTE, OTHER_WARNING)} />}
    </>,
  ];
}

function Items({
  move,
  subscriptions,
  words,
}: {
  readonly move: AzureMove;
  readonly subscriptions: readonly AzureSubscription[];
  readonly words: EstateWords;
}) {
  const names = new Map(subscriptions.map(({ key, name }) => [key, name]));
  const { items, itemsCount, awsOnDemand, awsSavingsPlan, withoutAwsPrice } = move;
  const isEstimate = move.azurePricesAsOf !== null;
  const title = `${words.cloud} resources and what replaces them`;
  return (
    <section className="results" aria-labelledby="items-heading">
      <h2 id="items-heading">Every item</h2>
      <Panel title={title} wide>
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
              id={`${words.code}-kind`}
              label={title}
              columns={columns(isEstimate, words.cloud)}
              items={items}
              all={itemsCount}
              order="most expensive"
              kindOf={({ kind }) => kindWords(words, kind)[1]}
              row={(one) => itemRow(one, names, isEstimate, words)}
            />
          </>
        )}
      </Panel>
    </section>
  );
}

function Places({ estate: { subscriptions, counts }, words }: { readonly estate: Estate; readonly words: EstateWords }) {
  const name = words.place.charAt(0).toUpperCase() + words.place.slice(1);
  return (
    <section className="results" aria-labelledby="subscriptions-heading">
      <h2 id="subscriptions-heading">What was read</h2>
      <div className="panels">
        <Panel title={`${name}s`} wide>
          <p>
            <Warning>{words.hidden}</Warning>
          </p>
          <StackTable
            label={`${name}s`}
            columns={[{ title: name }, { title: "Could not be read, or only in part" }, { title: "Cost" }]}
            rows={subscriptions.map(({ name: own, unread, warnings, costStatus }) => [
              <bdi key="name">{own}</bdi>,
              unread.length === 0 ? "Nothing" : <Warning key="unread">{sayAll(unread, words.codes.UNREAD, words.codes.OTHER_UNREAD).join(", ")}</Warning>,
              <>
                {costStatus === "available" ? words.codes.COST_STATUS.available : <Warning>{say(costStatus, words.codes.COST_STATUS, words.codes.OTHER_COST_STATUS)}</Warning>}
                {sayAll(warnings, words.codes.WARNING, OTHER_WARNING).map((warning) => (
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
              {Object.entries(counts).map(([kind, count]) => (
                <tr key={kind}>
                  <th scope="row">{kindWords(words, kind)[1]}</th>
                  <td>{count === 0 && isUnread(subscriptions, words.partOf?.[kind] ?? kind) ? "Not known" : grouped(count)}</td>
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
  words,
}: {
  readonly move: AzureMove;
  readonly subscriptions: readonly AzureSubscription[];
  readonly words: EstateWords;
}) {
  const sizes: ReadonlyArray<readonly [string, string, readonly string[]]> = [
    ...words.data.map(([label, field, parts]) => [label, data[field], parts] as const),
    ["Total", data.totalGb, words.data.flatMap(([, , parts]) => parts)],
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
          <Sentences items={sayAll(notPriced, words.codes.NOT_PRICED, OTHER_NOT_INCLUDED)} />
        </Panel>
      </div>
    </section>
  );
}

export function EstateResultsView({
  config,
  assessmentId,
  estate,
  words,
  extras = {},
}: {
  readonly config: AppConfig;
  readonly assessmentId: string;
  readonly estate: Estate;
  readonly words: EstateWords;
  readonly extras?: EstateExtras;
}) {
  const { label, collectedAt, targetRegion, subscriptions, move, moveUnavailable } = estate;
  return (
    <section className="results" aria-labelledby="results-heading">
      <ResultsHead config={config} assessmentId={assessmentId} reports={estate.reports} />
      <p className="results-region">
        <strong className="preview-badge">Preview</strong>
        {words.preview}
      </p>
      <p className="results-region">
        {words.cloud} estate <bdi className="account-label">{label}</bdi>, read on {TIME.format(new Date(collectedAt))} UTC. To{" "}
        <strong>{regionText(targetRegion)}</strong>
        {move !== null && `, with AWS prices of ${day(move.pricesAsOf)}`}. MigrateIQ only recommends: it changes nothing in
        your {words.place}s.
      </p>
      {subscriptions.some(({ unread }) => unread.length > 0) && (
        <Notice>
          <p>
            <strong>These results are incomplete.</strong> The script could not read everything. The list of {words.place}s
            below says what is missing.
          </p>
        </Notice>
      )}

      <Today estate={estate} words={words} extras={extras} />
      <section className="results" aria-labelledby="comparison-heading">
        <h2 id="comparison-heading">Comparison with AWS</h2>
        {move === null ? (
          <Notice>
            <p>
              <strong>There is no comparison with AWS.</strong> {say(moveUnavailable ?? "", words.codes.MOVE_UNAVAILABLE, OTHER_REASON)}{" "}
              The rest of these results is not affected.
            </p>
          </Notice>
        ) : (
          <>
            <Comparison move={move} words={words} />
            {extras.saving}
          </>
        )}
      </section>
      {move !== null && (
        <>
          <NotCompared move={move} words={words}>
            {extras.outside}
          </NotCompared>
          <Items move={move} subscriptions={subscriptions} words={words} />
        </>
      )}
      <Places estate={estate} words={words} />
      {move !== null && <Rest move={move} subscriptions={subscriptions} words={words} />}
    </section>
  );
}
