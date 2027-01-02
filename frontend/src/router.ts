/**
 * A minimal history router, no dependency.
 *
 *   /                     the On-Prem to AWS overview, where a signed-in visitor lands
 *   /on-prem/new          upload an inventory
 *   /on-prem/history      the server list assessments of the last 7 days
 *   /aws-to-aws           collect and upload the inventory of an AWS account
 *   /aws-to-aws/history   the AWS account assessments of the last 7 days
 *   /aws-to-aws/connect   connect an AWS account (App.tsx shows the overview while that is off)
 *   /azure-to-aws         collect and upload the inventory of an Azure estate
 *   /azure-to-aws/history the Azure assessments of the last 7 days
 *   /azure-to-aws/connect connect Azure (App.tsx shows the overview while that is off)
 *   /gcp-to-aws           collect and upload the inventory of a Google Cloud estate
 *   /gcp-to-aws/history   the Google Cloud assessments of the last 7 days
 *   /assessments/<uuid>   one assessment
 *
 * Any other path shows the overview: nothing from the URL is used unless it matches exactly.
 */

import { useEffect, useState } from "react";
import { UUID } from "./api/assessments";

export const CALLBACK_PATH = "/auth/callback";

const UPLOAD_PATH = "/on-prem/new";
const HISTORY_PATH = "/on-prem/history";
const AWS_HISTORY_PATH = "/aws-to-aws/history";
const AWS_CONNECT_PATH = "/aws-to-aws/connect";
const AZURE_HISTORY_PATH = "/azure-to-aws/history";
const AZURE_CONNECT_PATH = "/azure-to-aws/connect";
const GCP_HISTORY_PATH = "/gcp-to-aws/history";

/** The other options. The route name is also the path. */
const OPTIONS = ["aws-to-aws", "azure-to-aws", "gcp-to-aws"] as const;

export type Route =
  | { readonly name: (typeof OPTIONS)[number] }
  | { readonly name: "overview" }
  | { readonly name: "upload" }
  | { readonly name: "history" }
  | { readonly name: "aws-history" }
  | { readonly name: "aws-connect" }
  | { readonly name: "azure-history" }
  | { readonly name: "azure-connect" }
  | { readonly name: "gcp-history" }
  | { readonly name: "assessment"; readonly assessmentId: string };

export function parseRoute(pathname: string): Route {
  const match = /^\/assessments\/([^/]+)$/.exec(pathname);
  if (match?.[1] && UUID.test(match[1])) return { name: "assessment", assessmentId: match[1] };
  const option = OPTIONS.find((name) => pathname === `/${name}`);
  if (option !== undefined) return { name: option };
  if (pathname === UPLOAD_PATH) return { name: "upload" };
  if (pathname === AWS_HISTORY_PATH) return { name: "aws-history" };
  if (pathname === AWS_CONNECT_PATH) return { name: "aws-connect" };
  if (pathname === AZURE_HISTORY_PATH) return { name: "azure-history" };
  if (pathname === AZURE_CONNECT_PATH) return { name: "azure-connect" };
  if (pathname === GCP_HISTORY_PATH) return { name: "gcp-history" };
  return { name: pathname === HISTORY_PATH ? "history" : "overview" };
}

export function pathFor(route: Route): string {
  switch (route.name) {
    case "overview":
      return "/";
    case "upload":
      return UPLOAD_PATH;
    case "history":
      return HISTORY_PATH;
    case "aws-history":
      return AWS_HISTORY_PATH;
    case "aws-connect":
      return AWS_CONNECT_PATH;
    case "azure-history":
      return AZURE_HISTORY_PATH;
    case "azure-connect":
      return AZURE_CONNECT_PATH;
    case "gcp-history":
      return GCP_HISTORY_PATH;
    case "assessment":
      return `/assessments/${route.assessmentId}`;
    default:
      return `/${route.name}`;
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
