export interface Bucket { start: number; count: number }
const HOUR = 3_600_000;

/** The backend leaves empty hours out. This puts them back, and adds hours up to local days for long windows. */
export function fillBuckets(rows: readonly { hour: string; count: number }[], since: string, until: string): { unit: "hour" | "day"; buckets: Bucket[] } {
  const from = Date.parse(since), to = Date.parse(until);
  if (!(from <= to)) return { unit: "hour", buckets: [] };
  const unit = to - from > 49 * HOUR ? "day" : "hour";
  const startOf = (t: number) => {
    if (unit === "hour") return Math.floor(t / HOUR) * HOUR;      // UTC hours, as the backend counts them
    const d = new Date(t);
    return new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  };
  const next = (t: number) => {
    if (unit === "hour") return t + HOUR;
    const d = new Date(t);
    return new Date(d.getFullYear(), d.getMonth(), d.getDate() + 1).getTime();
  };
  const counts = new Map<number, number>();
  for (let t = startOf(from); t <= to && counts.size < 800; t = next(t)) counts.set(t, 0);
  for (const row of rows) {
    const t = Date.parse(row.hour);
    if (Number.isNaN(t)) continue;
    // An hour that began before the window still belongs to its first bucket.
    const start = startOf(Math.max(t, from));
    if (counts.has(start)) counts.set(start, (counts.get(start) ?? 0) + row.count);
  }
  return { unit, buckets: [...counts].map(([start, count]) => ({ start, count })) };
}

/** Round axis steps: 1, 2, 5, 10, 20, 50 ... Counts are whole, so never less than 1. */
export function axisTicks(max: number): number[] {
  const rough = Math.max(max, 1) / 4, power = 10 ** Math.floor(Math.log10(rough));
  const step = Math.max(1, ([1, 2, 5, 10].find(m => m * power >= rough) ?? 10) * power);
  const ticks = [0];
  while (ticks[ticks.length - 1]! < max || ticks.length < 2) ticks.push(ticks.length * step);
  return ticks;
}
