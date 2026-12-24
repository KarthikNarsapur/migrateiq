/** What a move to another AWS Region or account costs. Every name comes from the customer's file. */

import type { Blocker, Move, MoveService } from "../api/awsAdvice";
import { regionText } from "../regions";
import { Cut, counted, day, regionList, RegionCell, Sentences, StackTable, Tile, TileNote, usd, Warning } from "./AwsParts";
import {
  BILL_WARNING,
  BLOCKER,
  BLOCKER_NOTE,
  COMMITMENT,
  databaseText,
  ESTIMATE_GAP,
  ESTIMATE_NOTE,
  ESTIMATE_UNAVAILABLE,
  MOST_NOT_ESTIMATED,
  ITEM_NOTE,
  LEFT_OUT,
  MOVE_UNAVAILABLE,
  NOT_INCLUDED,
  NOT_PRICED,
  OTHER_BLOCKER,
  OTHER_COMMITMENT,
  OTHER_LEFT_OUT,
  OTHER_NOTE,
  OTHER_NOT_INCLUDED,
  OTHER_PLAN,
  OTHER_REASON,
  OTHER_SERVICE,
  OTHER_SYSTEM,
  OTHER_TIE,
  OTHER_WARNING,
  PLAN,
  say,
  sayAll,
  SERVICE,
  SYSTEM,
  TIED_TO,
} from "./awsWords";
import { comparedWithToday, grouped, isAboveZero, isHalfOrMore } from "./format";
import { Notice } from "./Notice";
import { Panel } from "./ResultsView";

const things = (count: number): string => `${grouped(count)} ${count === 1 ? "item" : "items"}`;

function blockerRow({ kind, region, name, detail, resources, resourcesCount, alternative, notes }: Blocker) {
  // The system of a server is a code of AWS; the others are a database engine and how it runs.
  const about = kind === "server_type" || detail.startsWith("RunInstances") ? say(detail, SYSTEM, OTHER_SYSTEM) : databaseText(detail);
  const more = resourcesCount - resources.length;
  return [
    <>
      <bdi className="resource-name">{name}</bdi>
      <span className="cell-detail">
        {say(kind, BLOCKER, OTHER_BLOCKER)}
        {about !== "" && (
          <>
            , <bdi>{about}</bdi>
          </>
        )}
      </span>
    </>,
    <RegionCell key="region" region={region} />,
    <details key="resources" className="more">
      <summary>{things(resourcesCount)}</summary>
      <Sentences
        items={[
          ...resources.map((one) => <bdi key={one}>{one}</bdi>),
          ...(more > 0 ? [`and ${grouped(more)} more`] : []),
        ]}
      />
    </details>,
    <>
      {alternative === null ? "We found none to suggest" : <bdi className="lp-chip">{alternative}</bdi>}
      {sayAll(notes, BLOCKER_NOTE, OTHER_WARNING).map((note) => (
        <Warning key={note}>{note}</Warning>
      ))}
    </>,
  ];
}

const serviceRow = (one: MoveService) => [
  say(one.service, SERVICE, OTHER_SERVICE),
  <RegionCell key="region" region={one.region} />,
  usd(one.realToday, "Not known"),
  <>
    {usd(one.estimatedTarget, "Not known")}
    {one.estimatedTarget === null ? (
      <span className="cell-detail">{say(one.estimateGap ?? "", ESTIMATE_GAP, OTHER_REASON)}</span>
    ) : (
      sayAll(one.estimateNotes, ESTIMATE_NOTE, OTHER_WARNING).map((note) => <Warning key={note}>{note}</Warning>)
    )}
  </>,
  usd(one.listToday, "Not priced"),
  usd(one.listTarget, "Not priced"),
  <>
    {grouped(one.compared)} of {grouped(one.compared + one.notCompared)}
  </>,
];

/** The estimate as a whole, or why there is none. An amount for the smaller part of the cost would mislead. */
function wholeEstimate({ estimate, estimateUnavailable, services }: Move): { readonly estimate: Move["estimate"]; readonly why: string } {
  if (estimate === null || estimate.target === null) {
    return {
      estimate: null,
      why:
        estimateUnavailable === null
          ? "The cost by service in the Move tab says why."
          : say(estimateUnavailable, ESTIMATE_UNAVAILABLE, OTHER_REASON),
    };
  }
  const today = (rows: readonly MoveService[]): string[] => rows.flatMap(({ realToday }) => realToday ?? []);
  const covers = isHalfOrMore(today(services.filter((one) => one.estimatedTarget !== null)), today(services));
  return covers ? { estimate, why: "" } : { estimate: null, why: MOST_NOT_ESTIMATED };
}

