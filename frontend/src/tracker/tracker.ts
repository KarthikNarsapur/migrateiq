/**
 * The assessments of this signed-in session, whatever page is shown.
 *
 * The tracker owns each assessment from the submitted upload to its final state: the upload, the
 * repeated start call that takes it through the malware scan, and the reading after that. Pages only
 * look at it, so leaving one stops nothing, and there is one poller per assessment by construction:
 * poll() does nothing while one is live.
 *
 * Everything is in memory and ends with the session: reset() aborts every call and forgets
 * everything, and an answer that still arrives finds its signal aborted. The cost and the Region stay
 * in here; they are not part of what the pages can read.
 *
 * Request volume: the assessment on the page keeps the poller's own pace (3 s, later 10 s). The
 * others wait that long times the number of live pollers, so together they ask about as often as one
 * would. While the tab is hidden, nobody polls more often than every 30 s. What stopped without an end
 * (no network, the time bound) goes on when the browser is online again or the tab is shown again:
 * one after the other, and each at most every 30 s.
 */

import type { AppConfig } from "../config";
import {
  getAssessment,
  listAssessments,
  requestUpload,
  startAssessment,
  uploadFile,
  type AssessmentState,
  type History,
  type HistoryRow,
  type StartInput,
  type UploadDetails,
} from "../api/assessments";
import { ApiError } from "../api/client";
import { abortableSleep, FAST_INTERVAL_MS, isFinal, pollAssessment, type PollOutcome } from "../api/poller";
import { subscribe as onSessionChange } from "../auth/tokenStore";
import { describeError } from "../messages";
import type { UploadContentType } from "../upload/guard";

/** The migration options, as the sidebar names them (shell/navigation.tsx). */
export type OptionId = "on-prem-to-aws" | "aws-to-aws" | "azure-to-aws" | "gcp-to-aws";

export const HIDDEN_INTERVAL_MS = 30_000;
/** The least time between two times that the same assessment is taken up again by itself. */
export const RESUME_INTERVAL_MS = 30_000;
/**
 * The backend expires an assessment that was not started 60 minutes after the upload form. A test
 * keeps this equal to pending_max_age_minutes in infra/envs/dev/main.tf.
 */
export const PENDING_MAX_AGE_MS = 60 * 60_000;
/** The same for a connected account: up to 2 hours to read it, 24 until the start, and 1 in the queue. */
export const CONNECTED_MAX_AGE_MS = 27 * 60 * 60_000;
/** Up to 60 minutes until the start, and up to 60 in the queue: older ones have ended. */
export const QUEUED_MAX_AGE_MS = 2 * PENDING_MAX_AGE_MS;
/** How many each of the queued and the not started ones are taken from the list. */
export const MAX_RESTORED = 10;

type Status = AssessmentState["status"];

export interface TrackedAssessment {
  readonly key: number;
  readonly option: OptionId;
  /** Null until the service has answered the upload request. */
  readonly assessmentId: string | null;
  /** Chosen by the customer, the name of the file or of the connection: render as text only. Null when not known. */
  readonly fileName: string | null;
  /** Read from a connected account, as far as is known: there is no file of the user's, and nothing to ask before the start. */
  readonly connected: boolean;
  /** The service is working on it, or this session is bringing it there. */
  readonly running: boolean;
  /** Ran, or could have been started, in this session: not just a page that was opened. */
  readonly tracked: boolean;
  /** `idle`: just added. */
  readonly phase: "uploading" | "polling" | "settled" | "needs_cost" | "timed_out" | "failed" | "idle";
  /** The last answer. For a finished one, only while its page is shown: a result can be 3 MB. */
  readonly state: AssessmentState | null;
  /** The final status, once known. */
  readonly final: Status | null;
  /** Why the polling stopped (phase `failed`), or why an estate needs a Region (phase `needs_cost`). */
  readonly error: unknown;
}

/** `needs_cost`: it was running, and the service put it back. `needs_region`: the same for an Azure or Google Cloud estate. */
type NewsKind = "complete" | "incomplete" | "slow" | "unknown" | "needs_cost" | "needs_region";

export type TrackerNotice =
  | {
      readonly key: number;
      readonly kind: NewsKind;
      readonly assessmentId: string;
      readonly fileName: string | null;
    }
  | {
      readonly key: number;
      readonly kind: "upload_failed";
      readonly correlationId: string | null;
      readonly limitReached: boolean;
    };

