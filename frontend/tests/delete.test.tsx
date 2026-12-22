import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import { deleteAssessment, UnexpectedResponseError } from "../src/api/assessments";
import { ApiError } from "../src/api/client";
import { clearSession, setSession } from "../src/auth/tokenStore";
import { testConfig } from "./helpers";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const ID = "0b9f1c1e-4a6e-4f37-9a43-5d5a2b1c9e10";
const UPLOAD = "/on-prem/new";
let root: Root | null = null;
let container: HTMLElement | null = null;

function signIn(): void {
  setSession({ idToken: "a.b.c", expiresAt: Date.now() / 1000 + 1800, email: null });
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status });
}

/** GET answers a finished assessment; DELETE answers whatever the test gives. */
function mockApi(deleteAnswer: () => Response) {
  return vi.spyOn(window, "fetch").mockImplementation((_input, init) =>
    Promise.resolve(init?.method === "DELETE" ? deleteAnswer() : json({ status: "FAILED", message: "x" })),
  );
}

function deleteCalls(fetchMock: ReturnType<typeof mockApi>) {
  return fetchMock.mock.calls.filter(([, init]) => init?.method === "DELETE");
}

async function settle(until: () => boolean): Promise<void> {
  for (let i = 0; i < 50 && !until(); i += 1) {
    await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
  }
}

function button(view: HTMLElement, label: string): HTMLButtonElement {
  const found = [...view.querySelectorAll("button")].find((b) => b.textContent === label);
  if (!found) throw new Error(`no button ${label}`);
  return found;
}

async function renderAssessment(): Promise<HTMLElement> {
  window.history.replaceState(null, "", `/assessments/${ID}`);
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
  act(() => root?.render(<App config={testConfig()} signInError={null} />));
  const view = container;
  await settle(() => view.textContent?.includes("could not be completed") ?? false);
  return view;
}

afterEach(() => {
  act(() => root?.unmount());
  container?.remove();
  clearSession();
  vi.restoreAllMocks();
  window.history.replaceState(null, "", "/");
});

describe("deleteAssessment", () => {
  it("sends DELETE for this assessment with the ID token and no body", async () => {
    signIn();
    const fetchMock = vi.spyOn(window, "fetch").mockResolvedValue(json({ assessment_id: ID, deleted: true }));
    await deleteAssessment(testConfig(), ID);
    const [url, init] = fetchMock.mock.calls[0] ?? [];
    expect(url).toBe(`${testConfig().apiBaseUrl}/assessments/${ID}`);
    expect(init?.method).toBe("DELETE");
    expect(init?.body).toBeUndefined();
    expect((init?.headers as Record<string, string>).Authorization).toBe("a.b.c");
  });

  it.each([
    [{ assessment_id: ID }],
    [{ assessment_id: "11111111-1111-4111-8111-111111111111", deleted: true }],
    [{ assessment_id: ID, deleted: "true" }],
    [null],
  ])("rejects an answer that does not confirm this deletion: %j", async (body) => {
    signIn();
    vi.spyOn(window, "fetch").mockResolvedValue(json(body));
    await expect(deleteAssessment(testConfig(), ID)).rejects.toBeInstanceOf(UnexpectedResponseError);
  });

  it("refuses a malformed id before any request", async () => {
    signIn();
    const fetchMock = vi.spyOn(window, "fetch");
    await expect(deleteAssessment(testConfig(), "../x")).rejects.toThrow("invalid assessment id");
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("surfaces a 404 as an ApiError", async () => {
    signIn();
    vi.spyOn(window, "fetch").mockResolvedValue(json({ error: "x" }, 404));
    await expect(deleteAssessment(testConfig(), ID)).rejects.toBeInstanceOf(ApiError);
  });
});

describe("Delete on the assessment screen", () => {
  it("asks for confirmation first and sends nothing on cancel", async () => {
    signIn();
    const fetchMock = mockApi(() => json({ assessment_id: ID, deleted: true }));
    const view = await renderAssessment();

    act(() => button(view, "Delete assessment").click());
    expect(view.textContent).toContain("Delete this assessment?");
    expect(deleteCalls(fetchMock)).toHaveLength(0);

    act(() => button(view, "Cancel").click());
    expect(view.textContent).not.toContain("Delete this assessment?");
    expect(deleteCalls(fetchMock)).toHaveLength(0);
  });

  it("deletes after confirmation and goes back to the upload screen", async () => {
    signIn();
    const fetchMock = mockApi(() => json({ assessment_id: ID, deleted: true }));
    const view = await renderAssessment();

    act(() => button(view, "Delete assessment").click());
    act(() => button(view, "Yes, delete").click());
    await settle(() => window.location.pathname === UPLOAD);

    expect(deleteCalls(fetchMock)).toHaveLength(1);
    expect(window.location.pathname).toBe(UPLOAD);
    await settle(() => view.querySelector("input[type=file]") !== null);
    expect(view.querySelector("input[type=file]")).not.toBeNull();
  });

  it("moves the focus to Cancel when the confirm step opens", async () => {
    signIn();
    mockApi(() => json({ assessment_id: ID, deleted: true }));
    const view = await renderAssessment();
    act(() => button(view, "Delete assessment").click());
    expect(document.activeElement).toBe(button(view, "Cancel"));
  });

  it("offers no Delete while the assessment is still being worked on", async () => {
    signIn();
    const fetchMock = vi
      .spyOn(window, "fetch")
      .mockImplementation(() => Promise.resolve(json({ status: "QUEUED", assessment_id: ID })));
    window.history.replaceState(null, "", `/assessments/${ID}`);
    container = document.createElement("div");
    document.body.append(container);
    root = createRoot(container);
    act(() => root?.render(<App config={testConfig()} signInError={null} />));
    const view = container;
    await settle(() => view.textContent?.includes("Assessing the inventory") ?? false);
    expect(view.textContent).toContain("Assessing the inventory");
    expect([...view.querySelectorAll("button")].map((b) => b.textContent)).not.toContain("Delete assessment");
    expect(button(view, "New assessment")).toBeTruthy();
    expect(deleteCalls(fetchMock)).toHaveLength(0);
  });

  it("explains a 409 and stays on the assessment", async () => {
    signIn();
    mockApi(() => json({ error: { code: "conflict", message: "x", correlation_id: "corr-12345678" } }, 409));
    const view = await renderAssessment();

    act(() => button(view, "Delete assessment").click());
    act(() => button(view, "Yes, delete").click());
    await settle(() => view.textContent?.includes("cannot be deleted yet") ?? false);

    expect(view.textContent).toContain("uploaded less than 6 minutes ago");
    expect(view.textContent).toContain("corr-12345678");
    expect(window.location.pathname).toBe(`/assessments/${ID}`);
    expect(button(view, "Delete assessment")).toBeTruthy();
  });
});
