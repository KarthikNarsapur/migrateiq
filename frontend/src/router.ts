/**
 * A minimal history router, no dependency.
 *
 *   /                     the On-Prem to AWS overview, where a signed-in visitor lands
 *   /on-prem/new          upload an inventory
 *   /assessments/<uuid>   one assessment
 *
 * Any other path shows the overview: nothing from the URL is used unless it matches exactly.
 */

import { useEffect, useState } from "react";
import { UUID } from "./api/assessments";

export const CALLBACK_PATH = "/auth/callback";

const UPLOAD_PATH = "/on-prem/new";

export type Route =
  | { readonly name: "overview" }
  | { readonly name: "upload" }
  | { readonly name: "assessment"; readonly assessmentId: string };

export function parseRoute(pathname: string): Route {
  const match = /^\/assessments\/([^/]+)$/.exec(pathname);
  if (match?.[1] && UUID.test(match[1])) return { name: "assessment", assessmentId: match[1] };
  return { name: pathname === UPLOAD_PATH ? "upload" : "overview" };
}

export function pathFor(route: Route): string {
  switch (route.name) {
    case "overview":
      return "/";
    case "upload":
      return UPLOAD_PATH;
    case "assessment":
      return `/assessments/${route.assessmentId}`;
  }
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
