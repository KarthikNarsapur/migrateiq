/** A minimal history router: three paths, no dependency. */

import { useEffect, useState } from "react";
import { UUID } from "./api/assessments";

export const CALLBACK_PATH = "/auth/callback";

export type Route =
  | { readonly name: "upload" }
  | { readonly name: "assessment"; readonly assessmentId: string };

export function parseRoute(pathname: string): Route {
  const match = /^\/assessments\/([^/]+)$/.exec(pathname);
  if (match?.[1] && UUID.test(match[1])) return { name: "assessment", assessmentId: match[1] };
  return { name: "upload" };
}

export function pathFor(route: Route): string {
  return route.name === "assessment" ? `/assessments/${route.assessmentId}` : "/";
}

export function navigate(route: Route, replace = false): void {
  const path = pathFor(route);
  if (replace) window.history.replaceState(null, "", path);
  else window.history.pushState(null, "", path);
  window.dispatchEvent(new PopStateEvent("popstate"));
}

export function useRoute(): Route {
  const [route, setRoute] = useState<Route>(() => parseRoute(window.location.pathname));
  useEffect(() => {
    const onPop = (): void => setRoute(parseRoute(window.location.pathname));
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);
  return route;
}
