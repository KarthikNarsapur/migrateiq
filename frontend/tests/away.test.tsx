/** Leaving the upload or assessment screen while it still works on something (App.tsx, ShellNotices.tsx). */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import { clearSession, setSession } from "../src/auth/tokenStore";
import { navigate } from "../src/router";
import { choose, fakePolicy, jsonResponse, testConfig } from "./helpers";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const ID = "0b9f1c1e-4a6e-4f37-9a43-5d5a2b1c9e10";
const OTHER = "11111111-1111-4111-8111-111111111111";
const UPLOAD = "/on-prem/new";
const config = testConfig();
let root: Root | null = null;
let container: HTMLElement | null = null;
/** Settle the call in flight: the S3 upload, or the DELETE. */
let answer: (response: Response) => void = () => undefined;
let starts: unknown[] = [];

beforeEach(() => {
  starts = [];
  vi.spyOn(window, "fetch").mockImplementation((input, init) => {
    const url = String(input);
    const held = () => new Promise<Response>((done) => (answer = done));
    if (url === `${config.apiBaseUrl}/assessments/upload-url`) {
      const fields = { key: "incoming/x", "Content-Type": "text/csv", policy: fakePolicy() };
      return Promise.resolve(
        jsonResponse(200, { assessment_id: ID, upload: { url: `${config.uploadOrigin}/`, fields }, expires_in: 300 }),
      );
    }
    if (url.startsWith(config.uploadOrigin) || init?.method === "DELETE") return held();
    if (url.endsWith("/start")) {
      starts.push([url, JSON.parse(init?.body as string)]);
      return Promise.resolve(jsonResponse(202, { status: "QUEUED", assessment_id: ID }));
    }
    return Promise.resolve(jsonResponse(200, { status: url.includes(OTHER) ? "FAILED" : "PENDING" }));
  });
});

afterEach(() => {
  act(() => root?.unmount());
  container?.remove();
  clearSession();
  window.history.replaceState(null, "", "/");
});

function signIn(): void {
  setSession({ idToken: "a.b.c", expiresAt: Date.now() / 1000 + 1800, email: null });
}

function render(path: string): HTMLElement {
  signIn();
  window.history.replaceState(null, "", path);
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
  act(() => root?.render(<App config={config} signInError={null} />));
  return container;
}

function get<T extends HTMLElement>(view: HTMLElement, selector: string): T {
  const found = view.querySelector<T>(selector);
  if (!found) throw new Error(`no ${selector}`);
  return found;
}
const wait = () => act(() => new Promise((done) => setTimeout(done, 40)));
const cost = (view: HTMLElement) => get<HTMLInputElement>(view, "#cost");
const news = (view: HTMLElement) => get(view, ".app-notices[role=status]");
const press = (view: HTMLElement, label: string) =>
  act(() => [...view.querySelectorAll("button")].find((b) => b.textContent === label)?.click());

function fill(view: HTMLElement, name: string, value: string): void {
  const event = new Event("drop", { bubbles: true, cancelable: true });
  const files = [new File(["a,b\n"], name, { type: "text/csv" })];
  Object.defineProperty(event, "dataTransfer", { value: { files, types: ["Files"] } });
  act(() => void get(view, ".dropzone").dispatchEvent(event));
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set?.call(cost(view), value);
  act(() => void cost(view).dispatchEvent(new Event("input", { bubbles: true })));
  choose(get<HTMLSelectElement>(view, "#region"), "eu-west-1");
}

async function startUpload(): Promise<HTMLElement> {
  const view = render(UPLOAD);
  fill(view, "estate.csv", "12500.50");
  press(view, "Upload and assess");
  await wait();
  expect(view.textContent).toContain("Uploading…");
  return view;
}

async function finish(status: number, body?: unknown): Promise<void> {
  answer(status === 204 ? new Response(null, { status }) : jsonResponse(status, body));
  await wait();
}

const go = (name: "overview" | "upload") => act(() => navigate({ name }));
const STARTED = [[`${config.apiBaseUrl}/assessments/${ID}/start`, { current_monthly_cost: "12500.50", region: "eu-west-1" }]];

