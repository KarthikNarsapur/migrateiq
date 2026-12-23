/**
 * Drive one assessment to a final state.
 *
 * PENDING means the malware scan has not tagged the upload yet (or the worker put the item back
 * because the tag was missing), so the start call is repeated; it is idempotent on the server.
 * READING means that a connected account is still being read: the same call, at the slow pace, with a bound of its own.
 * QUEUED means the worker has it, so the assessment is read until it settles. A 503, a 429 or a
 * network failure is retried a few times, after the Retry-After if there is one, then reported.
 * Polling backs off and stops after a bound, which starts again when the scan is done and the
 * assessment is queued. After an abort nothing is reported any more, not even
 * an answer that still arrives.
 */

import type { AppConfig } from "../config";
import { getAssessment, startAssessment, type AssessmentState, type StartInput } from "./assessments";
import { ApiError } from "./client";

export const FAST_INTERVAL_MS = 3_000;
export const SLOW_INTERVAL_MS = 10_000;
export const FAST_PHASE_MS = 60_000;
export const MAX_POLL_MS = 20 * 60_000;
/** The service ends a reading that is not done after 60 minutes. */
export const MAX_READING_MS = 65 * 60_000;
/** One round counts for at most this much of the bound: a longer one means that the computer slept. */
export const MAX_COUNTED_ROUND_MS = 120_000;
/** Tries, the first one included. */
export const MAX_CONSECUTIVE_UNAVAILABLE = 5;

export type PollOutcome =
  | { readonly kind: "settled"; readonly state: AssessmentState }
  | { readonly kind: "needs_cost" }
  | { readonly kind: "timed_out" };

export interface PollDeps {
  readonly start: typeof startAssessment;
  readonly get: typeof getAssessment;
  /** "retry" is the wait the service asked for; the wait between two polls may be stretched. */
  readonly sleep: (ms: number, signal: AbortSignal | undefined, why: "poll" | "retry") => Promise<void>;
  readonly now: () => number;
}

export function abortableSleep(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new DOMException("Aborted", "AbortError"));
      return;
    }
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    function onAbort(): void {
      clearTimeout(timer);
      reject(new DOMException("Aborted", "AbortError"));
    }
    signal?.addEventListener("abort", onAbort, { once: true });
  });
}

const defaultDeps: PollDeps = {
  start: startAssessment,
  get: getAssessment,
  sleep: abortableSleep,
  now: () => Date.now(),
};

function checkAborted(signal?: AbortSignal): void {
  if (signal?.aborted) throw new DOMException("Aborted", "AbortError");
}

export function isFinal(state: AssessmentState): boolean {
  return state.status !== "READING" && state.status !== "PENDING" && state.status !== "QUEUED";
}

function isPassing(error: unknown): boolean {
  if (error instanceof ApiError) return error.status === 503 || error.status === 429;
  return error instanceof TypeError; // what fetch() throws when there is no answer at all
}

export async function pollAssessment(
  config: AppConfig,
  assessmentId: string,
  /** Null when it is not known here, so that the assessment can only be read. */
  input: StartInput | null,
  onState: (state: AssessmentState) => void,
  signal?: AbortSignal,
  deps: PollDeps = defaultDeps,
): Promise<PollOutcome> {
  let elapsed = 0;
  let counted = deps.now();
  let requeued = false;
  let last: AssessmentState | null = null;
  let unavailable = 0;

  for (;;) {
    checkAborted(signal);
    const now = deps.now();
    elapsed += Math.min(Math.max(now - counted, 0), MAX_COUNTED_ROUND_MS);
    counted = now;
    const lastStatus: AssessmentState["status"] | null = last === null ? null : last.status;
    const startWith: StartInput | null =
      lastStatus === null || lastStatus === "READING" || lastStatus === "PENDING" ? input : null;
    try {
      const state: AssessmentState =
        startWith !== null
          ? await deps.start(config, assessmentId, startWith, signal)
          : await deps.get(config, assessmentId, signal);
      checkAborted(signal);
      unavailable = 0;
      if (lastStatus === "PENDING" && state.status === "QUEUED" && !requeued) {
        // The scan had its time; now the queue gets its own. Once: the worker can put it back.
        requeued = true;
        elapsed = 0;
      }
      if (lastStatus === "READING" && state.status !== "READING") elapsed = 0;
      last = state;
      onState(state);
      if (isFinal(state)) {
        // The start answer for COMPLETED carries no result; read the full document.
        if (state.status === "COMPLETED" && state.result === null) {
          const full = await deps.get(config, assessmentId, signal);
          checkAborted(signal);
          onState(full);
          return { kind: "settled", state: full };
        }
        return { kind: "settled", state };
      }
      if (state.status === "PENDING" && input === null) return { kind: "needs_cost" };
    } catch (error) {
      checkAborted(signal);
      if (!isPassing(error)) throw error;
      unavailable += 1;
      if (unavailable >= MAX_CONSECUTIVE_UNAVAILABLE) throw error;
      const wait = error instanceof ApiError ? error.retryAfterSeconds : null;
      await deps.sleep(Math.max(wait ?? 5, 2) * 1000, signal, "retry");
      continue;
    }

    const reading = last.status === "READING";
    if (elapsed >= (reading ? MAX_READING_MS : MAX_POLL_MS)) return { kind: "timed_out" };
    await deps.sleep(!reading && elapsed < FAST_PHASE_MS ? FAST_INTERVAL_MS : SLOW_INTERVAL_MS, signal, "poll");
  }
}
