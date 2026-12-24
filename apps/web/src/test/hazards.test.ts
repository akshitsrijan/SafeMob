import { describe, expect, it } from "vitest";
import type { HazardFeature, HazardProperties, Level, Status } from "../contract";
import { csvCell, hazardsCsv } from "../lib/csv";
import { filterHazards, label, NO_FILTERS, origin, rankHazards } from "../lib/hazards";

const NOW = Date.parse("2026-12-23T12:00:00Z");
function hazard(id: string, level: Level, status: Status = "confirmed", more: Partial<HazardProperties> = {}): HazardFeature {
  return {
    type: "Feature", id, geometry: { type: "Point", coordinates: [77.2, 28.6] },
    properties: {
      hazard_class: "pothole", status, severity: { level, reason: "depth 55 mm" }, confidence: { vision: 0.8, fused: 0.9 }, accuracy_m: 4,
      heading_deg: null, imu_confirmed: true, observation_count: 1, device_count: 1, sources: ["mock"],
      first_seen_at: "2026-12-23T08:00:00Z", last_seen_at: "2026-12-23T11:30:00Z", updated_at: "2026-12-23T11:30:00Z", place_name: null, ...more,
    },
  };
}
const ids = (list: { feature: HazardFeature }[]) => list.map(h => h.feature.id);

describe("ranking", () => {
  it("puts severe first and resolved last", () => {
    const ranked = rankHazards([hazard("a", "low"), hazard("b", "critical", "resolved"), hazard("c", "high"), hazard("d", "critical")], []);
    expect(ids(ranked)).toEqual(["d", "c", "a", "b"]);
    expect(ranked.map(h => h.rank)).toEqual([1, 2, 3, 4]);
  });
  it("then uses the server's type order, status, confidence and id", () => {
    const list = [
      hazard("z", "high"), hazard("unknown-type", "high", "confirmed", { hazard_class: "new_thing" }),
      hazard("unsure", "high", "unconfirmed"), hazard("weak", "high", "confirmed", { confidence: { vision: null, fused: 0.4 } }),
      hazard("not-measured", "high", "confirmed", { confidence: { vision: null, fused: null } }),
      hazard("cow", "high", "unconfirmed", { hazard_class: "animal_cow" }), hazard("y", "high"),
    ];
    expect(ids(rankHazards(list, ["animal_cow", "pothole"]))).toEqual(["cow", "y", "z", "weak", "not-measured", "unsure", "unknown-type"]);
  });
  it("does not change its input", () => {
    const list = [hazard("a", "low"), hazard("b", "high")];
    rankHazards(list, []);
    expect(list.map(h => h.id)).toEqual(["a", "b"]);
  });
});

describe("filtering", () => {
  const ranked = rankHazards([
    hazard("a", "critical", "resolved"), hazard("b", "high", "unconfirmed", { place_name: "Ring Road" }),
    hazard("c", "low", "confirmed", { hazard_class: "speed_breaker", last_seen_at: "2026-12-20T12:00:00Z" }),
  ], []);
  const ask = (change: Partial<typeof NO_FILTERS>) => ids(filterHazards(ranked, { ...NO_FILTERS, ...change }, NOW));
  it("shows open hazards by default and keeps their rank", () => {
    const shown = filterHazards(ranked, { ...NO_FILTERS, severity: "low" }, NOW);
    expect(shown.map(h => h.rank)).toEqual([2]);
    expect(ask({})).toEqual(["b", "c"]);
  });
  it("filters by status, severity, type and time", () => {
    expect(ask({ status: "" })).toEqual(["b", "c", "a"]);
    expect(ask({ status: "resolved" })).toEqual(["a"]);
    expect(ask({ severity: "high" })).toEqual(["b"]);
    expect(ask({ type: "speed_breaker" })).toEqual(["c"]);
    expect(ask({ hours: 1 })).toEqual(["b"]);
    expect(ask({ hours: 168 })).toEqual(["b", "c"]);
  });
  it("searches road, type and reason, with all words", () => {
    expect(ask({ search: " ring  POTHOLE " })).toEqual(["b"]);
    expect(ask({ search: "speed breaker" })).toEqual(["c"]);
    expect(ask({ search: "55 mm" })).toEqual(["b", "c"]);
    expect(ask({ search: "ring breaker" })).toEqual([]);
  });
});

describe("words", () => {
  it("labels types and test data", () => {
    expect(label("animal_dog")).toBe("Dog animal");
    expect(label("speed_breaker")).toBe("Speed breaker");
    expect(origin(["live", "mock"])).toBe("simulated");
    expect(origin(["replay"])).toBe("test data");
    expect(origin(["live"])).toBe("");
  });
});

describe("CSV", () => {
  it("defuses spreadsheet formulas in text, but not numbers", () => {
    for (const bad of ["=1+1", "+1", "-1", "@SUM(A1)", " =1", "\u00a0=1", "\uff1d1"]) expect(csvCell(bad).replace(/^"/, "")).toMatch(/^'/);
    expect(csvCell("\t=1")).toBe("\"'\t=1\"");
    expect(csvCell("\nabc")).toBe("\"'\nabc\"");
    expect(csvCell('=HYPERLINK("http://x","y")')).toBe('"\'=HYPERLINK(""http://x"",""y"")"');
    expect(csvCell(-77.2)).toBe("-77.2");
  });
  it("quotes separators and leaves missing readings empty", () => {
    expect(csvCell('a "b", c')).toBe('"a ""b"", c"');
    expect(csvCell("a;b")).toBe('"a;b"');
    expect(csvCell(null)).toBe("");
    expect(csvCell("depth 55 mm")).toBe("depth 55 mm");
  });
  it("writes one row per hazard with latitude before longitude", () => {
    const text = hazardsCsv(rankHazards([hazard("a", "high", "confirmed", { place_name: "=cmd|x", confidence: { vision: null, fused: 0.9 } })], []));
    const [head, row, end] = text.split("\r\n");
    expect(head).toMatch(/^rank,hazard_id,type,severity,/);
    expect(row).toBe("1,a,pothole,high,depth 55 mm,confirmed,28.6,77.2,4,,0.9,true,1,1,'=cmd|x,2026-12-23T08:00:00Z,2026-12-23T11:30:00Z,simulated");
    expect(end).toBe("");
  });
});