/** What the move adds to the summary: the estimate, with all that can make it wrong. */
export function EstimateTile({ move }: { readonly move: Move }) {
  const { estimate, why } = wholeEstimate(move);
  const { listTarget, targetRegion, regionsLeftOut, notIncluded, billWarnings, bill } = move;
  const left = regionsLeftOut.length;
  const warnings = [
    ...sayAll(estimate?.notes ?? [], ESTIMATE_NOTE, OTHER_WARNING),
    ...(estimate !== null && estimate.notEstimated > 0
      ? [
          estimate.notEstimated === 1
            ? "1 row of the cost by service has no estimate and is not in here."
            : `${grouped(estimate.notEstimated)} rows of the cost by service have no estimate and are not in here.`,
        ]
      : []),
    ...(bill !== null && bill.notAnalysed !== null && isAboveZero(bill.notAnalysed)
      ? [`${usd(bill.notAnalysed, "Not known")} of your bill is not in this comparison.`]
      : []),
    ...(left > 0 ? [`${grouped(left)} ${left === 1 ? "Region is" : "Regions are"} not in here. The Move tab says why.`] : []),
    ...(estimate !== null && notIncluded.length > 0
      ? ["Some costs at the target and of the move are not in here. The Move tab lists them."]
      : []),
    ...sayAll(billWarnings, BILL_WARNING, OTHER_WARNING),
  ];
  return (
    <Tile title="Estimate at the target, a month" value={usd(estimate?.target ?? null, "Not known")}>
      <TileNote>In {regionText(targetRegion)}</TileNote>
      {estimate === null && <TileNote>{why}</TileNote>}
      {estimate === null && listTarget !== null && (
        <TileNote>
          At AWS list prices: <strong>{usd(listTarget, "Not priced")}</strong>, for what has a price in both Regions
        </TileNote>
      )}
      {estimate !== null && estimate.today !== null && estimate.target !== null && (
        <TileNote>{comparedWithToday(estimate.today, estimate.target)}, for the same things</TileNote>
      )}
      {[...new Set(warnings)].map((warning) => (
        <TileNote key={warning}>
          <Warning>{warning}</Warning>
        </TileNote>
      ))}
    </Tile>
  );
}

function Figures({ move }: { readonly move: Move }) {
  const { services, listToday, listTarget } = move;
  const { estimate, why } = wholeEstimate(move);
  const notCompared = services.reduce((sum, one) => sum + one.notCompared, 0);
  return (
    <dl className="tiles">
      <Tile title="The same things today, a month" value={usd(estimate?.today ?? null, "Not known")}>
        <TileNote>{estimate === null ? why : "From your bill, before credits"}</TileNote>
      </Tile>
      <Tile title="AWS list price at the target, a month" value={usd(listTarget, "Not priced")}>
        <TileNote>{usd(listToday, "Not priced")} at list price today</TileNote>
        {notCompared > 0 && (
          <TileNote>
            <Warning>Without {things(notCompared)} that we could not price on both sides</Warning>
          </TileNote>
        )}
      </Tile>
    </dl>
  );
}

