import { describe, expect, it } from "vitest";
import type { DeviceSummary, HazardFeature, HazardObservation, Telemetry, TrackPoint } from "../contract";
import { between, distanceM, extendTrail, Glide, lastKnown, livePins, metresToPixels, storedMatch, storedTrail, turn, type LonLat } from "./geo";

const M = 1 / 111_195;                  // degrees of latitude in a metre
const at = (metres: number): LonLat => [77, metres * M];

const observation = (metres: number, change: object = {}) => ({
  observation_id: "live-1", hazard_class: "pothole", kind: "static", detected_at: "2026-01-01T10:00:00Z",
  location: { lat: metres * M, lon: 77, accuracy_m: 3, method: "gps" }, ...change,
}) as HazardObservation;
const stored = (metres: number, change: object = {}) => ({
  id: `stored-${metres}`, geometry: { type: "Point", coordinates: at(metres) },
  properties: { hazard_class: "pothole", status: "confirmed", accuracy_m: 3, last_seen_at: "2026-01-01T09:00:00Z", ...change },
}) as HazardFeature;

describe("movement", () => {
  it("turns the short way", () => {
    expect(turn(350, 10, 0.5)).toBeCloseTo(0);
    expect(turn(10, 350, 0.25)).toBeCloseTo(5);
    expect(turn(90, 180, 0.5)).toBeCloseTo(135);
    expect(turn(0, 0, 1)).toBe(0);
  });
  it("measures distances and pixels", () => {
    expect(distanceM(at(0), at(100))).toBeCloseTo(100, 0);
    expect(metresToPixels(100, 0, 16)).toBeCloseTo(83.8, 0);
    expect(between([179.9, 0], [-179.9, 0], 0.5)[0]).toBeCloseTo(-180);
    expect(between(at(0), at(10), 1)).toEqual(at(10));
  });
  it("glides between messages and does not run past the target", () => {
    const g = new Glide();
    expect(g.at(0)).toBeNull();
    expect(g.moveTo({ at: at(0), heading: 350 }, 0)).toBe(true);
    expect(g.moveTo({ at: at(2), heading: 10 }, 200)).toBe(false);
    expect(g.at(300)!.at[1] / M).toBeCloseTo(1);
    expect(g.at(300)!.heading! % 360).toBeCloseTo(0);
    expect(g.at(9000)!.at).toEqual(at(2));
    g.moveTo({ at: at(4), heading: null }, 300);
    expect(g.at(300)!.heading).toBeNull();
  });
  it("starts the next step where the car is shown, without going back", () => {
    const g = new Glide();
    g.moveTo({ at: at(0), heading: 0 }, 0);
    g.moveTo({ at: at(2), heading: 0 }, 200);
    g.moveTo({ at: at(4), heading: 0 }, 300);       // came early, halfway
    expect(g.at(300)!.at[1] / M).toBeCloseTo(1);
  });
  it("does not glide across a jump or with reduced motion", () => {
    const g = new Glide();
    g.moveTo({ at: at(0), heading: 0 }, 0);
    expect(g.moveTo({ at: at(500), heading: 90 }, 200)).toBe(true);
    expect(g.at(201)).toEqual({ at: at(500), heading: 90 });
    g.moveTo({ at: at(502), heading: 90 }, 400, true);
    expect(g.at(400)!.at).toEqual(at(502));
  });
});

describe("trail", () => {
  it("skips tiny steps, breaks at jumps and stays limited", () => {
    let trail = extendTrail([], at(0), true);
    expect(extendTrail(trail, at(1), false)).toBe(trail);
    trail = extendTrail(trail, at(10), false);
    trail = extendTrail(trail, at(500), false);
    expect(trail.map(l => l.length)).toEqual([2, 1]);
    for (let i = 1; i < 2000; i++) trail = extendTrail(trail, at(500 + i * 5), false);
    expect(trail.flat()).toHaveLength(1500);
    expect(trail.at(-1)!.at(-1)).toEqual(at(500 + 1999 * 5));
  });
  it("breaks stored points at gaps", () => {
    const p = (m: number, time: string) => ({ lat: m * M, lon: 77, recorded_at: `2026-01-01T${time}Z` }) as TrackPoint;
    expect(storedTrail([p(0, "10:00:00"), p(8, "10:00:01"), p(16, "10:30:00"), p(900, "10:30:01")]).map(l => l.length)).toEqual([2, 1, 1]);
  });
});

describe("last known position", () => {
  const device = (id: string, time: string | null) => ({
    device_id: id, last_position: time && { lat: 1, lon: 2, recorded_at: time, source: "live" },
  }) as DeviceSummary;
  const t = { device_id: "a", source: "live", measured_at: "2026-01-01T10:00:00Z", location: { lat: 5, lon: 6 } } as Telemetry;
  it("leaves out the live car only while it is live", () => {
    const devices = [device("a", "2026-01-01T09:00:00Z"), device("b", "2026-01-01T09:00:00Z"), device("c", null)];
    expect(lastKnown(devices, t, "live").map(d => d.device_id)).toEqual(["b"]);
    expect(lastKnown(devices, t, "stale")[0]).toMatchObject({ device_id: "a", at: [6, 5], time: t.measured_at });
  });
  it("uses the newer of the stored and the last live position", () => {
    expect(lastKnown([device("a", "2026-01-01T11:00:00Z")], t, "stale")[0]!.at).toEqual([2, 1]);
    expect(lastKnown([device("a", "2026-01-01T11:00:00Z")], { ...t, location: null }, "live")).toHaveLength(1);
    expect(lastKnown([], null, "off")).toEqual([]);
  });
});

describe("live and stored hazards", () => {
  it("matches the nearest one of the same class", () => {
    expect(storedMatch(observation(0), [stored(9), stored(4)])?.id).toBe("stored-4");
    expect(storedMatch(observation(0), [stored(25)])).toBeNull();
    expect(storedMatch(observation(0), [stored(2, { hazard_class: "debris" })])).toBeNull();
  });
  it("looks further when positions are poor, within a limit", () => {
    expect(storedMatch(observation(0), [stored(20, { accuracy_m: 20 })])).not.toBeNull();
    expect(storedMatch(observation(0), [stored(40, { accuracy_m: 100 })])).toBeNull();
  });
  it("does not hide a new sighting behind a resolved hazard", () => {
    expect(storedMatch(observation(0), [stored(1, { status: "resolved" })])).toBeNull();
    expect(storedMatch(observation(0), [stored(1, { status: "resolved", last_seen_at: "2026-01-01T10:00:00Z" })])).not.toBeNull();
  });
  it("pins only what has a place, is not stored and has not expired", () => {
    const pins = (change: object, hazards: HazardFeature[], now: number) => livePins([{ observation: observation(0, change), at: 0 }], hazards, now).length;
    expect(pins({}, [], 1e9)).toBe(1);
    expect(pins({}, [stored(3)], 0)).toBe(0);
    expect(pins({ location: null }, [], 0)).toBe(0);
    expect(pins({ kind: "dynamic" }, [], 5000)).toBe(1);
    expect(pins({ kind: "dynamic" }, [], 6000)).toBe(0);
  });
});
