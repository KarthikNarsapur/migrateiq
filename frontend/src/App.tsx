import { useEffect, useState, useSyncExternalStore } from "react";
// The cascade order, set in one place: each file may override the ones before it.
import "./landing/tokens.css";
import "./landing/landing.css";
import "./shell/shell.css";
import "./components/screens.css";
import type { AppConfig } from "./config";
import { beginSignIn, beginSignUp, signOut } from "./auth/oauth";
import { getSession, subscribe } from "./auth/tokenStore";
import { navigate, parseRoute, pathFor, useRoute, type Route } from "./router";
import { AssessmentScreen } from "./components/AssessmentScreen";
import { AwsScreen, EMPTY_AWS_DRAFT, type AwsDraft } from "./components/AwsScreen";
import { AzureScreen, EMPTY_AZURE_DRAFT, type AzureDraft } from "./components/AzureScreen";
import { AzureConnectScreen } from "./components/AzureConnectScreen";
import { ConnectScreen } from "./components/ConnectScreen";
import { EMPTY_GCP_DRAFT, GcpScreen, type GcpDraft } from "./components/GcpScreen";
import { HistoryScreen } from "./components/HistoryScreen";
import { OverviewScreen } from "./components/OverviewScreen";
import { EMPTY_DRAFT, UploadScreen, type UploadDraft } from "./components/UploadScreen";
import { LandingPage } from "./landing/LandingPage";
import { AppShell } from "./shell/AppShell";
import { AssessmentTracker, knownOption } from "./tracker/tracker";

export function App({
  config,
  signInError,
}: {
  readonly config: AppConfig;
  readonly signInError: unknown;
}) {
  const session = useSyncExternalStore(subscribe, () => getSession());
  const asked = useRoute();
  // While accounts cannot be connected, that page is like any unknown one.
  const off =
    (asked.name === "aws-connect" && config.accountReaderRoleArn === null) ||
    (asked.name === "azure-connect" && config.azureReader === null);
  const route: Route = off ? { name: "overview" } : asked;
  const [error, setError] = useState<unknown>(signInError);
  // A number for each session: another one, even without a sign-out between, starts from nothing.
  const [known, setKnown] = useState({ session, number: 0 });
  if (known.session !== session) setKnown({ session, number: known.number + 1 });

  if (session === null) {
    // Sign-in and sign-up share one PKCE flow and return path; sign-up opens Cognito's sign-up page.
    const start = (begin: typeof beginSignIn) => (): void => {
      setError(null);
      begin(config, pathFor(route)).catch(setError);
    };
    return (
      <LandingPage
        onSignIn={start(beginSignIn)}
        onSignUp={start(beginSignUp)}
        selfSignUpEnabled={config.selfSignUpEnabled}
        error={error}
      />
    );
  }

  return <SignedInApp key={known.number} config={config} route={route} email={session.email} />;
}

const LISTS = {
  history: { kind: "servers", start: "upload" },
  "aws-history": { kind: "aws_account", start: "aws-to-aws" },
  "azure-history": { kind: "azure_estate", start: "azure-to-aws" },
  "gcp-history": { kind: "gcp_estate", start: "gcp-to-aws" },
} as const;

