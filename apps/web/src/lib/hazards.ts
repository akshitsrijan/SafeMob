import type { HazardFeature, Level, Source, Status } from "../contract";

export const LEVELS: readonly Level[] = ["critical", "high", "medium", "low"];
export const STATUSES: readonly Status[] = ["confirmed", "unconfirmed", "resolved"];

/** Rank is the place among all stored hazards, so a filter never renumbers them. */
export interface RankedHazard { rank: number; feature: HazardFeature }

export interface Filters {
  severity: Level | "";
  status: Status | "open" | "";
  type: string;
  /** Last seen within this many hours. 0 means any time. */
  hours: number;
  search: string;
}
export const NO_FILTERS: Filters = { severity: "", status: "open", type: "", hours: 0, search: "" };

/** "animal_dog" becomes "Dog animal", "speed_breaker" becomes "Speed breaker". */
export function label(name: string): string {
  return name.replace(/^animal_(.+)$/, "$1 animal").replaceAll("_", " ").replace(/^./, c => c.toUpperCase());
}

function place(list: readonly string[], value: string): number {
  const i = list.indexOf(value);
  return i < 0 ? 999 : i;
}

function rankKey({ properties: p }: HazardFeature, order: readonly string[]): number[] {
  return [p.status === "resolved" ? 1 : 0, place(LEVELS, p.severity.level), place(order, p.hazard_class),
    place(STATUSES, p.status), -(p.confidence.fused ?? 0)];
}

/** Most severe first: open before resolved, then level, type, status and confidence. */
export function rankHazards(features: readonly HazardFeature[], order: readonly string[]): RankedHazard[] {
  return features.map(feature => ({ feature, key: rankKey(feature, order) }))
    .sort((a, b) => {
      for (let i = 0; i < a.key.length; i++) {
        const difference = (a.key[i] ?? 0) - (b.key[i] ?? 0);
        if (difference) return difference;
      }
      return a.feature.id < b.feature.id ? -1 : 1;
    })
    .map(({ feature }, i) => ({ feature, rank: i + 1 }));
}

export function filterHazards(hazards: readonly RankedHazard[], f: Filters, now: number): RankedHazard[] {
  const words = f.search.toLowerCase().split(/\s+/).filter(Boolean);
  return hazards.filter(({ feature }) => {
    const p = feature.properties;
    if (f.severity && p.severity.level !== f.severity) return false;
    if (f.type && p.hazard_class !== f.type) return false;
    if (f.status === "open" ? p.status === "resolved" : f.status && p.status !== f.status) return false;
    if (f.hours && !(Date.parse(p.last_seen_at) >= now - f.hours * 3_600_000)) return false;
    if (!words.length) return true;
    const text = [label(p.hazard_class), p.hazard_class, p.place_name, p.severity.level, p.severity.reason, p.status, feature.id]
      .join(" ").toLowerCase();
    return words.every(word => text.includes(word));
  });
}

/** How data that did not come from a calibrated car on a road is labelled. Empty for real data. */
export function origin(sources: readonly Source[]): "" | "simulated" | "test data" {
  return sources.includes("mock") ? "simulated" : sources.includes("replay") ? "test data" : "";
}
