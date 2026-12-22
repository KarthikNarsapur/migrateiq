/**
 * The assessments of this signed-in session, whatever page is shown.
 *
 * The tracker owns each assessment from the submitted upload to its final state: the upload, the
 * repeated start call that takes it through the malware scan, and the reading after that. Pages only
 * look at it, so leaving one stops nothing, and there is one poller per assessment by construction:
 * poll() does nothing while one is live.
 *
 * Everything is in memory and ends with the session: reset() aborts every call and forgets
 * everything, and an answer that still arrives finds its signal aborted. The typed cost stays in
 * here; it is not part of what the pages can read.
 *
 * Request volume: the assessment on the page keeps the poller's own pace (3 s, later 10 s). The
 * others wait that long times the number of live pollers, so together they ask about as often as one
 * would. While the tab is hidden, nobody polls more often than every 30 s.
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
} from "../api/assessments";
import { ApiError } from "../api/client";
import { abortableSleep, FAST_INTERVAL_MS, pollAssessment, type PollOutcome } from "../api/poller";
import { subscribe as onSessionChange } from "../auth/tokenStore";
import { describeError } from "../messages";
import type { UploadContentType } from "../upload/guard";

/** The migration options, as the sidebar names them (shell/navigation.tsx). */
export type OptionId = "on-prem-to-aws" | "aws-to-aws" | "azure-to-aws" | "gcp-to-aws";

export const HIDDEN_INTERVAL_MS = 30_000;
/** The backend expires an assessment that was not started 60 minutes after the upload form. */
export const PENDING_MAX_AGE_MS = 60 * 60_000;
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
  /** Chosen by whoever uploaded the file: render as text only. Null when not known. */
  readonly fileName: string | null;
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
  /** Why the polling stopped (phase `failed`). */
  readonly error: unknown;
}

export type TrackerNotice =
  | {
      readonly key: number;
      readonly kind: "complete" | "incomplete" | "slow" | "unknown";
      readonly assessmentId: string;
      readonly fileName: string | null;
    }
  | { readonly key: number; readonly kind: "upload_failed"; readonly correlationId: string | null };

export interface TrackerSnapshot {
  /** Newest first. */
  readonly assessments: readonly TrackedAssessment[];
  readonly notices: readonly TrackerNotice[];
}

export interface Submission {
  readonly option: OptionId;
  readonly file: Blob;
  readonly fileName: string;
  readonly contentType: UploadContentType;
  readonly currentMonthlyCost: string;
}

type Fields = { -readonly [K in keyof TrackedAssessment]: TrackedAssessment[K] };

type NewNotice<N = TrackerNotice> = N extends TrackerNotice ? Omit<N, "key"> : never;

/** The mutable record behind a TrackedAssessment. */
interface Entry {
  view: TrackedAssessment;
  cost: string | null;
  /** The live upload or poller. */
  live: AbortController | null;
  /** What to go back to when its page is closed while nothing runs and the page was still reading. */
  before: Pick<TrackedAssessment, "phase" | "state" | "error">;
  /** Work out the current wait again, because the pace changed. */
  repace: (() => void) | null;
  expiry: ReturnType<typeof setTimeout> | null;
}

const EMPTY: TrackerSnapshot = { assessments: [], notices: [] };