describe("an upload", () => {
  it("still shown: opens the assessment with the cost, and the next form is empty", async () => {
    const view = await startUpload();
    await finish(204);
    expect(window.location.pathname).toBe(`/assessments/${ID}`);
    expect(starts).toEqual(STARTED);
    expect(news(view).textContent).toBe("");
    go("upload");
    expect(view.querySelector(".chosen-file")).toBeNull();
    expect(cost(view).value).toBe("");
  });

  it("left: stays on the page and starts the assessment with its cost, without a word or the focus", async () => {
    const view = await startUpload();
    go("overview");
    const region = news(view);
    const focused = document.activeElement;
    await finish(204);
    expect(window.location.pathname).toBe("/");
    expect(news(view)).toBe(region);
    expect(region.textContent).toBe("");
    expect(document.activeElement).toBe(focused);
    expect(starts).toEqual(STARTED);
    act(() => navigate({ name: "assessment", assessmentId: ID }));
    await wait();
    expect(window.location.pathname).toBe(`/assessments/${ID}`);
    expect(starts).toEqual(STARTED);
    expect(news(view).textContent).toBe("");
  });

  it("left for a second form: the form starts empty and keeps what is typed", async () => {
    const view = await startUpload();
    go("overview");
    go("upload");
    expect(view.querySelector(".chosen-file")).toBeNull();
    fill(view, "second.csv", "77");
    await finish(204);
    expect(window.location.pathname).toBe(UPLOAD);
    expect(get(view, ".chosen-file").textContent).toContain("second.csv");
    expect(cost(view).value).toBe("77");
    expect(starts).toEqual(STARTED);
  });

  it("left and failed: says so in fixed words, and can be dismissed", async () => {
    const view = await startUpload();
    go("overview");
    await finish(403, { error: "SECRET server text" });
    expect(news(view).textContent).toContain("Your upload did not finish");
    expect(news(view).textContent).not.toMatch(/SECRET|403|estate/);
    expect(news(view).querySelector("a")).toBeNull();
    act(() => get(news(view), "button[aria-label=Dismiss]").click());
    expect(news(view).textContent).toBe("");
    expect(document.activeElement).toBe(get(view, "main"));
  });

  it("left and refused, because the uploads of the day are used up: says so", async () => {
    const view = render(UPLOAD);
    fill(view, "estate.csv", "12500.50");
    vi.mocked(window.fetch).mockImplementationOnce(() => new Promise<Response>((done) => (answer = done)));
    press(view, "Upload and assess");
    await wait();
    go("overview");
    await finish(429, { error: { code: "limit_reached", correlation_id: "abcd-1234" } });
    expect(news(view).textContent).toContain("limit of 30 uploads a day");
    expect(news(view).textContent).not.toContain("Start a new assessment");
  });

  it("still shown and failed: the error is on the form, which keeps its contents", async () => {
    const view = await startUpload();
    await finish(403);
    expect(news(view).textContent).toBe("");
    expect(get(view, "[role=alert]").textContent).toContain("could not be uploaded");
    expect(cost(view).value).toBe("12500.50");
  });

  it("failed behind the open drawer: told once the drawer closes", async () => {
    vi.stubGlobal("matchMedia", (query: string) => ({
      matches: query.includes("max-width"),
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
    }));
    const view = await startUpload();
    go("overview");
    act(() => get(view, "button[aria-controls=app-sidebar]").click());
    await finish(403);
    expect(news(view).textContent).toBe("");
    act(() => get(view, "button[aria-label='Close menu']").click());
    expect(news(view).textContent).toContain("Your upload did not finish");
  });
});

describe("the unsent form", () => {
  it("comes back after a visit to another page", () => {
    const view = render(UPLOAD);
    fill(view, "estate.csv", "12500");
    go("overview");
    go("upload");
    expect(get(view, ".chosen-file").textContent).toContain("estate.csv");
    expect(cost(view).value).toBe("12500");
  });
});

describe("signing out", () => {
  it("forgets the assessment, the cost and the form", async () => {
    const view = await startUpload();
    go("overview");
    await finish(204);
    go("upload");
    fill(view, "second.csv", "77");
    expect(view.querySelector(".running-panel")).not.toBeNull();
    act(() => clearSession());
    starts = [];
    act(() => signIn());
    expect(news(view).textContent).toBe("");
    expect(view.querySelector(".running-panel, .chosen-file")).toBeNull();
    expect(cost(view).value).toBe("");
    act(() => navigate({ name: "assessment", assessmentId: ID }));
    await wait();
    expect(starts).toEqual([]);
  });

  it("while an upload runs: nothing opens and nothing is told afterwards", async () => {
    const view = await startUpload();
    act(() => clearSession());
    await finish(204);
    expect(window.location.pathname).toBe(UPLOAD);
    act(() => signIn());
    expect(news(view).textContent).toBe("");
  });
});

describe("a deletion", () => {
  async function startDelete(): Promise<HTMLElement> {
    const view = render(`/assessments/${OTHER}`);
    await wait();
    press(view, "Delete assessment");
    press(view, "Yes, delete");
    return view;
  }
  const done = { assessment_id: OTHER, deleted: true };

  it("still shown, of a kind that is not known: goes to the overview", async () => {
    await startDelete();
    await finish(200, done);
    expect(window.location.pathname).toBe("/");
  });

  it("left: stays on the page the user is on", async () => {
    await startDelete();
    go("overview");
    await finish(200, done);
    expect(window.location.pathname).toBe("/");
  });

  it("left for another assessment: stays there", async () => {
    await startDelete();
    act(() => navigate({ name: "assessment", assessmentId: ID }));
    await finish(200, done);
    expect(window.location.pathname).toBe(`/assessments/${ID}`);
  });

  it("signed out: does not navigate", async () => {
    await startDelete();
    act(() => clearSession());
    await finish(200, done);
    expect(window.location.pathname).toBe(`/assessments/${OTHER}`);
  });
});
