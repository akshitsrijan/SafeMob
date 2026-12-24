import type { HazardObservation, Severity } from "../contract";

export interface CarAlert { observation: HazardObservation; alert: Severity; at: number }

const URGENT: Record<string, number> = { high: 1, critical: 2 };
export const FRESH_MS = 5000;

/**
 * The newest high or critical alert that was not announced yet. An alert is repeated only when it becomes more
 * severe. `announced` is updated. Old alerts are marked as announced without returning them.
 */
export function nextAlert(alerts: readonly CarAlert[], announced: Map<string, number>, now: number): CarAlert | null {
  let newest: CarAlert | null = null;
  for (const a of alerts) {
    const id = a.observation.observation_id, level = URGENT[a.alert.level] ?? 0;
    if (level <= (announced.get(id) ?? 0)) continue;
    announced.set(id, level);
    if (now - a.at > FRESH_MS) continue;
    if (!newest || a.at > newest.at || (a.at === newest.at && level > (URGENT[newest.alert.level] ?? 0))) newest = a;
  }
  for (const id of announced.keys()) {        // keep the memory small on long drives
    if (announced.size <= 500) break;
    announced.delete(id);
  }
  return newest;
}
