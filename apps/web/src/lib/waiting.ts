import type { HazardFeature } from "../contract";
import type { LiveHazard } from "../live/carLink";
import { storedMatch } from "../map/geo";

export const WAIT_MS = 60_000;
const SAME_SIGHTING_MS = 15_000;      // the car stores its best sighting, which can be a little older than the live one

/**
 * True while the car reported a hazard that the server does not have yet. The car uploads it only after it has passed
 * it, so the stored hazards are asked for more often during this time. Moving hazards are never stored.
 */
export function waitingForStorage(live: readonly LiveHazard[], stored: HazardFeature[], now: number): boolean {
  return live.some(({ observation: o, at }) => {
    if (o.kind === "dynamic" || !o.location || now - at > WAIT_MS) return false;
    const match = storedMatch(o, stored);
    return !match || Date.parse(match.properties.last_seen_at) < Date.parse(o.detected_at) - SAME_SIGHTING_MS;
  });
}
