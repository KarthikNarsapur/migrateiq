import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import { clearSession, setSession } from "../src/auth/tokenStore";
import { testConfig } from "./helpers";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root | null = null;
let container: HTMLElement | null = null;

function render(element: React.ReactElement): HTMLElement {
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
  act(() => root?.render(element));
  return container;
}

afterEach(() => {
  act(() => root?.unmount());
  container?.remove();
  clearSession();
  window.history.replaceState(null, "", "/");
});

describe("App", () => {
  it("asks for sign-in when there is no session", () => {
    const view = render(<App config={testConfig()} signInError={null} />);
    expect(view.textContent).toContain("Sign in");
    expect(view.querySelector("input[type=file]")).toBeNull();
  });

  it("shows the overview when signed in and the sign-in prompt again when the session ends", () => {
    setSession({ idToken: "a.b.c", expiresAt: Date.now() / 1000 + 1800, email: "user@example.com" });
    const view = render(<App config={testConfig()} signInError={null} />);
    expect(view.querySelector("h1")?.textContent).toBe("On-Prem to AWS");
    expect(view.textContent).toContain("user@example.com");
    act(() => clearSession());
    expect(view.querySelector("h1")?.textContent).toBe("MigrateIQ");
    expect(view.textContent).toContain("Sign in");
  });

  it("renders customer data as text, never as HTML", async () => {
    setSession({ idToken: "a.b.c", expiresAt: Date.now() / 1000 + 1800, email: null });
    const id = "0b9f1c1e-4a6e-4f37-9a43-5d5a2b1c9e10";
    window.history.replaceState(null, "", `/assessments/${id}`);
    const payload = "<img src=x onerror=alert(1)>";
    const fetchMock = vi.spyOn(window, "fetch").mockResolvedValue(
      new Response(
        JSON.stringify({
          status: "COMPLETED",
          assessment_id: id,
          summary: {},
          tco: { customer_presentable: true, pricing_source: "aws-price-list", currency: "USD" },
          servers: [{ name: payload }],
        }),
        { status: 200 },
      ),
    );
    const view = render(<App config={testConfig()} signInError={null} />);
    // act() flushes React updates only when its callback returns, so wait in short steps.
    for (let i = 0; i < 50 && !view.textContent?.includes(payload); i += 1) {
      await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
    }
    expect(view.textContent).toContain(payload);
    expect(view.querySelector("img")).toBeNull();
    const [, init] = fetchMock.mock.calls[0] ?? [];
    expect((init?.headers as Record<string, string>).Authorization).toBe("a.b.c");
  });
});
