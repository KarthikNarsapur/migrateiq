/** What an AWS account has, what it costs, how to pay less and what a move costs. Every text comes from the customer's file. */

import { useState } from "react";
import type { AppConfig } from "../config";
import type { AwsAccount, AwsCost, CostRow, CountName, MoreCountName, UnreadPart } from "../api/awsAccount";
import { AwsMoveView, EstimateTile } from "./AwsMoveView";
import { regionName, Sentences, Tile, TileNote } from "./AwsParts";
import { AwsSavingsView, SavingLimits, SavingTile } from "./AwsSavingsView";
import { grouped } from "./format";
import { Notice } from "./Notice";
import { ResultsHead } from "./ResultsHead";
import { money, PAGE_SIZE, Pager, Panel, TableScroll } from "./ResultsView";
import { Tabs, type Tab } from "./Tabs";

const COUNTS: ReadonlyArray<readonly [string, CountName | MoreCountName]> = [
  ["Servers (EC2)", "servers"],
  ["Disks (EBS)", "disks"],
  ["Databases (RDS and Aurora)", "databases"],
  ["Buckets (S3)", "buckets"],
  ["Savings Plans and Reserved Instances", "commitments"],
  ["Load balancers", "load_balancers"],
  ["NAT gateways", "nat_gateways"],
  ["Elastic IP addresses", "addresses"],
  ["Snapshots", "snapshots"],
  ["File systems (EFS)", "file_systems"],
];

const PART_TEXT: Record<UnreadPart, string> = {
  servers: "servers",
  disks: "disks",
  cpu: "CPU use",
  memory: "memory use",
  databases: "databases",
  buckets: "buckets",
  commitments: "Savings Plans and Reserved Instances",
  load_balancers: "load balancers",
  nat_gateways: "NAT gateways",
  addresses: "Elastic IP addresses",
  snapshots: "snapshots",
  file_systems: "file systems (EFS)",
  traffic: "traffic of load balancers and NAT gateways",
};

const NO_COST: Record<Exclude<AwsCost["status"], "available">, string> = {
  not_enabled:
    "Cost Explorer was never opened in this account. Open it once in the AWS console, give AWS a few days to prepare the data, then run the script again.",
  denied:
    "The sign-in that ran the script may not see costs. Ask your AWS administrator for access to billing information and the permission ce:GetCostAndUsage, then run the script again.",
  no_data: "Cost Explorer had no costs for the last full month. If the account is new, run the script again next month.",
  error: "The script could not read the costs. Run it again to try once more.",
};

export const MONTH = new Intl.DateTimeFormat("en-GB", { month: "long", year: "numeric", timeZone: "UTC" });
export const TIME = new Intl.DateTimeFormat("en-GB", { dateStyle: "medium", timeStyle: "short", timeZone: "UTC" });

const percent = (value: number | null): string => (value === null ? "—" : value.toFixed(1));

/** The Regions with the same unread parts together: a missing permission is missing everywhere. */
function unreadGroups(unread: AwsAccount["unread"]): ReadonlyArray<readonly [string, readonly string[]]> {
  const groups = new Map<string, string[]>();
  for (const { region, parts } of unread) {
    const words = parts.map((part) => PART_TEXT[part]).join(", ");
    groups.set(words, [...(groups.get(words) ?? []), region]);
  }
  return [...groups];
}

const isZero = ({ amount }: CostRow): boolean => /^-?0\.00$/.test(amount);

