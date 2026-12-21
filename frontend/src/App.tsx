import { useState, useSyncExternalStore } from "react";
import type { AppConfig } from "./config";
import { beginSignIn, signOut } from "./auth/oauth";
import { getSession, subscribe } from "./auth/tokenStore";
import { navigate, pathFor, useRoute } from "./router";
import { AssessmentScreen } from "./components/AssessmentScreen";
import { ErrorNotice } from "./components/ErrorNotice";
import { UploadScreen } from "./components/UploadScreen";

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
    return (
      <main>
        <h1>MigrateIQ</h1>
        <p>Sign in to upload a server inventory and get an AWS migration assessment.</p>
        <button
          type="button"
          onClick={() => {
            setError(null);
            beginSignIn(config, pathFor(route)).catch(setError);
          }}
        >
          Sign in
        </button>
        {error !== null && error !== undefined && <ErrorNotice error={error} />}
      </main>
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