export class AssessmentTracker {
  private entries: Entry[] = [];
  private notices: readonly TrackerNotice[] = [];
  private snapshot: TrackerSnapshot = EMPTY;
  /** The assessments whose page is shown. A count: a page can be mounted before the last one is gone. */
  private readonly watching = new Map<string, number>();
  private readonly listeners = new Set<() => void>();
  private nextKey = 0;
  private session = new AbortController();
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
    const repace = (): void => this.entries.forEach((entry) => entry.repace?.());
    const stopListening = onSessionChange(() => this.reset());
    document.addEventListener("visibilitychange", repace);
    // Quietly: without the list, everything but the memory of earlier assessments works.
    this.firstHistory().catch(() => undefined);
    return () => {
      stopListening();
      document.removeEventListener("visibilitychange", repace);
      this.reset();
    };
  };

  private reset(): void {
    this.session.abort();
    this.session = new AbortController();
    for (const entry of this.entries) this.drop(entry);
    this.entries = [];
    this.notices = [];
    this.watching.clear();
    this.first = null;
    this.publish();
  }

  /** Upload a file and follow its assessment to the end. Resolves with the ID once the file is up. */
  submit(
    submission: Submission,
    onEntry: (key: number) => void,
    onTicket: () => void,
  ): Promise<string> {
    const { option, fileName, contentType, file } = submission;
    const entry = this.add({ option, fileName, running: true, tracked: true, phase: "uploading" });
    entry.cost = submission.currentMonthlyCost;
    const live = new AbortController();
    entry.live = live;
    this.publish();
    onEntry(entry.view.key);
    return this.upload(entry, live.signal, { fileName, size: file.size, contentType }, file, onTicket);
  }

  private async upload(
    entry: Entry,
    signal: AbortSignal,
    details: { readonly fileName: string; readonly size: number; readonly contentType: UploadContentType },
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
        entry.cost = null;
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
    this.notify({ kind: "upload_failed", correlationId: describeError(error).correlationId });
  }

  /** An assessment's page is shown: keep its state up to date until the returned function is called. */
  watch(option: OptionId, assessmentId: string): () => void {
    const entry = this.find(assessmentId) ?? this.add({ option, assessmentId });
    this.watching.set(assessmentId, (this.watching.get(assessmentId) ?? 0) + 1);
    this.withdraw(assessmentId);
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

  /** Start an assessment that waits for its cost. */
  start(assessmentId: string, currentMonthlyCost: string): void {
    const entry = this.find(assessmentId);
    if (entry === undefined || entry.live !== null) return;
    entry.cost = currentMonthlyCost;
    this.set(entry, { tracked: true, state: null });
    this.poll(entry);
  }

  /** Ask again after the polling has stopped. */
  retry(assessmentId: string): void {
    const entry = this.find(assessmentId);
    if (entry !== undefined) this.poll(entry);
  }

  /** The assessment was deleted. */
  forget(assessmentId: string): void {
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
    if (!session.aborted && !signal.aborted) this.adopt(history.rows);
    return history;
  }

  /** Take up what the list says is unfinished and recent. What is already known here is newer. */
  private adopt(rows: readonly HistoryRow[]): void {
    const now = Date.now();
    const taken = { PENDING: 0, QUEUED: 0 };
    const added: Entry[] = [];
    for (const row of rows) {
      const { assessmentId, fileName, status } = row;
      const known = this.find(assessmentId);
      if (known !== undefined && known.view.fileName === null) this.set(known, { fileName });
      if (status !== "PENDING" && status !== "QUEUED") {
        // Ended elsewhere, while nothing was asked here.
        if (known?.view.tracked === true && known.live === null && known.view.final === null && !this.shown(known)) {
          this.remove(known);
        }
        continue;
      }
      const left = (status === "PENDING" ? PENDING_MAX_AGE_MS : QUEUED_MAX_AGE_MS) - (now - Date.parse(row.createdAt));
      if (left <= 0 || taken[status] >= MAX_RESTORED) continue;
      if (known !== undefined) {
        // Its page was opened by a link before the list arrived.
        if (!known.view.tracked && known.view.final === null) {
          this.set(known, { tracked: true });
          if (status === "PENDING") this.expireIn(known, left);
        }
        if (status === "QUEUED" && known.view.phase === "needs_cost") {
          // Started elsewhere.
          this.set(known, { state: { status } });
          this.poll(known);
        }
        continue;
      }
      // The list has only one migration option so far.
      const entry = this.add({ option: "on-prem-to-aws", assessmentId, fileName, tracked: true, state: { status } });
      added.push(entry);
      taken[status] += 1;
      if (status === "PENDING") {
        this.set(entry, { phase: "needs_cost" });
        this.expireIn(entry, left);
      } else {
        // The list has just said how it is: the first question can wait, each a little longer.
        this.poll(entry, taken.QUEUED * FAST_INTERVAL_MS);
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
    const running = final === null && (entry.cost !== null || state?.status === "QUEUED");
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
      const cost = final === null ? entry.cost : null;
      return pollAssessment(this.config, assessmentId, cost, (next) => this.answered(entry, next), signal, deps);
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
    // The poller stops right after this one: it asks for the cost.
    if (state.status === "PENDING" && entry.cost === null) return;
    const known = entry.view.state;
    const waiting = state.status === "PENDING" || state.status === "QUEUED";
    if (known?.status === state.status && waiting) return;
    this.set(entry, { state, ...(waiting && { running: true, tracked: true }) });
  }

  private stopped(entry: Entry, outcome: PollOutcome): void {
    entry.live = null;
    const wasRunning = entry.view.running;
    if (outcome.kind === "settled") {
      const { state } = outcome;
      entry.cost = null;
      this.set(entry, { phase: "settled", running: false, final: state.status, state: this.shown(entry) ? state : null });
      if (wasRunning) this.tell(entry, state.status === "COMPLETED" ? "complete" : "incomplete");
    } else if (outcome.kind === "needs_cost") {
      this.set(entry, { phase: "needs_cost", running: false, state: { status: "PENDING" } });
      if (entry.view.tracked && entry.expiry === null) this.expireIn(entry, PENDING_MAX_AGE_MS);
    } else {
      this.set(entry, { phase: "timed_out", running: false });
      this.tell(entry, "slow");
    }
  }

  private failed(entry: Entry, error: unknown): void {
    entry.live = null;
    const gone = error instanceof ApiError && (error.status === 404 || error.status === 410);
    if (gone && !this.shown(entry)) {
      this.remove(entry);
      return;
    }
    const wasRunning = entry.view.running;
    // One that is gone stays only until its page, which says so, is closed.
    this.set(entry, { phase: "failed", running: false, error, ...(gone && { tracked: false }) });
    if (wasRunning && !gone) this.tell(entry, "unknown");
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
    const polling = this.entries.filter((other) => other.view.phase === "polling").length;
    const own = this.shown(entry) ? ms : ms * Math.max(1, polling);
    return document.visibilityState === "hidden" ? Math.max(own, HIDDEN_INTERVAL_MS) : own;
  }

  /** News for a user who is on another page. */
  private tell(entry: Entry, kind: "complete" | "incomplete" | "slow" | "unknown"): void {
    const { assessmentId, fileName } = entry.view;
    if (this.shown(entry) || assessmentId === null) return;
    this.withdraw(assessmentId);
    this.notify({ kind, assessmentId, fileName });
  }

  /** Its page is open, or there is something newer to say. */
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
      running: false,
      tracked: false,
      phase: "idle",
      state: null,
      final: null,
      error: null,
      ...fields,
    };
    const entry: Entry = { view, cost: null, live: null, before: view, repace: null, expiry: null };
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
    this.entries = this.entries.filter((other) => other !== entry);
    this.publish();
  }

  private publish(): void {
    this.snapshot = { assessments: this.entries.map((entry) => entry.view), notices: this.notices };
    for (const listener of this.listeners) listener();
  }
}