export function CostTable({
  title,
  column,
  rows,
  currency,
}: {
  readonly title: string;
  readonly column: string;
  readonly rows: readonly CostRow[];
  readonly currency: string;
}) {
  const zeros = rows.filter(isZero);
  const others = rows.filter((row) => !isZero(row));
  return (
    <Panel title={title}>
      {rows.length === 0 ? (
        <p className="muted">There is nothing to show.</p>
      ) : others.length > 0 && (
        <table className="data-table cost-table">
          <thead>
            <tr>
              <th scope="col">{column}</th>
              <th scope="col" className="num">
                Cost
              </th>
            </tr>
          </thead>
          <tbody>
            {others.map(({ name, amount }, index) => (
              <tr key={index}>
                <th scope="row">
                  <bdi>{name}</bdi>
                </th>
                <td className="num">{money(amount, currency)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {zeros.length > 0 && (
        <details className="more">
          <summary>
            {others.length === 0 ? zeros.length : `${zeros.length} ${zeros.length === 1 ? "other" : "others"}`}{" "}
            with {money("0.00", currency)}
          </summary>
          <Sentences items={zeros.map(({ name }) => <bdi key={name}>{name}</bdi>)} />
        </details>
      )}
    </Panel>
  );
}

/** The rest of the cost, what there is, and the servers. */
function YourAccount({ account, month }: { readonly account: AwsAccount; readonly month: string }) {
  const { unread, counts, cost, servers } = account;
  const [page, setPage] = useState(0);
  const noServersRead = unread.some(({ parts }) => parts.includes("servers"));
  return (
    <section className="results" aria-labelledby="account-heading">
      <h2 id="account-heading">What you have today</h2>
      {cost.status === "available" && (
        <dl className="tiles">
          <Tile title={`Credits, ${month}`} value={cost.credits === null ? "None listed" : money(cost.credits, cost.currency)}>
            <TileNote>Not taken off the total. Credits run out.</TileNote>
          </Tile>
          {cost.netTotal !== null && (
            <Tile title={`Total after your discounts, ${month}`} value={money(cost.netTotal, cost.currency)}>
              <TileNote>After negotiated discounts, before credits</TileNote>
            </Tile>
          )}
        </dl>
      )}
      <div className="panels">
        <Panel title="What is in the account">
          <table className="key-values">
            <tbody>
              {COUNTS.map(([name, key]) => {
                const number = counts[key];
                return (
                  number !== undefined && (
                    <tr key={key}>
                      <th scope="row">{name}</th>
                      <td>{grouped(number)}</td>
                    </tr>
                  )
                );
              })}
            </tbody>
          </table>
        </Panel>

        {cost.status === "available" && (
          <>
            <CostTable
              title={`Cost by service, ${month}`}
              column="Service"
              rows={cost.byService}
              currency={cost.currency}
            />
            <CostTable
              title={`Cost by Region, ${month}`}
              column="Region"
              rows={cost.byRegion.map((row) => ({ ...row, name: regionName(row.name) }))}
              currency={cost.currency}
            />
          </>
        )}

        <Panel title="Servers" wide>
          {servers.length === 0 ? (
            <p>{noServersRead ? "No servers in the Regions that could be read." : "This account has no servers."}</p>
          ) : (
            <>
              <TableScroll label="Servers">
                <table className="data-table servers-table">
                  <thead>
                    <tr>
                      <th scope="col">Name</th>
                      <th scope="col">Region</th>
                      <th scope="col">Instance type</th>
                      <th scope="col" className="num">
                        CPU average (%)
                      </th>
                      <th scope="col" className="num">
                        CPU peak (%)
                      </th>
                      <th scope="col">State</th>
                      <th scope="col">Platform</th>
                      <th scope="col">ID</th>
                    </tr>
                  </thead>
                  <tbody>
                    {servers.slice(page * PAGE_SIZE, (page + 1) * PAGE_SIZE).map((server) => (
                      <tr key={server.id}>
                        <td className="cell-name">
                          <bdi>{server.name ?? "—"}</bdi>
                        </td>
                        <td>{server.region}</td>
                        <td>
                          <span className="lp-chip">{server.type}</span>
                        </td>
                        <td className="num">{percent(server.cpuAverage)}</td>
                        <td className="num">{percent(server.cpuP95)}</td>
                        <td>{server.state}</td>
                        <td>{server.platform}</td>
                        <td>{server.id}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </TableScroll>
              {counts.servers > servers.length && (
                <p>
                  Showing the first {grouped(servers.length)} of {grouped(counts.servers)} servers.
                </p>
              )}
              <p className="muted">
                CPU use is from the last 14 days before the script ran. The peak is the level that 95% of the
                hourly maximums did not exceed. A dash means that there is no data, for example because the server
                is stopped.
              </p>
              <Pager page={page} pages={Math.ceil(servers.length / PAGE_SIZE)} onPage={setPage} />
            </>
          )}
        </Panel>
      </div>
    </section>
  );
}

export function AwsResultsView({
  config,
  assessmentId,
  account,
}: {
  readonly config: AppConfig;
  readonly assessmentId: string;
  readonly account: AwsAccount;
}) {
  const { label, collectedAt, unread, cost, savings, move } = account;
  const month = cost.status === "available" ? MONTH.format(new Date(`${cost.month}-01T00:00:00Z`)) : "";
  const tabs: readonly Tab[] = [
    {
      id: "savings",
      title: "Savings",
      content: <AwsSavingsView account={account} month={month} />,
    },
    // Without a move that was asked for there is nothing to say.
    ...(move !== null || account.moveUnavailable !== null
      ? [{ id: "move", title: "Move", content: <AwsMoveView move={move} unavailable={account.moveUnavailable} /> }]
      : []),
    { id: "account", title: "Your account", content: <YourAccount account={account} month={month} /> },
  ];
  return (
    <section className="results" aria-labelledby="results-heading">
      <ResultsHead config={config} assessmentId={assessmentId} reports={account.reports} />
      <p className="results-region">
        AWS account <bdi className="account-label">{label}</bdi>, read on {TIME.format(new Date(collectedAt))} UTC.
        MigrateIQ only recommends: it changes nothing in your account.
      </p>

      {unread.length > 0 && (
        <Notice>
          <p>
            <strong>These results are incomplete.</strong> The script could not read:
          </p>
          <ul className="unread">
            {unreadGroups(unread).map(([words, regions]) => (
              <li key={words}>
                <strong>{regions.join(", ")}</strong>: {words}
              </li>
            ))}
          </ul>
          <p>
            What is there is missing from the counts and lists below. Check the permissions of the
            sign-in you used, then run the script again. For a connected account, compare the policy of
            its role with the one shown when you connect an account.
          </p>
        </Notice>
      )}

      {cost.status !== "available" && (
        <Notice>
          <p>
            <strong>Your real cost is not available.</strong> {NO_COST[cost.status]}
          </p>
          {(savings !== null || move !== null) && (
            <p>Savings then use AWS list prices, and a move has no estimate.</p>
          )}
        </Notice>
      )}
      {(cost.status === "available" || savings !== null || move !== null) && (
        <dl className="tiles">
          {cost.status === "available" && (
            <Tile title={`Total cost, ${month}`} value={cost.total === null ? "Not known" : money(cost.total, cost.currency)} main>
              <TileNote>Before credits, refunds and taxes</TileNote>
            </Tile>
          )}
          {savings !== null && <SavingTile savings={savings} cost={cost} />}
          {move !== null && <EstimateTile move={move} />}
        </dl>
      )}
      {savings !== null && <SavingLimits savings={savings} />}

      <Tabs label="Parts of the results" tabs={tabs} />
    </section>
  );
}