function OneTimeCost({ move }: { readonly move: Move }) {
  const { data, transferTotal, bothSides } = move;
  const buckets = move.bucketsNotMeasured + move.bucketsWithoutRegion;
  const unpriced = data.filter((one) => one.transferCost === null && one.transferStatus !== "same_region").length;
  const transferIsFree = data.length > 0 && data.every((one) => one.transferStatus === "same_region");
  return (
    <Panel title="Data to move and one-time cost" wide>
      <p>You pay these once, not every month.</p>
      <dl className="tiles">
        <Tile
          title="Data transfer between Regions"
          value={transferIsFree ? "No charge" : usd(transferTotal, "Not priced")}
        >
          <TileNote>{transferIsFree ? "The data stays in one Region" : "For one full copy, at list price"}</TileNote>
          {unpriced > 0 && transferTotal !== null && (
            <TileNote>
              <Warning>
                Without {grouped(unpriced)} {unpriced === 1 ? "Region" : "Regions"} that we could not price
              </Warning>
            </TileNote>
          )}
        </Tile>
        <Tile
          title={`Both sides for ${grouped(bothSides.days)} ${bothSides.days === 1 ? "day" : "days"}`}
          value={usd(bothSides.cost, "Not priced")}
        >
          <TileNote>What the new side costs in that time, at list price</TileNote>
          {bothSides.notPriced > 0 && bothSides.cost !== null && (
            <TileNote>
              <Warning>Without {things(bothSides.notPriced)} that we could not price</Warning>
            </TileNote>
          )}
        </Tile>
      </dl>
      {data.length > 0 && (
        <StackTable
          label="Data to move"
          columns={[
            { title: "From Region" },
            { title: "Disks (GB)", num: true },
            { title: "Databases (GB)", num: true },
            { title: "Buckets (GB)", num: true },
            { title: "EFS (GB)", num: true },
            { title: "Total (GB)", num: true },
            { title: "Transfer cost", num: true },
          ]}
          rows={data.map((one) => [
            <RegionCell key="region" region={one.region} />,
            grouped(one.disksGb),
            grouped(one.databasesGb),
            grouped(one.bucketsGb),
            one.fileSystemsGb === null ? "Not known" : grouped(one.fileSystemsGb),
            <>
              <strong>{grouped(one.totalGb)}</strong>
              {one.unknownSizes > 0 && <Warning>Without {things(one.unknownSizes)} of unknown size</Warning>}
            </>,
            one.transferStatus === "same_region" ? "No charge" : usd(one.transferCost, "Not priced"),
          ])}
        />
      )}
      {buckets > 0 && (
        <p>
          <Warning>
            {counted(buckets, "bucket")} {buckets === 1 ? "is" : "are"} not in these sizes, because the size or the
            Region is not known.
          </Warning>
        </p>
      )}
    </Panel>
  );
}

function Commitments({ move: { commitments, commitmentsCount } }: { readonly move: Move }) {
  return (
    <Panel title="Commitments that may not move" wide>
      {commitments.length === 0 ? (
        <p>We found no Savings Plan or reservation in the file that is tied to the old side.</p>
      ) : (
        <>
          <p>You may go on paying for these until they end. That cost is not in any figure here.</p>
          <Cut shown={commitments.length} all={commitmentsCount} order="first" />
          <StackTable
            label="Commitments that may not move"
            columns={[{ title: "Commitment" }, { title: "Region" }, { title: "Payment" }, { title: "Ends" }, { title: "Why it may not move" }]}
            rows={commitments.map((one) => [
              <>
                <bdi className="resource-name">{one.kind === "savings_plan" ? say(one.description, PLAN, OTHER_PLAN) : one.description}</bdi>
                <span className="cell-detail">
                  {say(one.kind, COMMITMENT, OTHER_COMMITMENT)}
                  {one.count !== null && `, ${grouped(one.count)}`}
                  {one.product !== null && (
                    <>
                      , <bdi>{one.product}</bdi>
                    </>
                  )}
                </span>
              </>,
              one.region === null ? "All Regions" : <RegionCell key="region" region={one.region} />,
              <>
                <bdi>{one.payment}</bdi>
                {one.hourly !== null && <span className="cell-detail">USD {grouped(one.hourly)} an hour</span>}
              </>,
              one.endsAt === null ? "Not known" : day(one.endsAt),
              sayAll(one.tiedTo, TIED_TO, OTHER_TIE).join(" ") || OTHER_TIE,
            ])}
          />
        </>
      )}
    </Panel>
  );
}

function Bill({ bill }: { readonly bill: NonNullable<Move["bill"]> }) {
  return (
    <Panel title="The rest of your bill">
      <details className="more">
        <summary>Show the amounts</summary>
        <table className="key-values">
          <tbody>
            <tr>
              <th scope="row">Whole bill, {bill.afterDiscounts ? "after your discounts" : "before any discounts"}</th>
              <td>{usd(bill.total, "Not known")}</td>
            </tr>
            <tr>
              <th scope="row">In Regions that do not move</th>
              <td>{usd(bill.staying, "Not known")}</td>
            </tr>
            <tr>
              <th scope="row">Services that we did not compare</th>
              <td>{usd(bill.notAnalysed, "Not known")}</td>
            </tr>
          </tbody>
        </table>
        {bill.rows.length > 0 && (
          <>
            <p>
              <strong>Services that we did not compare</strong>
            </p>
            <Cut shown={bill.rows.length} all={bill.count} order="largest" />
            <StackTable
              label="Services that we did not compare"
              columns={[{ title: "Service" }, { title: "Region" }, { title: "Cost", num: true }]}
              rows={bill.rows.map((one) => [
                <bdi key="service">{one.service}</bdi>,
                <RegionCell key="region" region={one.region} />,
                usd(one.amount, "Not known"),
              ])}
            />
          </>
        )}
      </details>
    </Panel>
  );
}

