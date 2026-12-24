import type { Stats } from "../contract";
import { Empty, Loading, Tile } from "../components/bits";
import { BarTable, TimeChart } from "../components/charts";
import { fillBuckets } from "../lib/buckets";
import { count, dateTime } from "../lib/format";
import { label, LEVELS, STATUSES } from "../lib/hazards";
import { usePolled } from "../lib/usePolled";
import { PeriodBar, periodPath, TestDataNote, type Period } from "./window";

export function Dashboard({ token, period, setPeriod }: { token: string; period: Period; setPeriod(p: Period): void }) {
  const polled = usePolled<Stats>(`/v1/stats#${period.hours}/${period.includeTest}`, token, 30_000, () => periodPath("/v1/stats", period));
  const s = polled.data;
  return (
    <section className="page" aria-labelledby="dashboard-title">
      <h1 id="dashboard-title">Dashboard</h1>
      <PeriodBar period={period} setPeriod={setPeriod} />
      <Loading of={polled} what="Statistics" />
      {s && <div className={polled.changing ? "changing" : undefined}>
        <TestDataNote included={s.include_test} onInclude={() => setPeriod({ ...period, includeTest: true })} />
        <div className="tiles">
          <Tile name="Hazards seen" value={count(s.hazards.total)} note="in this period" />
          <Tile name="Confirmed" value={count(s.hazards.by_status.confirmed)} note={`of ${count(s.hazards.total)}`} />
          <Tile name="Observations" value={count(s.observations_total)} note="single detections" />
          <Tile name="Cars" value={count(s.devices_total)} note="that have ever uploaded a hazard" />
        </div>
        {s.hazards.total + s.observations_total === 0 ? <Empty title="Nothing in this period">Choose a longer period, or drive with the car connected.</Empty> : <Charts s={s} />}
        <p className="muted">From {dateTime(s.window.since)} to {dateTime(s.window.until)}. Confirmed means that the bump sensor confirmed the hazard or that two or more cars saw it.</p>
      </div>}
    </section>
  );
}

function Charts({ s }: { s: Stats }) {
  const { unit, buckets } = fillBuckets(s.observations_by_hour, s.window.since, s.window.until);
  const classes = [...s.hazards.by_class].sort((a, b) => b.count - a.count);
  return (
    <div className="cards">
      <div className="card full"><TimeChart title={`Observations per ${unit}`} unit={unit} buckets={buckets} thing="observation" /></div>
      <div className="card"><BarTable caption="Hazards by severity" nameHeader="Severity" valueHeader="Hazards" total={s.hazards.total}
        rows={LEVELS.map(l => ({ key: l, name: label(l), value: s.hazards.by_severity[l] ?? 0, tone: l }))} /></div>
      <div className="card"><BarTable caption="Confirmed or not" nameHeader="Status" valueHeader="Hazards" total={s.hazards.total}
        rows={STATUSES.map(v => ({ key: v, name: label(v), value: s.hazards.by_status[v] ?? 0 }))} /></div>
      <div className="card"><BarTable caption="Hazards by type" nameHeader="Type" valueHeader="Hazards" total={s.hazards.total}
        rows={classes.map(c => ({ key: c.hazard_class, name: label(c.hazard_class), value: c.count }))} /></div>
    </div>
  );
}