export interface TrackerSnapshot {
  /** Newest first. */
  readonly assessments: readonly TrackedAssessment[];
  readonly notices: readonly TrackerNotice[];
  /** The assessments whose upload failed in this session: there is nothing to start. */
  readonly failedUploads: ReadonlySet<string>;
}

export interface Submission {
  readonly option: OptionId;
  readonly file: Blob;
  readonly fileName: string;
  readonly contentType: UploadContentType;
  readonly input: StartInput;
}

type Fields = { -readonly [K in keyof TrackedAssessment]: TrackedAssessment[K] };

type NewNotice<N = TrackerNotice> = N extends TrackerNotice ? Omit<N, "key"> : never;

/** The mutable record behind a TrackedAssessment. */
interface Entry {
  view: TrackedAssessment;
  /** What to start it with: kept until it has ended, because the start call is repeated. */
  input: StartInput | null;
  /** The live upload or poller. */
  live: AbortController | null;
  /** What to go back to when its page is closed while nothing runs and the page was still reading. */
  before: Pick<TrackedAssessment, "phase" | "state" | "error">;
  /** Work out the current wait again, because the pace changed. */
  repace: (() => void) | null;
  expiry: ReturnType<typeof setTimeout> | null;
  /** When it was last taken up again by itself. */
  resumedAt: number;
  /** The network or the tab came back, and nothing was heard or tried since. */
  owed: boolean;
  /** The user was told that it is slow or could not be checked, and nothing was heard since. */
  told: boolean;
}

const OPTION_OF: Readonly<Record<HistoryRow["kind"], OptionId>> = {
  servers: "on-prem-to-aws",
  aws_account: "aws-to-aws",
  azure_estate: "azure-to-aws",
  gcp_estate: "gcp-to-aws",
};

/** Whose estate it is, for the options that move one to a chosen AWS Region: the `source` of the upload. */
export const estateOf = (option: OptionId | undefined): "azure" | "gcp" | undefined =>
  option === "azure-to-aws" ? "azure" : option === "gcp-to-aws" ? "gcp" : undefined;

/** To start with what the service has stored. */
const storedStart = (option: OptionId): StartInput => (estateOf(option) === undefined ? "aws_account" : "stored_region");

/** An address does not say what its assessment is. The list says it, together with the file name. */
export const kindKnown = (view: TrackedAssessment): boolean => view.fileName !== null;

/** The option of an assessment, once the list or its result has said it. */
export const knownOption = (view: TrackedAssessment | undefined): OptionId | null =>
  view !== undefined && (kindKnown(view) || view.connected || (view.state?.status === "COMPLETED" && view.state.result !== null))
    ? view.option
    : null;

const EMPTY: TrackerSnapshot = { assessments: [], notices: [], failedUploads: new Set() };

export class AssessmentTracker {
  private entries: Entry[] = [];
  private notices: readonly TrackerNotice[] = [];
  private snapshot: TrackerSnapshot = EMPTY;
  /** The assessments whose page is shown. A count: a page can be mounted before the last one is gone. */
  private readonly watching = new Map<string, number>();
  /** Deleted in this session: a list that was already on its way can still have them. */
  private readonly forgotten = new Set<string>();
  /** What the lists said each assessment is, also of those that are not followed. */
  private readonly listed = new Map<string, Pick<TrackedAssessment, "option" | "fileName" | "connected">>();
  private readonly listeners = new Set<() => void>();
  private failedUploads: ReadonlySet<string> = new Set();
  private nextKey = 0;
  /** How many are being polled, as last published. */
  private polling = 0;
  private resumeTimer: ReturnType<typeof setTimeout> | null = null;
  private session = new AbortController();
  /** The session has ended. What a page still had under way must not go out as the next user. */
  private closed = false;
  /** The session's first list, asked for once; and whether it is still on its way. */
  private first: { readonly answer: Promise<History>; pending: boolean } | null = null;

  constructor(private readonly config: AppConfig) {}

