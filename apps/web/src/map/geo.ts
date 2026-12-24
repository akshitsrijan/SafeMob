// Calculations for the map, without a map.
import type { DeviceSummary, HazardFeature, HazardObservation, Level, Telemetry, TrackPoint } from "../contract";
import { validLocation, type Connection, type LiveHazard } from "../live/carLink";

export type LonLat = [number, number];

const EARTH_M = 6371008.8;
const rad = (degrees: number) => degrees * Math.PI / 180;

export const LEVELS: readonly Level[] = ["low", "medium", "high", "critical"];
export const JUMP_M = 60;               // about 5 messages a second: no road vehicle moves this far between two
const TRAIL_STEP_M = 2;
const MAX_TRAIL = 1500;
const DYNAMIC_MS = 6000;
const MATCH_MIN_M = 10, MATCH_MAX_M = 30;       // the backend merges within 10 m, and wider when positions are poor

export function distanceM(a: LonLat, b: LonLat): number {
  const s = Math.sin(rad(b[1] - a[1]) / 2) ** 2 + Math.cos(rad(a[1])) * Math.cos(rad(b[1])) * Math.sin(rad(b[0] - a[0]) / 2) ** 2;
  return 2 * EARTH_M * Math.asin(Math.min(1, Math.sqrt(s)));
}

/** From one heading to another the short way: 350 to 10 passes 0, not 180. */
export function turn(from: number, to: number, k: number): number {
  const difference = ((to - from) % 360 + 540) % 360 - 180;
  return ((from + difference * k) % 360 + 360) % 360;
}

export function between(from: LonLat, to: LonLat, k: number): LonLat {
  const lon = turn(from[0] + 180, to[0] + 180, k) - 180;        // also the short way across the date line
  return [k >= 1 ? to[0] : lon, from[1] + (to[1] - from[1]) * k];
}

/** Metres on the ground as pixels on a map with 512-pixel tiles. */
export function metresToPixels(metres: number, lat: number, zoom: number): number {
  return metres * 512 * 2 ** zoom / (2 * Math.PI * EARTH_M * Math.cos(rad(lat)));
}

export interface Pose { at: LonLat; heading: number | null }

/** Moves smoothly from message to message. Asks for the pose at any time, so it needs no timer of its own. */
export class Glide {
  private from: Pose | null = null;
  private to: Pose | null = null;
  private start = 0;
  private duration = 0;

  /** Returns true when the car jumped, or was first seen, instead of moving there. */
  moveTo(target: Pose, now: number, still = false): boolean {
    const shown = this.at(now), interval = now - this.start;
    const jumped = !shown || distanceM(shown.at, target.at) > JUMP_M;
    // After a pause in the messages the position is new, but the way there is unknown, so it is not animated for long.
    this.duration = jumped || still ? 0 : Math.min(Math.max(interval, 100), 400);
    this.from = jumped || !shown ? target : shown;
    this.to = target;
    this.start = now;
    return jumped;
  }

  at(now: number): Pose | null {
    if (!this.from || !this.to) return null;
    const k = this.duration ? Math.min(Math.max((now - this.start) / this.duration, 0), 1) : 1;
    const heading = this.to.heading === null || this.from.heading === null ? this.to.heading : turn(this.from.heading, this.to.heading, k);
    return { at: between(this.from.at, this.to.at, k), heading };
  }

  done(now: number): boolean { return now - this.start >= this.duration; }
  clear(): void { this.from = this.to = null; }
}

/** Lines of the way so far. A jump starts a new line, because nobody knows what was in between. */
export function extendTrail(trail: LonLat[][], at: LonLat, jumped: boolean): LonLat[][] {
  const line = trail.at(-1), last = line?.at(-1);
  if (!line || !last || jumped || distanceM(last, at) > JUMP_M) return cut([...trail, [at]]);
  if (distanceM(last, at) < TRAIL_STEP_M) return trail;
  return cut([...trail.slice(0, -1), [...line, at]]);
}

function cut(trail: LonLat[][]): LonLat[][] {
  let extra = trail.reduce((n, line) => n + line.length, 0) - MAX_TRAIL;
  if (extra <= 0) return trail;
  const out: LonLat[][] = [];
  for (const line of trail) {
    if (extra < line.length) out.push(extra > 0 ? line.slice(extra) : line);
    extra -= line.length;
  }
  return out;
}

/** Stored points are 5 m or 30 s apart, so a larger gap means that points are missing. */
export function storedTrail(points: TrackPoint[]): LonLat[][] {
  const lines: LonLat[][] = [];
  let last: TrackPoint | null = null;
  for (const p of points) {
    if (!validLocation(p)) continue;
    const at: LonLat = [p.lon, p.lat];
    const gap = !last || distanceM([last.lon, last.lat], at) > 150 || Date.parse(p.recorded_at) - Date.parse(last.recorded_at) > 120_000;
    if (gap) lines.push([at]); else lines.at(-1)!.push(at);
    last = p;
  }
  return lines;
}

export interface LastKnown { device_id: string; at: LonLat; time: string; test: boolean }

/** Cars that are not live now. Never shown as live. */
export function lastKnown(devices: DeviceSummary[], telemetry: Telemetry | null, connection: Connection): LastKnown[] {
  const found = new Map<string, LastKnown>();
  for (const { device_id, last_position: p } of devices) {
    if (validLocation(p)) found.set(device_id, { device_id, at: [p.lon, p.lat], time: p.recorded_at, test: p.source !== "live" });
  }
  if (telemetry) {
    const { device_id, location, measured_at } = telemetry, stored = found.get(device_id);
    if (connection === "live" && location) found.delete(device_id);
    else if (location && !(stored && Date.parse(stored.time) >= Date.parse(measured_at))) {
      found.set(device_id, { device_id, at: [location.lon, location.lat], time: measured_at, test: telemetry.source !== "live" });
    }
  }
  return [...found.values()];
}

/** The stored hazard that this observation became part of. The ids differ, so class and place decide. */
export function storedMatch(o: HazardObservation, hazards: HazardFeature[]): HazardFeature | null {
  if (!validLocation(o.location)) return null;
  const at: LonLat = [o.location.lon, o.location.lat];
  let best: HazardFeature | null = null, bestM = Infinity;
  for (const f of hazards) {
    const p = f.properties;
    if (p.hazard_class !== o.hazard_class) continue;
    // A hazard that was resolved earlier does not explain a new sighting.
    if (p.status === "resolved" && Date.parse(p.last_seen_at) < Date.parse(o.detected_at)) continue;
    const m = distanceM(at, f.geometry.coordinates);
    const limit = Math.min(Math.max(MATCH_MIN_M, o.location.accuracy_m + p.accuracy_m), MATCH_MAX_M);
    if (m <= limit && m < bestM) { best = f; bestM = m; }
  }
  return best;
}

/** Live hazards that still need their own pin: they have a place, are not stored yet and have not expired. */
export function livePins(live: LiveHazard[], hazards: HazardFeature[], now: number): LiveHazard[] {
  return live.filter(({ observation: o, at }) =>
    validLocation(o.location) && (o.kind === "dynamic" ? now - at < DYNAMIC_MS : !storedMatch(o, hazards)));
}
