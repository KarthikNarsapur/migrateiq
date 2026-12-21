import { useState, useSyncExternalStore } from "react";
import type { AppConfig } from "./config";
import { beginSignIn, beginSignUp, signOut } from "./auth/oauth";
import { getSession, subscribe } from "./auth/tokenStore";
import { navigate, pathFor, useRoute } from "./router";
import { AssessmentScreen } from "./components/AssessmentScreen";
import { UploadScreen } from "./components/UploadScreen";
import { LandingPage } from "./landing/LandingPage";

export function App({
  config,
  signInError,
}: {
  readonly config: AppConfig;
  readonly signInError: unknown;
}) {
  const session = useSyncExternalStore(subscribe, () => getSession());
  const route = useRoute();
  // The cost typed on the upload screen, handed to the status screen in memory only.
  const [handoff, setHandoff] = useState<{ id: string; cost: string } | null>(null);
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

  return (
    <>
      <header>
        <h1>MigrateIQ</h1>
        <div className="actions">
          {session.email !== null && <span className="muted">{session.email}</span>}
          <button type="button" onClick={() => signOut(config)}>
            Sign out
          </button>
        </div>
      </header>
      <main>
        {route.name === "assessment" ? (
          <AssessmentScreen
            key={route.assessmentId}
            config={config}
            assessmentId={route.assessmentId}
            initialCost={handoff?.id === route.assessmentId ? handoff.cost : null}
            onNew={() => navigate({ name: "upload" })}
            onDeleted={() => navigate({ name: "upload" }, true)}
          />
        ) : (
          <UploadScreen
            config={config}
            onUploaded={(id, cost) => {
              setHandoff({ id, cost });
              navigate({ name: "assessment", assessmentId: id });
            }}
          />
        )}
      </main>
    </>
  );
}
