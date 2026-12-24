import { describe, expect, it, vi } from "vitest";
import type { AssessmentState } from "../src/api/assessments";
import { ApiError } from "../src/api/client";
import { MAX_CONSECUTIVE_UNAVAILABLE, MAX_POLL_MS, MAX_READING_MS, pollAssessment, type PollDeps } from "../src/api/poller";
import { testConfig } from "./helpers";

const config = testConfig();
const ID = "0b9f1c1e-4a6e-4f37-9a43-5d5a2b1c9e10";
const INPUT = { currentMonthlyCost: "5", region: "eu-west-1" };
const RESULT = { summary: {}, tco: {}, servers: [] };

function deps(start: AssessmentState[], get: AssessmentState[], clock = { t: 0 }): PollDeps {
  const startMock = vi.fn(async () => {
    const next = start.shift();
    if (!next) throw new Error("unexpected start call");
    return next;
  });
  const getMock = vi.fn(async () => {
    const next = get.shift();
    if (!next) throw new Error("unexpected get call");
    return next;
  });
  return {
    start: startMock,
    get: getMock,
    sleep: async (ms: number) => {
      clock.t += ms;
    },
    now: () => clock.t,
  };
}

describe("pollAssessment", () => {
  it("repeats start while the scan is pending, then reads until completed", async () => {
    const d = deps(
      [{ status: "PENDING" }, { status: "PENDING" }, { status: "QUEUED" }],
      [{ status: "QUEUED" }, { status: "COMPLETED", result: RESULT }],
    );
    const seen: string[] = [];
    const outcome = await pollAssessment(config, ID, { ...INPUT, currentMonthlyCost: "100" }, (s) => seen.push(s.status), undefined, d);
    expect(outcome).toEqual({ kind: "settled", state: { status: "COMPLETED", result: RESULT } });
    expect(seen).toEqual(["PENDING", "PENDING", "QUEUED", "QUEUED", "COMPLETED"]);
    expect(d.start).toHaveBeenCalledTimes(3);
    expect(d.start).toHaveBeenCalledWith(config, ID, { ...INPUT, currentMonthlyCost: "100" }, undefined);
  });

  it("goes back to start when the worker returns the item to pending", async () => {
    const d = deps(
      [{ status: "QUEUED" }, { status: "REJECTED" }],
      [{ status: "PENDING" }],
    );
    const outcome = await pollAssessment(config, ID, INPUT, () => undefined, undefined, d);
    expect(outcome).toEqual({ kind: "settled", state: { status: "REJECTED" } });
  });

  it("reads the full result when start answers COMPLETED without one", async () => {
    const d = deps([{ status: "COMPLETED", result: null }], [{ status: "COMPLETED", result: RESULT }]);
    const outcome = await pollAssessment(config, ID, INPUT, () => undefined, undefined, d);
    expect(outcome).toEqual({ kind: "settled", state: { status: "COMPLETED", result: RESULT } });
  });

  it("asks for the cost when an assessment opened by link has not started", async () => {
    const d = deps([], [{ status: "PENDING" }]);
    await expect(pollAssessment(config, ID, null, () => undefined, undefined, d)).resolves.toEqual({
      kind: "needs_cost",
    });
    expect(d.start).not.toHaveBeenCalled();
  });

  it("asks every 10 s while an account is being read, then has the whole normal time", async () => {
    const clock = { t: 0 };
    const waits: number[] = [];
    const states: AssessmentState[] = [
      ...Array.from({ length: 300 }, (): AssessmentState => ({ status: "READING" })), // 50 minutes
      { status: "PENDING" },
      { status: "PENDING" },
      { status: "FAILED" },
    ];
    const d = {
      ...deps(states, [], clock),
      sleep: async (ms: number) => {
        waits.push(ms);
        clock.t += ms;
      },
    };
    await expect(pollAssessment(config, ID, INPUT, () => undefined, undefined, d)).resolves.toMatchObject({ kind: "settled" });
    expect(new Set(waits.slice(0, 300))).toEqual(new Set([10_000]));
    expect(waits.slice(300)).toEqual([3_000, 3_000]);
    expect(d.get).not.toHaveBeenCalled();
  });

  it("stops asking about a reading after a bound", async () => {
    const clock = { t: 0 };
    const d = { ...deps([], [], clock), get: vi.fn(async (): Promise<AssessmentState> => ({ status: "READING" })) };
    await expect(pollAssessment(config, ID, null, () => undefined, undefined, d)).resolves.toEqual({ kind: "timed_out" });
    expect(clock.t).toBe(MAX_READING_MS);
    expect(d.start).not.toHaveBeenCalled();
  });

  it("retries a 503 after Retry-After, then gives up", async () => {
    const clock = { t: 0 };
    const d = {
      ...deps([], [], clock),
      start: vi.fn(async (): Promise<AssessmentState> => {
        throw new ApiError(503, "abcdefgh", 7);
      }),
    };
    await expect(pollAssessment(config, ID, INPUT, () => undefined, undefined, d)).rejects.toMatchObject({ status: 503 });
    expect(d.start).toHaveBeenCalledTimes(MAX_CONSECUTIVE_UNAVAILABLE);
    expect(clock.t).toBe((MAX_CONSECUTIVE_UNAVAILABLE - 1) * 7000);
  });

  it("retries a 429 and a network failure in the same way", async () => {
    for (const error of [new ApiError(429, null, 9), new TypeError("Failed to fetch")]) {
      const clock = { t: 0 };
      const d = deps([{ status: "REJECTED" }], [], clock);
      vi.mocked(d.start).mockRejectedValueOnce(error);
      await expect(pollAssessment(config, ID, INPUT, () => undefined, undefined, d)).resolves.toMatchObject({ kind: "settled" });
      expect(clock.t).toBe(error instanceof ApiError ? 9000 : 5000);
    }
  });

  it("reports nothing that arrives after an abort", async () => {
    const controller = new AbortController();
    const seen = vi.fn();
    const d = deps([{ status: "REJECTED" }], []);
    const polling = pollAssessment(config, ID, INPUT, seen, controller.signal, d);
    controller.abort();
    await expect(polling).rejects.toThrow(/Abort/);
    expect(seen).not.toHaveBeenCalled();
  });

  it("does not retry other errors such as 404 or 410", async () => {
    for (const status of [404, 410, 400]) {
      const d = {
        ...deps([], []),
        get: vi.fn(async (): Promise<AssessmentState> => {
          throw new ApiError(status, null);
        }),
      };
      await expect(pollAssessment(config, ID, null, () => undefined, undefined, d)).rejects.toMatchObject({ status });
      expect(d.get).toHaveBeenCalledOnce();
    }
  });

  it("stops after the polling bound", async () => {
    const clock = { t: 0 };
    const d = {
      ...deps([{ status: "QUEUED" }], [], clock),
      get: vi.fn(async (): Promise<AssessmentState> => ({ status: "QUEUED" })),
    };
    await expect(pollAssessment(config, ID, INPUT, () => undefined, undefined, d)).resolves.toEqual({ kind: "timed_out" });
    expect(clock.t).toBeGreaterThanOrEqual(MAX_POLL_MS);
  });

  it("does not count a sleep of the computer, and gives the queue its own time", async () => {
    const clock = { t: 0 };
    let sleeps = 0;
    const queue: AssessmentState[] = [{ status: "PENDING" }, { status: "PENDING" }, { status: "QUEUED" }];
    const d = {
      ...deps(queue, [], clock),
      get: vi.fn(async (): Promise<AssessmentState> => ({ status: "QUEUED" })),
      sleep: async (ms: number) => {
        sleeps += 1;
        clock.t += sleeps === 1 || sleeps === 5 ? 25 * 60_000 : ms;
      },
    };
    await expect(pollAssessment(config, ID, INPUT, () => undefined, undefined, d)).resolves.toEqual({ kind: "timed_out" });
    // Two sleeps, and nearly the whole bound awake after the start.
    expect(clock.t).toBeGreaterThan(2 * 25 * 60_000 + MAX_POLL_MS - 3 * 60_000);
  });

  it("restarts the bound for the queue once only", async () => {
    const clock = { t: 0 };
    let n = 0;
    const answer = async (): Promise<AssessmentState> => ({ status: (n += 1) % 2 === 0 ? "QUEUED" : "PENDING" });
    const d = { ...deps([], [], clock), start: vi.fn(answer), get: vi.fn(answer) };
    await expect(pollAssessment(config, ID, INPUT, () => undefined, undefined, d)).resolves.toEqual({ kind: "timed_out" });
    expect(clock.t).toBeLessThan(MAX_POLL_MS + 60_000);
  });

  it("stops when aborted", async () => {
    const controller = new AbortController();
    controller.abort();
    await expect(
      pollAssessment(config, ID, INPUT, () => undefined, controller.signal, deps([], [])),
    ).rejects.toThrow(/Abort/);
  });
});
