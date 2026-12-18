/**
 * Drive one assessment to a final state.
 *
 * PENDING means the malware scan has not tagged the upload yet (or the worker put the item back
 * because the tag was missing), so the start call is repeated; it is idempotent on the server.
 * QUEUED means the worker has it, so the assessment is read until it settles. A 503 is retried
 * after its Retry-After a few times, then reported. Polling backs off and stops after a bound.
 */

import type { AppConfig } from "../config";
import { getAssessment, startAssessment, type AssessmentState } from "./assessments";
import { ApiError } from "./client";

export const FAST_INTERVAL_MS = 3_000;
export const SLOW_INTERVAL_MS = 10_000;
export const FAST_PHASE_MS = 60_000;
export const MAX_POLL_MS = 20 * 60_000;
export const MAX_CONSECUTIVE_UNAVAILABLE = 5;

export type PollOutcome =
  | { readonly kind: "settled"; readonly state: AssessmentState }
  | { readonly kind: "needs_cost" }
  | { readonly kind: "timed_out" };

export interface PollDeps {
  readonly start: typeof startAssessment;
  readonly get: typeof getAssessment;
  readonly sleep: (ms: number, signal?: AbortSignal) => Promise<void>;
  readonly now: () => number;
}

function abortableSleep(ms: number, signal?: AbortSignal): Promise<void> {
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

export function isFinal(state: AssessmentState): boolean {
  return state.status !== "PENDING" && state.status !== "QUEUED";
}

export async function pollAssessment(
  config: AppConfig,
  assessmentId: string,
  currentMonthlyCost: string | null,
  onState: (state: AssessmentState) => void,
  signal?: AbortSignal,
  deps: PollDeps = defaultDeps,
): Promise<PollOutcome> {
  const began = deps.now();
  let last: AssessmentState | null = null;
  let unavailable = 0;

  for (;;) {
    if (signal?.aborted) throw new DOMException("Aborted", "AbortError");
    const lastStatus: AssessmentState["status"] | null = last === null ? null : last.status;
    const startWith: string | null =
      lastStatus === null || lastStatus === "PENDING" ? currentMonthlyCost : null;
    try {
      const state: AssessmentState =
        startWith !== null
          ? await deps.start(config, assessmentId, startWith)
          : await deps.get(config, assessmentId);
      unavailable = 0;
      last = state;
      onState(state);
      if (isFinal(state)) {
        // The start answer for COMPLETED carries no result; read the full document.
        if (state.status === "COMPLETED" && state.result === null) {
          const full = await deps.get(config, assessmentId);
          onState(full);
          return { kind: "settled", state: full };
        }
        return { kind: "settled", state };
      }
      if (state.status === "PENDING" && currentMonthlyCost === null) return { kind: "needs_cost" };
    } catch (error) {
      if (!(error instanceof ApiError) || error.status !== 503) throw error;
      unavailable += 1;
      if (unavailable >= MAX_CONSECUTIVE_UNAVAILABLE) throw error;
      await deps.sleep(Math.max(error.retryAfterSeconds ?? 5, 2) * 1000, signal);
      continue;
    }

    const elapsed = deps.now() - began;
    if (elapsed >= MAX_POLL_MS) return { kind: "timed_out" };
    await deps.sleep(elapsed < FAST_PHASE_MS ? FAST_INTERVAL_MS : SLOW_INTERVAL_MS, signal);
  }
}
