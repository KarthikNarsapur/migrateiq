/**
 * The page of a migration option that is not available yet, laid out like the On-Prem to AWS overview
 * and sharing its steps and outcomes (OverviewScreen.tsx), in their planned wording. How the
 * inventory will be exported, and in which format, is not decided: nothing here may name a tool, a
 * format, a limit, a region or a date.
 */

import { ArrowRightIcon, CoinIcon, SheetIcon } from "../landing/icons";
import { RouteLink } from "../shell/RouteLink";
import { Items, RESULTS, Steps, STEPS, type PlanItem } from "./OverviewScreen";

const SUPPLY = [
  {
    title: "An inventory of your servers",
    text: "The servers you want to move. The inventory format, and the tool that exports it, are not decided yet.",
    icon: <SheetIcon />,
  },
  {
    title: "Your current monthly cost",
    text: "One figure for all the servers in the inventory.",
    icon: <CoinIcon />,
  },
];

const planned = (items: readonly PlanItem[]) => items.map((item) => ({ ...item, text: item.planned }));

export function PlannedScreen({ label, source }: { readonly label: string; readonly source: string }) {
  return (
    <div className="start">
      <header className="start-hero">
        <h1>{label}</h1>
        <p className="planned-badge">Coming soon</p>
        <p>
          This option will turn an inventory of your {source} servers into an AWS migration plan: a
          suitable EC2 instance type for each server, the monthly cost on AWS, and a comparison with
          what you pay today.
        </p>
      </header>

      <section className="lp-card planned-card" aria-labelledby="planned-heading">
        <h2 id="planned-heading">Not available yet</h2>
        <p>
          No assessment can be started here. <span className="nowrap">On-Prem</span> to AWS works today.
        </p>
        <RouteLink to={{ name: "overview" }} className="lp-btn btn-secondary">
          Go to On-Prem to AWS
          <ArrowRightIcon className="icon icon-sm" />
        </RouteLink>
      </section>

      <Steps items={planned(STEPS)} />

      <div className="overview-grid">
        <section className="lp-card" aria-labelledby="supply-heading">
          <h2 id="supply-heading">What you will supply</h2>
          <ul className="side-list">
            <Items items={SUPPLY} />
          </ul>
        </section>
        <section className="lp-card" aria-labelledby="get-heading">
          <h2 id="get-heading">What you will get</h2>
          <ul className="side-list">
            <Items items={planned(RESULTS)} />
          </ul>
        </section>
      </div>
    </div>
  );
}