/** Mounted only while there is a session, so everything it remembers goes away with the session. */
function SignedInApp({
  config,
  route,
  email,
}: {
  readonly config: AppConfig;
  readonly route: Route;
  readonly email: string | null;
}) {
  const [tracker] = useState(() => new AssessmentTracker(config));
  const { assessments, notices, failedUploads } = useSyncExternalStore(tracker.subscribe, tracker.getSnapshot);
  useEffect(() => tracker.connect(), [tracker]);
  const [draft, setDraft] = useState<UploadDraft>(EMPTY_DRAFT);
  const [awsDraft, setAwsDraft] = useState<AwsDraft>(EMPTY_AWS_DRAFT);
  const [azureDraft, setAzureDraft] = useState<AzureDraft>(EMPTY_AZURE_DRAFT);
  const [gcpDraft, setGcpDraft] = useState<GcpDraft>(EMPTY_GCP_DRAFT);

  function open(id: string): void {
    navigate({ name: "assessment", assessmentId: id });
  }

  const assessment =
    route.name === "assessment" ? assessments.find((a) => a.assessmentId === route.assessmentId) : undefined;
  const assessmentOption = knownOption(assessment);
  /** Where the assessment on the page is listed, and where another like it is started. The overview while its kind is not known. */
  const [history, start]: readonly [Route, Route] =
    assessmentOption === null
      ? [{ name: "overview" }, { name: "overview" }]
      : assessmentOption === "aws-to-aws"
        ? [{ name: "aws-history" }, { name: "aws-to-aws" }]
        : assessmentOption === "azure-to-aws"
          ? [{ name: "azure-history" }, { name: "azure-to-aws" }]
          : assessmentOption === "gcp-to-aws"
            ? [{ name: "gcp-history" }, { name: "gcp-to-aws" }]
            : [{ name: "history" }, { name: "upload" }];

  function deleted(id: string): void {
    tracker.forget(id);
    // Only from that assessment's own page, and not once the session has ended.
    const shown = parseRoute(window.location.pathname);
    if (getSession() === null || shown.name !== "assessment" || shown.assessmentId !== id) return;
    navigate(history, true);
  }

  return (
    <AppShell
      route={route}
      assessmentOption={assessmentOption}
      email={email}
      onSignOut={() => signOut(config)}
      running={assessments.filter((a) => a.running).map((a) => a.option)}
      notices={notices}
      onNoticeDone={(key) => tracker.dismiss(key)}
    >
      {route.name === "assessment" ? (
        <AssessmentScreen
          key={route.assessmentId}
          config={config}
          assessmentId={route.assessmentId}
          tracker={tracker}
          assessment={assessment}
          back={history}
          onNew={() => navigate(start)}
          onDeleted={() => deleted(route.assessmentId)}
        />
      ) : route.name === "aws-to-aws" ? (
        <AwsScreen
          canConnect={config.accountReaderRoleArn !== null}
          tracker={tracker}
          assessments={assessments}
          draft={awsDraft}
          onDraft={setAwsDraft}
          onUploaded={(id) => {
            setAwsDraft(EMPTY_AWS_DRAFT);
            open(id);
          }}
        />
      ) : route.name === "azure-to-aws" ? (
        <AzureScreen
          canConnect={config.azureReader !== null}
          tracker={tracker}
          assessments={assessments}
          draft={azureDraft}
          onDraft={setAzureDraft}
          onUploaded={(id) => {
            setAzureDraft(EMPTY_AZURE_DRAFT);
            open(id);
          }}
        />
      ) : route.name === "gcp-to-aws" ? (
        <GcpScreen
          tracker={tracker}
          assessments={assessments}
          draft={gcpDraft}
          onDraft={setGcpDraft}
          onUploaded={(id) => {
            setGcpDraft(EMPTY_GCP_DRAFT);
            open(id);
          }}
        />
      ) : route.name === "aws-connect" && config.accountReaderRoleArn !== null ? (
        <ConnectScreen
          config={config}
          readerRoleArn={config.accountReaderRoleArn}
          onReading={(id, label, input) => tracker.follow("aws-to-aws", id, label, input)}
          onOpen={open}
        />
      ) : route.name === "azure-connect" && config.azureReader !== null ? (
        <AzureConnectScreen
          config={config}
          reader={config.azureReader}
          onReading={(id, label, input) => tracker.follow("azure-to-aws", id, label, input)}
          onOpen={open}
        />
      ) : route.name === "history" || route.name === "aws-history" || route.name === "azure-history" || route.name === "gcp-history" ? (
        <HistoryScreen
          key={route.name}
          kind={LISTS[route.name].kind}
          tracker={tracker}
          assessments={assessments}
          failedUploads={failedUploads}
          onNew={() => navigate({ name: LISTS[route.name].start })}
        />
      ) : route.name === "overview" ? (
        <OverviewScreen assessments={assessments} onStart={() => navigate({ name: "upload" })} />
      ) : (
        <UploadScreen
          tracker={tracker}
          assessments={assessments}
          draft={draft}
          onDraft={setDraft}
          onUploaded={(id) => {
            setDraft(EMPTY_DRAFT);
            open(id);
          }}
        />
      )}
    </AppShell>
  );
}
