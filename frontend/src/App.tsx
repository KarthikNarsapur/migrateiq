import { useRef, useState, useSyncExternalStore } from "react";
// The cascade order, set in one place: each file may override the ones before it.
import "./landing/tokens.css";
import "./landing/landing.css";
import "./shell/shell.css";
import "./components/screens.css";
import type { AppConfig } from "./config";
import { beginSignIn, beginSignUp, signOut } from "./auth/oauth";
import { getSession, subscribe } from "./auth/tokenStore";
import { describeError } from "./messages";
import { navigate, parseRoute, pathFor, useRoute, type Route } from "./router";
import { AssessmentScreen } from "./components/AssessmentScreen";
import { HistoryScreen } from "./components/HistoryScreen";
import { OverviewScreen } from "./components/OverviewScreen";
import { PlannedScreen } from "./components/PlannedScreen";
import { EMPTY_DRAFT, UploadScreen, type UploadDraft } from "./components/UploadScreen";
import { LandingPage } from "./landing/LandingPage";
import { AppShell } from "./shell/AppShell";
import { NAV_OPTIONS } from "./shell/navigation";
import type { ShellNotice } from "./shell/ShellNotices";

export function App({
  config,
  signInError,
}: {
  readonly config: AppConfig;
  readonly signInError: unknown;
}) {
  const session = useSyncExternalStore(subscribe, () => getSession());
  const route = useRoute();
  const [error, setError] = useState<unknown>(signInError);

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

  return <SignedInApp config={config} route={route} email={session.email} />;
}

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
  // The costs typed on the upload screen, by assessment, for the status screen that starts it.
  const [costs, setCosts] = useState<Readonly<Record<string, string>>>({});
  const [draft, setDraft] = useState<UploadDraft>(EMPTY_DRAFT);
  const [notices, setNotices] = useState<readonly ShellNotice[]>([]);
  const nextKey = useRef(0);

  function uploaded(id: string, cost: string, stillShown: boolean): void {
    setCosts((all) => ({ ...all, [id]: cost }));
    if (stillShown) {
      setDraft(EMPTY_DRAFT);
      navigate({ name: "assessment", assessmentId: id });
    } else {
      // Opened from the history while the file was still uploading: the cost is all it waits for.
      const shown = parseRoute(window.location.pathname);
      if (shown.name === "assessment" && shown.assessmentId === id) return;
      const key = nextKey.current++;
      setNotices((all) => [...all, { key, kind: "uploaded", assessmentId: id }]);
    }
  }

  function uploadFailedAway(error: unknown): void {
    const key = nextKey.current++;
    setNotices((all) => [...all, { key, kind: "failed", correlationId: describeError(error).correlationId }]);
  }

  function deleted(id: string): void {
    // Only from that assessment's own page, and not once the session has ended.
    const shown = parseRoute(window.location.pathname);
    if (getSession() === null || shown.name !== "assessment" || shown.assessmentId !== id) return;
    navigate({ name: "upload" }, true);
  }

  const option = NAV_OPTIONS.find(({ overview }) => overview.name === route.name);

  return (
    <AppShell
      route={route}
      email={email}
      onSignOut={() => signOut(config)}
      notices={notices}
      onNoticeDone={({ key }) => setNotices((all) => all.filter((notice) => notice.key !== key))}
    >
      {route.name === "assessment" ? (
        <AssessmentScreen
          key={route.assessmentId}
          config={config}
          assessmentId={route.assessmentId}
          initialCost={costs[route.assessmentId] ?? null}
          onNew={() => navigate({ name: "upload" })}
          onDeleted={() => deleted(route.assessmentId)}
        />
      ) : option?.plannedSource !== undefined ? (
        <PlannedScreen label={option.label} source={option.plannedSource} />
      ) : route.name === "history" ? (
        <HistoryScreen config={config} onNew={() => navigate({ name: "upload" })} />
      ) : route.name === "overview" ? (
        <OverviewScreen onStart={() => navigate({ name: "upload" })} />
      ) : (
        <UploadScreen
          config={config}
          draft={draft}
          onDraft={setDraft}
          onUploaded={uploaded}
          onFailedAway={uploadFailedAway}
        />
      )}
    </AppShell>
  );
}