  // For useSyncExternalStore.
  readonly subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };
  readonly getSnapshot = (): TrackerSnapshot => this.snapshot;

  /** Tie the tracker to the session and the tab, and take up what already runs. Returns the end. */
  readonly connect = (): (() => void) => {
    this.closed = false;
    const onVisibility = (): void => {
      this.repace();
      if (document.visibilityState === "visible") this.onReturn();
    };
    const onOnline = (): void => this.onReturn();
    const stopListening = onSessionChange(() => this.reset());
    document.addEventListener("visibilitychange", onVisibility);
    window.addEventListener("online", onOnline);
    // Quietly: without the list, everything but the memory of earlier assessments works.
    this.firstHistory().catch(() => undefined);
    return () => {
      stopListening();
      document.removeEventListener("visibilitychange", onVisibility);
      window.removeEventListener("online", onOnline);
      this.reset();
    };
  };

  private reset(): void {
    this.closed = true;
    this.session.abort();
    this.session = new AbortController();
    for (const entry of this.entries) this.drop(entry);
    this.entries = [];
    this.notices = [];
    this.failedUploads = new Set();
    if (this.resumeTimer !== null) clearTimeout(this.resumeTimer);
    this.resumeTimer = null;
    this.watching.clear();
    this.listed.clear();
    this.forgotten.clear();
    this.first = null;
    this.publish();
  }

  /** Upload a file and follow its assessment to the end. Resolves with the ID once the file is up. */
  submit(
    submission: Submission,
    onEntry: (key: number) => void,
    onTicket: () => void,
  ): Promise<string> {
    if (this.closed) return Promise.reject(new DOMException("Aborted", "AbortError"));
    const { option, fileName, contentType, file } = submission;
    const entry = this.add({ option, fileName, running: true, tracked: true, phase: "uploading" });
    entry.input = submission.input;
    const live = new AbortController();
    entry.live = live;
    this.publish();
    onEntry(entry.view.key);
    const source = estateOf(option);
    const details = { fileName, size: file.size, contentType, ...(source && { source }) };
    return this.upload(entry, live.signal, details, file, onTicket);
  }

  /** A connected account, or connected subscriptions, are being read: follow it like an upload that has arrived. */
  follow(option: OptionId, assessmentId: string, label: string, input: StartInput): void {
    if (this.closed) return;
    // A list may have named it already.
    this.entries.filter((other) => other.view.assessmentId === assessmentId).forEach((e) => this.remove(e));
    const entry = this.add({
      option,
      assessmentId,
      fileName: label,
      connected: true,
      tracked: true,
      state: { status: "READING" },
    });
    entry.input = input;
    this.poll(entry);
  }

  private async upload(
    entry: Entry,
    signal: AbortSignal,
    details: UploadDetails,
    file: Blob,
    onTicket: () => void,
  ): Promise<string> {
    try {
      const ticket = await requestUpload(this.config, details, signal);
      signal.throwIfAborted();
      // The list may have named it already, as one that was not started.
      this.entries.filter((other) => other.view.assessmentId === ticket.assessmentId).forEach((e) => this.remove(e));
      this.set(entry, { assessmentId: ticket.assessmentId });
      onTicket();
      await uploadFile(ticket, file, details.contentType, undefined, signal);
      signal.throwIfAborted();
      entry.live = null;
      this.poll(entry);
      return ticket.assessmentId;
    } catch (error) {
      if (!signal.aborted) {
        entry.live = null;
        entry.input = null;
        const { assessmentId } = entry.view;
        if (assessmentId !== null) this.failedUploads = new Set([...this.failedUploads, assessmentId]);
        if (this.shown(entry)) {
          // Its page is open: from here on it is one that was not started.
          this.set(entry, { running: false, tracked: false });
          this.poll(entry);
        } else {
          this.remove(entry);
        }
      }
      throw error;
    }
  }

  /** The upload failed and its form is no longer there to say so. */
  uploadFailedAway(error: unknown): void {
    if (error instanceof DOMException && error.name === "AbortError") return; // the session ended
    const limitReached = error instanceof ApiError && error.limitReached;
    this.notify({ kind: "upload_failed", correlationId: describeError(error).correlationId, limitReached });
  }

  /** An assessment's page is shown: keep its state up to date until the returned function is called. */
  watch(option: OptionId, assessmentId: string): () => void {
    const entry = this.find(assessmentId) ?? this.add({ option, assessmentId, ...this.listed.get(assessmentId) });
    this.watching.set(assessmentId, (this.watching.get(assessmentId) ?? 0) + 1);
    this.withdraw(assessmentId);
    entry.told = false;
    entry.repace?.();
    this.poll(entry);
    this.publish();
    return () => {
      const left = (this.watching.get(assessmentId) ?? 0) - 1;
      if (left > 0) this.watching.set(assessmentId, left);
      else if (this.watching.delete(assessmentId)) {
        const current = this.find(assessmentId);
        if (current !== undefined) this.unwatched(current);
      }
    };
  }

  private shown(entry: Entry): boolean {
    return entry.view.assessmentId !== null && this.watching.has(entry.view.assessmentId);
  }

  private unwatched(entry: Entry): void {
    if (entry.view.running) {
      entry.repace?.();
      return;
    }
    if (!entry.view.tracked) {
      this.remove(entry);
      return;
    }
    // Nothing runs: stop reading, and keep only what the panel and the history need.
    entry.live?.abort();
    entry.live = null;
    if (entry.view.final !== null) this.set(entry, { phase: "settled", state: null, error: null });
    else if (entry.view.phase === "polling") this.set(entry, entry.before);
  }

  /** Start an assessment that waits for it. */
  start(assessmentId: string, input: StartInput): void {
    const entry = this.find(assessmentId);
    if (entry === undefined || entry.live !== null) return;
    entry.input = input;
    this.set(entry, { tracked: true, state: null });
    this.poll(entry);
  }

  /** Ask again after the polling has stopped. */
  retry(assessmentId: string): void {
    const entry = this.find(assessmentId);
    if (entry !== undefined) this.poll(entry);
  }

  /** The network or the tab is back: whatever has stopped, or stops before it hears anything, is owed another go. */
  private onReturn(): void {
    for (const entry of this.entries) entry.owed = entry.view.tracked && entry.view.final === null;
    this.resumeOwed();
  }

  /**
   * Take up again what is owed and stopped, if it can go on without the user. One that is not due yet
   * follows when it is. Each event is good for one go per assessment, so a failing one comes to rest.
   */
  private resumeOwed(): void {
    if (this.resumeTimer !== null) clearTimeout(this.resumeTimer);
    this.resumeTimer = null;
    const now = Date.now();
    let resumed = 0;
    let next = Infinity;
    for (const entry of this.entries) {
      const { phase, tracked, state } = entry.view;
      if (!entry.owed || !tracked || (phase !== "failed" && phase !== "timed_out")) continue;
      if (entry.input === null && state?.status !== "QUEUED") continue;
      const left = entry.resumedAt + RESUME_INTERVAL_MS - now;
      if (left > 0) {
        next = Math.min(next, left);
        continue;
      }
      entry.owed = false;
      entry.resumedAt = now;
      this.poll(entry, resumed * FAST_INTERVAL_MS);
      resumed += 1;
    }
    if (next < Infinity) this.resumeTimer = setTimeout(() => this.resumeOwed(), next);
  }

  /** The assessment was deleted. */
  forget(assessmentId: string): void {
    this.forgotten.add(assessmentId);
    const entry = this.find(assessmentId);
    if (entry !== undefined) this.remove(entry);
  }

  dismiss(key: number): void {
    this.notices = this.notices.filter((notice) => notice.key !== key);
    this.publish();
  }

  /**
   * The recent assessments, for the history page. The session's first request is shared while it is
   * on its way, so landing on the page does not ask twice; `fresh` always asks.
   */
  history(signal: AbortSignal, fresh: boolean): Promise<History> {
    return !fresh && (this.first === null || this.first.pending) ? this.firstHistory() : this.list(signal);
  }

  private firstHistory(): Promise<History> {
    if (this.first === null) {
      const first = { answer: this.list(this.session.signal), pending: true };
      const done = (): void => void (first.pending = false);
      first.answer.then(done, done);
      this.first = first;
    }
    return this.first.answer;
  }

  private async list(signal: AbortSignal): Promise<History> {
    const session = this.session.signal;
    const history = await listAssessments(this.config, signal);
    const rows = history.rows.filter((row) => !this.forgotten.has(row.assessmentId));
    if (!session.aborted && !signal.aborted) this.adopt(rows);
    return { ...history, rows };
  }

  /** Take up what the list says is unfinished and recent. What is already known here is newer. */
  private adopt(rows: readonly HistoryRow[]): void {
    const now = Date.now();
    const taken = { READING: 0, PENDING: 0, QUEUED: 0 };
    const added: Entry[] = [];
    let resumed = 0;
    for (const row of rows) {
      const { assessmentId, fileName, status, connected } = row;
      const option = OPTION_OF[row.kind];
      this.listed.set(assessmentId, { option, fileName, connected });
      const known = this.find(assessmentId);
      if (known !== undefined && !kindKnown(known.view)) {
        this.set(known, { fileName, option, connected: connected || known.view.connected });
      }
      if (status !== "READING" && status !== "PENDING" && status !== "QUEUED") {
        // Ended elsewhere, while nothing was asked here.
        if (known?.view.tracked === true && known.live === null && known.view.final === null && !this.shown(known)) {
          this.remove(known);
        }
        continue;
      }
      const maxAge = connected ? CONNECTED_MAX_AGE_MS : status === "PENDING" ? PENDING_MAX_AGE_MS : QUEUED_MAX_AGE_MS;
      const left = maxAge - (now - Date.parse(row.createdAt));
      /** It needs nothing from the user. A connected account that has been read is started here. */
      const goesOn = connected || status === "QUEUED";
      if (left <= 0 || taken[status] >= MAX_RESTORED) continue;
      // The service cannot tell that the file never arrived.
      if (status === "PENDING" && this.failedUploads.has(assessmentId)) continue;
      if (known !== undefined) {
        // Its page was opened by a link before the list arrived.
        if (!known.view.tracked && known.view.final === null) {
          this.set(known, { tracked: true });
          if (!goesOn) this.expireIn(known, left);
        }
        // Connected subscriptions that wait for a Region: only the user can go on.
        const asks = known.view.phase === "needs_cost" && status !== "QUEUED";
        if (goesOn && !asks && known.live === null && known.view.final === null) {
          // Started elsewhere, or the polling had stopped. The first answer takes old news back.
          this.set(known, { state: { status } });
          if (connected) known.input ??= storedStart(option);
          this.poll(known, resumed * FAST_INTERVAL_MS);
          resumed += 1;
        }
        continue;
      }
      const entry = this.add({ option, assessmentId, fileName, connected, tracked: true, state: { status } });
      if (connected) entry.input = storedStart(option);
      added.push(entry);
      taken[status] += 1;
      if (!goesOn) {
        this.set(entry, { phase: "needs_cost" });
        this.expireIn(entry, left);
      } else {
        // The list has just said how it is: the first question can wait, each a little longer.
        this.poll(entry, (taken.READING + taken.QUEUED + (connected ? taken.PENDING : 0)) * FAST_INTERVAL_MS);
      }
    }
    // They are older than what this session has submitted, and among themselves newest first.
    this.entries = [...this.entries.filter((entry) => !added.includes(entry)), ...added];
    this.publish();
  }

  private expireIn(entry: Entry, ms: number): void {
    entry.expiry = setTimeout(() => {
      entry.expiry = null;
      if (entry.view.running || entry.view.final !== null) return;
      if (this.shown(entry)) this.set(entry, { tracked: false });
      else this.remove(entry);
    }, ms);
  }

  /** The one place a poller is made. */
  private poll(entry: Entry, delayMs = 0): void {
    const { assessmentId, final, state } = entry.view;
    if (entry.live !== null || assessmentId === null) return;
    const live = new AbortController();
    const { signal } = live;
    entry.live = live;
    entry.before = { phase: entry.view.phase, state, error: entry.view.error };
    const running = final === null && (entry.input !== null || state?.status === "QUEUED");
    this.set(entry, { phase: "polling", running, error: null, state: running ? state : null });
    const deps = {
      start: startAssessment,
      get: getAssessment,
      sleep: (ms: number, _: AbortSignal | undefined, why: "poll" | "retry") =>
        why === "retry" ? abortableSleep(ms, signal) : this.wait(entry, signal, () => this.pace(entry, ms)),
      now: () => Date.now(),
    };
    const run = async (): Promise<PollOutcome> => {
      if (delayMs > 0) await this.wait(entry, signal, () => (this.shown(entry) ? 0 : delayMs));
      const input = final === null ? entry.input : null;
      const outcome = await pollAssessment(
        this.config,
        assessmentId,
        input,
        (next) => this.answered(entry, next),
        signal,
        deps,
      );
      // What it needs depends on its kind, which only the list says. Without the list there is no guess:
      // this fails like any other question, and can be tried again.
      if (outcome.kind === "needs_cost" && !kindKnown(entry.view) && !entry.view.connected) await this.history(signal, false);
      return outcome;
    };
    run().then(
      (outcome) => {
        if (!signal.aborted) this.stopped(entry, outcome);
      },
      (error: unknown) => {
        if (!signal.aborted) this.failed(entry, error);
      },
    );
  }

  private answered(entry: Entry, state: AssessmentState): void {
    if (state.status === "READING") {
      if (entry.view.connected && entry.input === null && entry.before.phase === "needs_cost") {
        // Its page was opened, and it still waits for a Region: keep asking for it.
        entry.live?.abort();
        entry.live = null;
        this.set(entry, { ...entry.before, running: false });
        return;
      }
      // Until the list says what it is, an AWS account is the best guess.
      const option = kindKnown(entry.view) ? entry.view.option : "aws-to-aws";
      entry.input ??= storedStart(option);
      if (!entry.view.connected) this.set(entry, { option, connected: true });
    }
    // The poller stops right after this one: it asks for the cost and the Region.
    if (state.status === "PENDING" && entry.input === null) return;
    this.heard(entry);
    if (state.status === "COMPLETED" && state.result?.kind !== undefined) this.set(entry, { option: OPTION_OF[state.result.kind] });
    const known = entry.view.state;
    const waiting = !isFinal(state);
    if (known?.status === state.status && waiting) return;
    this.set(entry, { state, ...(waiting && { running: true, tracked: true }) });
  }

  private stopped(entry: Entry, outcome: PollOutcome): void {
    entry.live = null;
    const wasRunning = entry.view.running;
    if (outcome.kind === "settled") {
      const { state } = outcome;
      entry.input = null;
      this.set(entry, { phase: "settled", running: false, final: state.status, state: this.shown(entry) ? state : null });
      if (wasRunning) this.tell(entry, state.status === "COMPLETED" ? "complete" : "incomplete");
    } else if (
      outcome.kind === "needs_cost" &&
      (entry.view.connected || (wasRunning && entry.view.option !== "on-prem-to-aws"))
    ) {
      // A connected account has been read, or the service put a queued one back. The file is there, and the
      // service keeps a move or a Region that it knows: start it.
      entry.input ??= storedStart(entry.view.option);
      this.poll(entry);
    } else if (outcome.kind === "needs_cost") {
      this.askUser(entry, "needs_cost");
    } else {
      this.set(entry, { phase: "timed_out", running: false });
      this.tell(entry, "slow");
    }
  }

  /** Only the user can say what it needs before it can go on. */
  private askUser(entry: Entry, news: "needs_cost" | "needs_region", error: unknown = null): void {
    const wasRunning = entry.view.running;
    this.set(entry, { phase: "needs_cost", running: false, state: { status: "PENDING" }, error });
    if (entry.view.tracked && entry.expiry === null) this.expireIn(entry, entry.view.connected ? CONNECTED_MAX_AGE_MS : PENDING_MAX_AGE_MS);
    if (wasRunning) this.tell(entry, news);
  }

  private failed(entry: Entry, error: unknown): void {
    entry.live = null;
    if (estateOf(entry.view.option) !== undefined && entry.input !== null && error instanceof ApiError && error.status === 400) {
      // The service has no Region for it, or does not offer that one any more.
      entry.input = null;
      this.askUser(entry, "needs_region", error);
      return;
    }
    const gone = error instanceof ApiError && (error.status === 404 || error.status === 410);
    if (gone && !this.shown(entry)) {
      this.remove(entry);
      return;
    }
    const wasRunning = entry.view.running;
    // One that is gone stays only until its page, which says so, is closed.
    this.set(entry, { phase: "failed", running: false, error, ...(gone && { tracked: false }) });
    if (entry.owed) this.resumeOwed();
    if (wasRunning && !gone && entry.live === null) this.tell(entry, "unknown");
  }

  private repace(): void {
    this.entries.forEach((entry) => entry.repace?.());
  }

  /** The wait between two polls, worked out again whenever the page, the tab or the number changes. */
  private wait(entry: Entry, signal: AbortSignal, pace: () => number): Promise<void> {
    return new Promise((resolve, reject) => {
      const began = Date.now();
      let timer: ReturnType<typeof setTimeout>;
      const finish = (): void => {
        clearTimeout(timer);
        entry.repace = null;
        signal.removeEventListener("abort", onAbort);
      };
      const onAbort = (): void => {
        finish();
        reject(new DOMException("Aborted", "AbortError"));
      };
      const arm = (): void => {
        clearTimeout(timer);
        timer = setTimeout(() => {
          finish();
          resolve();
        }, Math.max(0, began + pace() - Date.now()));
      };
      if (signal.aborted) {
        reject(new DOMException("Aborted", "AbortError"));
        return;
      }
      signal.addEventListener("abort", onAbort, { once: true });
      entry.repace = arm;
      arm();
    });
  }

  private pace(entry: Entry, ms: number): number {
    const own = this.shown(entry) ? ms : ms * Math.max(1, this.polling);
    return document.visibilityState === "hidden" ? Math.max(own, HIDDEN_INTERVAL_MS) : own;
  }

  /** News for a user who is on another page. */
  private tell(entry: Entry, kind: NewsKind): void {
    const { assessmentId, fileName } = entry.view;
    if (this.shown(entry) || assessmentId === null) return;
    const stopped = kind === "slow" || kind === "unknown";
    if (stopped && entry.told) return; // taken up again by itself, in vain: no news
    entry.told = stopped;
    this.withdraw(assessmentId);
    this.notify({ kind, assessmentId, fileName });
  }

  /**
   * The service has said how it is: that it could not be checked, or needs its cost, no longer holds.
   * That it takes long still does, until it ends.
   */
  private heard(entry: Entry): void {
    entry.told = false;
    entry.owed = false;
    const refuted = (n: TrackerNotice): boolean =>
      (n.kind === "unknown" || n.kind === "needs_cost" || n.kind === "needs_region") && n.assessmentId === entry.view.assessmentId;
    if (!this.notices.some(refuted)) return;
    this.notices = this.notices.filter((n) => !refuted(n));
    this.publish();
  }

  /** Its page is open, it is gone, or there is something newer to say. */
  private withdraw(assessmentId: string): void {
    this.notices = this.notices.filter((n) => n.kind === "upload_failed" || n.assessmentId !== assessmentId);
  }

  private notify(notice: NewNotice): void {
    this.notices = [...this.notices, { ...notice, key: this.nextKey++ }];
    this.publish();
  }

  private find(assessmentId: string): Entry | undefined {
    return this.entries.find((entry) => entry.view.assessmentId === assessmentId);
  }

  private add(fields: Partial<Fields> & Pick<Fields, "option">): Entry {
    const view: TrackedAssessment = {
      key: this.nextKey++,
      assessmentId: null,
      fileName: null,
      connected: false,
      running: false,
      tracked: false,
      phase: "idle",
      state: null,
      final: null,
      error: null,
      ...fields,
    };
    const entry: Entry = {
      view,
      input: null,
      live: null,
      before: view,
      repace: null,
      expiry: null,
      resumedAt: -Infinity,
      owed: false,
      told: false,
    };
    this.entries = [entry, ...this.entries];
    return entry;
  }

  private set(entry: Entry, fields: Partial<Fields>): void {
    entry.view = { ...entry.view, ...fields };
    this.publish();
  }

  private drop(entry: Entry): void {
    entry.live?.abort();
    entry.live = null;
    if (entry.expiry !== null) clearTimeout(entry.expiry);
  }

  private remove(entry: Entry): void {
    this.drop(entry);
    if (entry.view.assessmentId !== null) this.withdraw(entry.view.assessmentId);
    this.entries = this.entries.filter((other) => other !== entry);
    this.publish();
  }

  private publish(): void {
    const { notices, failedUploads } = this;
    this.snapshot = { assessments: this.entries.map((entry) => entry.view), notices, failedUploads };
    const polling = this.entries.filter((entry) => entry.view.phase === "polling").length;
    if (polling !== this.polling) {
      this.polling = polling;
      this.repace();
    }
    for (const listener of this.listeners) listener();
  }
}
