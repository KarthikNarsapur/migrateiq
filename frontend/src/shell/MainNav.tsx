/**
 * The menu inside the sidebar (navigation.tsx holds its contents), built as disclosures: real
 * buttons with aria-expanded and aria-controls, plain lists and links, no menu roles.
 *
 * An option is a link to its own page plus a separate button for its list, so the link stays a link
 * and the list can be closed without leaving the page.
 */

import { useState, type MouseEvent } from "react";
import { ChevronIcon } from "../landing/icons";
import { navigate, pathFor, type Route } from "../router";
import { isPlainClick } from "./plainClick";
import type { OptionId } from "../tracker/tracker";
import { NAV_OPTIONS, type NavOption } from "./navigation";

export interface MainNavProps {
  readonly route: Route;
  /** The option of the assessment on the page. Null when there is none, or while its kind is not known. */
  readonly assessmentOption: OptionId | null;
  /** The sidebar is narrowed to icons: the lists do not fit and stay closed. */
  readonly rail: boolean;
  /** The options with an assessment that runs: labelled on every page, open or closed. */
  readonly running: readonly string[];
  /** Give the sidebar its full width back. */
  readonly onWiden: () => void;
  /** A link was followed, the one of the current page included. */
  readonly onFollow: () => void;
}

/** Whether the option holds this route. Assessments share one route. */
function holds(option: NavOption, route: Route, assessmentOption: OptionId | null): boolean {
  return route.name === "assessment" ? option.id === assessmentOption : option.routes.includes(route.name);
}

export function MainNav({ route, assessmentOption, rail, running, onWiden, onFollow }: MainNavProps) {
  const path = pathFor(route);
  const holding = NAV_OPTIONS.filter((option) => holds(option, route, assessmentOption)).map(({ id }) => id);
  const [opened, setOpened] = useState<readonly string[]>(holding);
  // Another page was opened, from anywhere, or it is now known what the page is about: show where it is in the menu.
  const place = [path, ...holding].join(" ");
  const [shownPlace, setShownPlace] = useState(place);
  if (shownPlace !== place) {
    setShownPlace(place);
    setOpened([...new Set([...opened, ...holding])]);
  }

  function expand(id: string): void {
    setOpened((ids) => (ids.includes(id) ? ids : [...ids, id]));
    if (rail) onWiden();
  }

  function toggle(id: string): void {
    if (opened.includes(id)) setOpened(opened.filter((other) => other !== id));
    else expand(id);
  }

  function follow(event: MouseEvent<HTMLAnchorElement>, option: NavOption, to: Route): void {
    if (!isPlainClick(event)) return;
    event.preventDefault();
    expand(option.id);
    onFollow();
    if (pathFor(to) !== path) navigate(to);
  }

  return (
    <nav aria-label="Main" className="app-nav">
      <ul>
        {NAV_OPTIONS.map((option) => {
          const expanded = !rail && opened.includes(option.id);
          const listId = `nav-${option.id}`;
          const mine = holding.includes(option.id);
          const isCurrent = (to: Route): boolean => pathFor(to) === path;
          const entryIsCurrent = option.entries.some((e) => e.route !== null && isCurrent(e.route));
          // The option stands in for a page in its area that no visible entry names.
          const inArea = mine && !(entryIsCurrent && expanded);
          const runs = running.includes(option.id);
          const label = (
            <>
              <span className={rail ? "visually-hidden" : "app-nav-label"}>{option.label}</span>
              {runs && " "}
              {runs && <span className="app-nav-badge app-nav-running">Running</span>}
            </>
          );
          const title = rail ? `${option.label}${runs ? " (running)" : ""}` : undefined;
          return (
            <li key={option.id}>
              <div className="app-nav-row">
                <a
                  href={pathFor(option.overview)}
                  className="app-nav-link"
                  aria-current={!inArea ? undefined : pathFor(option.overview) === path ? "page" : "true"}
                  title={title}
                  onClick={(event) => follow(event, option, option.overview)}
                >
                  {option.icon}
                  {label}
                </a>
                {!rail && (
                  <button
                    type="button"
                    className="app-nav-toggle"
                    aria-label={`${option.label} menu`}
                    aria-expanded={expanded}
                    aria-controls={listId}
                    onClick={() => toggle(option.id)}
                  >
                    <ChevronIcon className="icon icon-sm app-nav-chevron" />
                  </button>
                )}
              </div>
              <ul id={listId} className="app-nav-entries" aria-label={option.label} hidden={!expanded}>
                {option.entries.map(({ label: name, route: to }) => (
                  <li key={name}>
                    {to === null ? (
                      <span className="app-nav-link app-nav-soon">
                        {name} <span className="app-nav-badge">Coming soon</span>
                      </span>
                    ) : (
                      <a
                        href={pathFor(to)}
                        className="app-nav-link"
                        aria-current={isCurrent(to) ? "page" : undefined}
                        onClick={(event) => follow(event, option, to)}
                      >
                        {name}
                      </a>
                    )}
                  </li>
                ))}
              </ul>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}
