import type { ReactNode } from "react";

export interface Period { hours: number; includeTest: boolean }
const RANGES: [number, string][] = [[24, "Last 24 hours"], [168, "Last 7 days"], [720, "Last 30 days"], [2160, "Last 90 days"]];

export function PeriodBar({ period, setPeriod, children }: { period: Period; setPeriod(p: Period): void; children?: ReactNode }) {
  return (
    <div className="period">
      <label>Period <select value={period.hours} onChange={e => setPeriod({ ...period, hours: Number(e.target.value) })}>
        {RANGES.map(([hours, text]) => <option key={hours} value={hours}>{text}</option>)}</select></label>
      {children}
      <label className="check"><input type="checkbox" checked={period.includeTest} onChange={e => setPeriod({ ...period, includeTest: e.target.checked })} /> Include simulated and test data</label>
    </div>
  );
}

/** `since` is worked out at each request, so the period moves along with the clock. */
export function periodPath(path: string, period: Period, extra: Record<string, string> = {}): string {
  const query = new URLSearchParams({ since: new Date(Date.now() - period.hours * 3_600_000).toISOString(), ...extra });
  if (period.includeTest) query.set("include_test", "true");
  return `${path}?${query}`;
}

export const TestDataNote = ({ included, onInclude }: { included: boolean; onInclude(): void }) => included
  ? <p className="notice">Simulated and test data is included in these figures.</p>
  : <p className="muted">Simulated and test data is left out. <button type="button" className="small" onClick={onInclude}>Include it</button></p>;