function MoveFigures({ move }: { readonly move: Move }) {
  const gaps = [
    ...move.notPriced.map(({ service, reason, count }) => [counted(count, service), say(reason, NOT_PRICED, OTHER_REASON)]),
    ...move.itemNotes.map(({ service, note, count }) => [counted(count, service), say(note, ITEM_NOTE, OTHER_NOTE)]),
  ];
  return (
    <>
      <p className="results-region">
        To <strong>{regionText(move.targetRegion)}</strong>, in {move.account === "same" ? "the same" : "another"} AWS
        account. From {regionList(move.sourceRegions)}. AWS prices of {day(move.pricesAsOf)}.
      </p>
      {move.regionsLeftOut.length > 0 && (
        <Notice>
          <p>
            <strong>Some Regions are not in this comparison.</strong>
          </p>
          <Sentences
            items={move.regionsLeftOut.map(
              ({ region, reason }) => `${regionText(region)}: ${say(reason, LEFT_OUT, OTHER_LEFT_OUT)}.`,
            )}
          />
        </Notice>
      )}
      <Panel title="What cannot move as it is" wide>
        {move.blockers.length === 0 ? (
          <p>We found nothing that the target Region does not offer. We compared the price lists of AWS only.</p>
        ) : (
          <>
            <p>
              <Warning>
                AWS does not list these in the target Region. Choose another type for them before you move. An
                alternative has at least the same vCPUs and memory, but it can be an older or slower type.
              </Warning>
            </p>
            <Cut shown={move.blockers.length} all={move.blockersCount} order="first" />
            <StackTable
              label="What cannot move as it is"
              columns={[{ title: "Type today" }, { title: "Region" }, { title: "Used by" }, { title: "Closest alternative" }]}
              rows={move.blockers.map(blockerRow)}
              short
            />
          </>
        )}
      </Panel>
      <Figures move={move} />
      {move.billWarnings.length > 0 && (
        <Notice>
          <Sentences items={sayAll(move.billWarnings, BILL_WARNING, OTHER_WARNING)} />
        </Notice>
      )}
      <div className="panels">
        <Panel title="Cost by service, a month" wide>
          <StackTable
            label="Cost by service, a month"
            columns={[
              { title: "Service" },
              { title: "From Region" },
              { title: "Your cost today", num: true },
              { title: "Estimate at the target", num: true },
              { title: "List price today", num: true },
              { title: "List price at the target", num: true },
              { title: "Items priced", num: true },
            ]}
            rows={move.services.map(serviceRow)}
          />
          <p className="muted">
            The estimate is your cost today, changed by the same ratio as the list prices. It assumes that you get the
            same discounts at the target. List prices count only what has a price in both Regions.
          </p>
        </Panel>
        <OneTimeCost move={move} />
        <Commitments move={move} />
        {move.bill !== null && <Bill bill={move.bill} />}
        <Panel title="Also needed, and not in any figure" wide={move.bill === null}>
          <Sentences items={sayAll(move.notIncluded, NOT_INCLUDED, OTHER_NOT_INCLUDED)} />
        </Panel>
        {gaps.length > 0 && (
          <Panel title="What to know about single items" wide>
            <StackTable label="What to know about single items" columns={[{ title: "Items" }, { title: "What to know" }]} rows={gaps} />
          </Panel>
        )}
      </div>
    </>
  );
}

export function AwsMoveView({ move, unavailable }: { readonly move: Move | null; readonly unavailable: string | null }) {
  return (
    <section className="results" aria-labelledby="move-heading">
      <h2 id="move-heading">What a move costs</h2>
      {move !== null ? (
        <MoveFigures move={move} />
      ) : (
        <Notice>
          <p>
            <strong>There is no comparison to show.</strong> {say(unavailable ?? "", MOVE_UNAVAILABLE, OTHER_REASON)}
          </p>
        </Notice>
      )}
    </section>
  );
}
