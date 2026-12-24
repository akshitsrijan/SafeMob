import { describe, expect, it } from "vitest";
import type { HazardObservation, Level } from "../contract";
import { readAddress } from "../lib/address";
import { nextAlert, type CarAlert } from "../lib/alerts";
import { axisTicks, fillBuckets } from "../lib/buckets";
import { ago, decimal, metres, percent } from "../lib/format";
import { href, readRoute } from "../lib/router";

describe("readings", () => {
  it("never shows a missing reading as 0", () => {
    expect(metres(null)).toBe("not measured");
    expect(percent(null)).toBe("not measured");
    expect(decimal(undefined)).toBe("not measured");
    expect(metres(0)).toBe("0.00 m");
  });
  it("says how old something is", () => {
    const now = Date.parse("2026-12-23T12:00:00Z");
    expect(ago("2026-12-23T11:59:00Z", now)).toBe("1 minute ago");
    expect(ago("2026-12-23T07:00:00Z", now)).toBe("5 hours ago");
    expect(ago("nonsense", now)).toBe("not known");
  });
});

describe("car address", () => {
  it("adds what people leave out", () => {
    expect(readAddress(" 192.168.1.50 ")).toBe("ws://192.168.1.50:8766");
    expect(readAddress("wss://jetson.example/path?token=x")).toBe("wss://jetson.example");
    expect(readAddress("ws://a:9000")).toBe("ws://a:9000");
    expect(readAddress("")).toBe("");
  });
  it("refuses other addresses", () => {
    expect(() => readAddress("http://a")).toThrow();
    expect(() => readAddress("ws://")).toThrow();
  });
});

describe("alerts", () => {
  const alert = (id: string, level: Level, at: number): CarAlert =>
    ({ observation: { observation_id: id } as HazardObservation, alert: { level, reason: "" }, at });
  it("announces high and critical once, and again only when more severe", () => {
    const done = new Map<string, number>();
    expect(nextAlert([alert("a", "medium", 100)], done, 100)).toBeNull();
    expect(nextAlert([alert("a", "high", 200)], done, 200)?.alert.level).toBe("high");
    expect(nextAlert([alert("a", "high", 300)], done, 300)).toBeNull();
    expect(nextAlert([alert("a", "critical", 400)], done, 400)?.alert.level).toBe("critical");
    expect(nextAlert([alert("a", "high", 500)], done, 500)).toBeNull();
  });
  it("takes the newest and never an old one", () => {
    expect(nextAlert([alert("b", "high", 9000), alert("a", "critical", 8000)], new Map(), 9000)?.observation.observation_id).toBe("b");
    expect(nextAlert([alert("a", "critical", 0)], new Map(), 60_000)).toBeNull();
  });
});

describe("time buckets", () => {
  it("puts empty hours back", () => {
    const { unit, buckets } = fillBuckets([{ hour: "2026-12-23T01:00:00Z", count: 4 }], "2026-12-22T23:30:00Z", "2026-12-23T02:10:00Z");
    expect(unit).toBe("hour");
    expect(buckets.map(b => b.count)).toEqual([0, 0, 4, 0]);
  });
  it("adds up to days, and loses nothing", () => {
    const rows = [{ hour: "2026-12-01T00:00:00Z", count: 1 }, { hour: "2026-12-10T05:00:00Z", count: 2 }, { hour: "2026-12-10T06:00:00Z", count: 3 }];
    const { unit, buckets } = fillBuckets(rows, "2026-12-01T00:30:00Z", "2026-12-20T00:00:00Z");
    expect(unit).toBe("day");
    expect(buckets.reduce((sum, b) => sum + b.count, 0)).toBe(6);
  });
  it("makes whole, round steps", () => {
    expect(axisTicks(0)).toEqual([0, 1]);
    expect(axisTicks(3)).toEqual([0, 1, 2, 3]);
    expect(axisTicks(37)).toEqual([0, 10, 20, 30, 40]);
    expect(axisTicks(1234).at(-1)).toBeGreaterThanOrEqual(1234);
  });
});

describe("addresses of screens", () => {
  it("reads what it writes", () => {
    expect(readRoute(href("map", "a/b"))).toEqual({ screen: "map", id: "a/b" });
    expect(readRoute(href("reports", "7"))).toEqual({ screen: "reports", id: "7" });
    expect(readRoute("/dashboard")).toEqual({ screen: "dashboard", id: null });
    expect(readRoute("/reports/%zz")).toEqual({ screen: "reports", id: null });
    expect(readRoute("/anything")).toEqual({ screen: "map", id: null });
  });
});
