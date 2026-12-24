import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { HazardObservation, Severity, Telemetry } from "../contract";
import { CarLink, nextRetry, OFF, parseMessage, socketUrl, type CarState } from "./carLink";

class FakeSocket {
  static all: FakeSocket[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((e: { data: unknown }) => void) | null = null;
  onclose: (() => void) | null = null;
  closed = false;
  binaryType = "";
  constructor(public url: string, public protocols: string[]) { FakeSocket.all.push(this); }
  close() { this.closed = true; }
  send(message: unknown) { this.onmessage?.({ data: JSON.stringify(message) }); }
}
const sockets = (path: string) => FakeSocket.all.filter(s => s.url.endsWith(path));
const stream = () => sockets("/v1/stream").at(-1)!;

const telemetry = (change: Partial<Telemetry> = {}): Telemetry => ({
  device_id: "mock-car", source: "mock", measured_at: "2026-01-01T00:00:00Z", location: { lat: 1, lon: 2, accuracy_m: 3, method: "gps" },
  heading_deg: 0, speed_mps: null, lidar_far_m: null, lidar_near_m: null, imu_z_g: null, ...change,
});
const hazard = (id: string, imu: boolean | null = null) => ({
  observation_id: id, hazard_class: "pothole", kind: "static", severity: { level: "high", reason: "mock" },
  confidence: { vision: .8, fused: .8 }, evidence: { imu_confirmed: imu },
}) as HazardObservation;
const high: Severity = { level: "high", reason: "mock" };

let state: CarState, link: CarLink, urls: number, revoked: string[];
beforeEach(() => {
  vi.useFakeTimers();
  vi.spyOn(Math, "random").mockReturnValue(0.5);
  vi.stubGlobal("WebSocket", FakeSocket);
  urls = 0; revoked = [];
  URL.createObjectURL = () => `blob:${++urls}`;
  URL.revokeObjectURL = url => { revoked.push(url); };
  FakeSocket.all = [];
  state = OFF;
  link = new CarLink("ws://car.test:8766", "secret-token", s => { state = s; });
});
afterEach(() => { link.stop(); vi.useRealTimers(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

describe("addresses and messages", () => {
  it("only accepts WebSocket addresses", () => {
    expect(socketUrl("ws://car:8766", "/v1/stream")).toBe("ws://car:8766/v1/stream");
    for (const bad of ["", "car", "https://car", "javascript:alert(1)"]) expect(socketUrl(bad, "/v1/stream")).toBeNull();
  });
  it("ignores what is not in the contract", () => {
    for (const bad of ["", "no", "null", "[]", '{"type":"telemetry"}', '{"type":"other","data":{}}', '{"type":"hazard","data":{}}', new Blob()]) expect(parseMessage(bad)).toBeNull();
  });
  it("waits longer each time, up to a limit", () => {
    expect(nextRetry(1000)).toBe(1700);
    expect(nextRetry(9999)).toBe(10_000);
  });
});

describe("CarLink", () => {
  it("is off without an address or token", () => {
    new CarLink("", "t", s => { state = s; }).start();
    new CarLink("ws://car", "", s => { state = s; }).start();
    expect(state.connection).toBe("off");
    expect(FakeSocket.all).toHaveLength(0);
  });

  it("sends the token as a subprotocol, never in the address", () => {
    link.start();
    stream().onopen!();
    expect(FakeSocket.all.map(s => s.protocols)).toEqual([["bearer", "secret-token"], ["bearer", "secret-token"]]);
    expect(FakeSocket.all.some(s => s.url.includes("secret"))).toBe(false);
  });

  it("is live with telemetry and stale 3 s after the last one", () => {
    link.start();
    stream().onopen!();
    expect(state.connection).toBe("connecting");
    stream().send({ type: "telemetry", data: telemetry() });
    expect(state.connection).toBe("live");
    vi.advanceTimersByTime(2900);
    expect(state.connection).toBe("live");
    stream().send({ type: "health", data: { sensors: {} } });       // other messages do not make it fresh
    vi.advanceTimersByTime(700);
    expect(state.connection).toBe("stale");
    stream().send({ type: "telemetry", data: telemetry() });
    expect(state.connection).toBe("live");
  });

  it("drops an impossible position but keeps the readings", () => {
    link.start();
    stream().send({ type: "telemetry", data: telemetry({ location: { lat: 200, lon: 2, accuracy_m: 1, method: "gps" }, speed_mps: 5 }) });
    expect(state.telemetry).toMatchObject({ location: null, speed_mps: 5 });
  });

  it("reconnects with growing pauses, and quickly again after a message", () => {
    link.start();
    stream().onclose!();
    vi.advanceTimersByTime(999);
    expect(sockets("/v1/stream")).toHaveLength(1);
    vi.advanceTimersByTime(1);
    expect(sockets("/v1/stream")).toHaveLength(2);
    stream().onclose!();
    vi.advanceTimersByTime(1000);
    expect(sockets("/v1/stream")).toHaveLength(2);
    vi.advanceTimersByTime(700);
    expect(sockets("/v1/stream")).toHaveLength(3);
    stream().send({ type: "telemetry", data: telemetry() });
    stream().onclose!();
    expect(state.connection).toBe("stale");
    vi.advanceTimersByTime(1000);
    expect(sockets("/v1/stream")).toHaveLength(4);
  });

  it("replaces a connection that stays open but silent", () => {
    link.start();
    const first = stream();
    first.send({ type: "telemetry", data: telemetry() });
    vi.advanceTimersByTime(12_000);
    expect(first.closed).toBe(true);
    expect(sockets("/v1/stream")).toHaveLength(2);
  });

  it("keeps one alert per observation, newest first and limited", () => {
    link.start();
    stream().send({ type: "hazard", data: hazard("a"), alert: { level: "medium", reason: "mock" } });
    stream().send({ type: "hazard", data: hazard("b"), alert: high });
    stream().send({ type: "hazard", data: hazard("a"), alert: high });
    expect(state.alerts.map(a => [a.observation.observation_id, a.alert.level])).toEqual([["a", "high"], ["b", "high"]]);
    const at = state.alerts[1]!.at;
    vi.advanceTimersByTime(50);
    stream().send({ type: "hazard", data: hazard("b", true), alert: null });    // an update is not a new warning
    expect(state.alerts.map(a => a.observation.observation_id)).toEqual(["a", "b"]);
    expect(state.alerts[1]).toMatchObject({ at, observation: { evidence: { imu_confirmed: true } } });
    stream().send({ type: "hazard", data: hazard("c"), alert: null });
    expect(state.alerts).toHaveLength(2);
    expect(state.hazards[0]!.observation.observation_id).toBe("c");             // the map still gets it
    for (let i = 0; i < 300; i++) stream().send({ type: "hazard", data: hazard(`n${i}`), alert: high });
    expect([state.alerts.length, state.hazards.length]).toEqual([30, 200]);
  });

  it("frees pictures and closes everything", () => {
    link.start();
    stream().onopen!();
    stream().send({ type: "telemetry", data: telemetry() });
    const preview = sockets("/v1/preview")[0]!;
    for (let i = 0; i < 3; i++) preview.onmessage!({ data: new Blob(["x"]) });
    expect(state.previewUrl).toBe("blob:3");
    expect(revoked).toEqual(["blob:1"]);
    vi.advanceTimersByTime(3500);
    expect(state.previewUrl).toBeNull();
    link.stop();
    expect(revoked).toEqual(["blob:1", "blob:2", "blob:3"]);
    expect(FakeSocket.all.every(s => s.closed)).toBe(true);
    const count = FakeSocket.all.length;
    vi.advanceTimersByTime(60_000);
    expect(FakeSocket.all).toHaveLength(count);
    expect(vi.getTimerCount()).toBe(0);
  });
});
