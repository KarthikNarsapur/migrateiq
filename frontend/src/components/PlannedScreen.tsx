import { ArrowRightIcon } from "../landing/icons";
import { RouteLink } from "../shell/RouteLink";

/**
 * The page of a migration option that does not exist yet. What the option will need, do or produce
 * is not decided, so nothing here may say so.
 */
export function PlannedScreen({ label, source }: { readonly label: string; readonly source: string }) {
  return (
    <div className="start">
      <header className="start-hero">
        <h1>{label}</h1>
        <p className="planned-badge">Coming soon</p>
        <p>This option is for moving from {source} to AWS.</p>
      </header>
      <section className="lp-card planned-card" aria-labelledby="planned-heading">
        <h2 id="planned-heading">Not available yet</h2>
        <p>No assessment can be started here. On-Prem to AWS works today.</p>
        <RouteLink to={{ name: "overview" }} className="lp-btn btn-secondary">
          Go to On-Prem to AWS
          <ArrowRightIcon className="icon icon-sm" />
        </RouteLink>
      </section>
    </div>
  );
}
