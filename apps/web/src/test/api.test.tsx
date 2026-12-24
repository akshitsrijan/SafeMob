import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, ApiError } from "../api";
import { usePolled } from "../lib/usePolled";
import { Dashboard } from "../screens/Dashboard";
import { Performance } from "../screens/Performance";

const answer = (status: number, body: unknown = {}) => new Response(typeof body === "string" ? body : JSON.stringify(body), { status });
const fetchMock = vi.fn<typeof fetch>();
beforeEach(() => { fetchMock.mockReset(); vi.stubGlobal("fetch", fetchMock); });
afterEach(() => { cleanup(); vi.useRealTimers(); vi.unstubAllGlobals(); hide(false); });

function hide(hidden: boolean) {
  Object.defineProperty(document, "hidden", { configurable: true, value: hidden });
  document.dispatchEvent(new Event("visibilitychange"));
}
const failure = async (p: Promise<unknown>) => { try { await p; } catch (e) { return e; } throw new Error("should have failed"); };

describe("api", () => {
  it("sends the token in a header, never in the address", async () => {
    fetchMock.mockResolvedValue(answer(200, { a: 1 }));
    expect(await api("/v1/stats", "secret-code")).toEqual({ a: 1 });
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toBe("/v1/stats");
    expect((init!.headers as Record<string, string>).Authorization).toBe("Bearer secret-code");
  });
  it("tells refused codes, missing endpoints and server faults apart", async () => {
    for (const [status, auth] of [[401, true], [403, true], [404, false], [500, false]] as const) {
      fetchMock.mockResolvedValueOnce(answer(status));
      const e = await failure(api("/x", "t")) as ApiError;
      expect(e).toBeInstanceOf(ApiError);
      expect([e.status, e.auth]).toEqual([status, auth]);
    }
  });
  it("reports offline and unreadable answers with status 0", async () => {
    fetchMock.mockRejectedValueOnce(new TypeError("failed"));
    expect(await failure(api("/x", "t"))).toMatchObject({ status: 0, message: "The server could not be reached" });
    fetchMock.mockResolvedValueOnce(answer(200, "<html>"));
    expect(await failure(api("/x", "t"))).toMatchObject({ status: 0, message: "The server sent an answer that could not be read" });
  });
  it("passes on a cancellation unchanged", async () => {
    const stop = new AbortController();
    fetchMock.mockImplementation((_, init) => new Promise((_resolve, reject) => init!.signal!.addEventListener("abort", () => reject(init!.signal!.reason))));
    const result = failure(api("/x", "t", stop.signal));
    stop.abort();
    expect(await result).toMatchObject({ name: "AbortError" });
  });
});

function Probe({ token = "t" }: { token?: string }) {
  const p = usePolled<{ n: number }>("/x", token, 1000);
  return <p>{`data ${p.data?.n ?? "none"}, error ${p.error?.status ?? "none"}`}</p>;
}
const tick = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

describe("polling", () => {
  it("keeps old data with an error, and recovers", async () => {
    vi.useFakeTimers();
    fetchMock.mockResolvedValueOnce(answer(200, { n: 1 })).mockRejectedValueOnce(new TypeError()).mockResolvedValue(answer(200, { n: 2 }));
    render(<Probe />);
    await tick(0);
    screen.getByText("data 1, error none");
    await tick(1000);
    screen.getByText("data 1, error 0");
    await tick(1000);
    screen.getByText("data 2, error none");
  });
  it("drops the data of another access code", async () => {
    vi.useFakeTimers();
    fetchMock.mockResolvedValueOnce(answer(200, { n: 1 })).mockResolvedValue(answer(401));
    const view = render(<Probe />);
    await tick(0);
    view.rerender(<Probe token="other" />);
    screen.getByText("data none, error none");
    await tick(0);
    screen.getByText("data none, error 401");
  });
  it("pauses in a hidden tab and asks at once when it is visible again", async () => {
    vi.useFakeTimers();
    fetchMock.mockImplementation(async () => answer(200, { n: 1 }));
    render(<Probe />);
    await tick(0);
    hide(true);
    await tick(10_000);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    await act(async () => { hide(false); });
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });
});

const PERIOD = { hours: 24, includeTest: false };
describe("screens", () => {
  it("say so when the server does not have the endpoint yet", async () => {
    fetchMock.mockImplementation(async () => answer(404));
    render(<Dashboard token="t" period={PERIOD} setPeriod={() => {}} />);
    await screen.findByText("Statistics not available yet");
  });
  it("never call the confirmation rate accuracy, and label validation figures", async () => {
    fetchMock.mockResolvedValue(answer(200, {
      generated_at: "2026-12-23T08:00:00Z", window: { since: "2026-12-22T08:00:00Z", until: "2026-12-23T08:00:00Z" }, include_test: false, device_id: null,
      model_versions: ["<b>mock-model</b>"], observations: 4, vision_confidence_avg: null, fused_confidence_avg: 0.5, imu_checked: 0, imu_confirmed: 0,
      imu_confirmation_rate: null, hazards: 2, hazards_confirmed: 1, hazard_confirmation_rate: 0.5, by_class: [],
      runtime: { samples: 0, latest_at: null, fps_avg: null, inference_ms_avg: null, inference_ms_p95_max: null },
      validation: { precision: 0.7, recall: 0.4, map50: 0.5, map50_95: 0.3, note: "mock note" },
    }));
    const { container } = render(<Performance token="t" period={PERIOD} setPeriod={() => {}} devices={[]} />);
    await screen.findByText("Validation precision");
    expect(container.textContent).not.toMatch(/accura/i);
    expect(container.textContent).toContain("<b>mock-model</b>");       // shown as text, not as HTML
    expect(screen.getByText("Bump sensor confirmation rate").parentElement!.textContent).toContain("not measured");
    expect(screen.getByText("Pictures per second").parentElement!.textContent).toContain("not measured");
  });
});
