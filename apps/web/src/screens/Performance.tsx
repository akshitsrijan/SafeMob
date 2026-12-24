import { useState } from "react";
import type { DeviceSummary, ModelPerformance } from "../contract";
import { Loading, Tile } from "../components/bits";
import { count, dateTime, decimal, milliseconds, percent } from "../lib/format";
import { label } from "../lib/hazards";
import { usePolled } from "../lib/usePolled";
import { PeriodBar, periodPath, TestDataNote, type Period } from "./window";

export function Performance({ token, period, setPeriod, devices }: { token: string; period: Period; setPeriod(p: Period): void; devices: DeviceSummary[] }) {
  const [device, setDevice] = useState("");
  const polled = usePolled<ModelPerformance>(`/v1/model/performance#${period.hours}/${period.includeTest}/${device}`, token, 30_000,
    () => periodPath("/v1/model/performance", period, device ? { device_id: device } : {}));
  return (
    <section className="page" aria-labelledby="performance-title">
      <h1 id="performance-title">Model performance</h1>
      <PeriodBar period={period} setPeriod={setPeriod}>
        {devices.length > 0 && <label>Car <select value={device} onChange={e => setDevice(e.target.value)}>
          <option value="">All cars</option>{devices.map(d => <option key={d.device_id} value={d.device_id}>{d.device_id}</option>)}</select></label>}
      </PeriodBar>
      <Loading of={polled} what="Model performance" />
      {polled.data && <div className={polled.changing ? "changing" : undefined}>
        <TestDataNote included={polled.data.include_test} onInclude={() => setPeriod({ ...period, includeTest: true })} />
        <PerformanceFigures p={polled.data} />
      </div>}
    </section>
  );
}

/** Also used inside the summary reports, which carry the figures of their own time. */
export function PerformanceFigures({ p }: { p: ModelPerformance }) {
  const of = (part: number, whole: number, words: string) => whole ? `${count(part)} of ${count(whole)} ${words}` : `no ${words}`;
  return (
    <>
      <p>Measured <strong>{dateTime(p.generated_at)}</strong> over {dateTime(p.window.since)} to {dateTime(p.window.until)}
        {p.device_id && `, car ${p.device_id}`}. Model: {p.model_versions.join(", ") || "none seen"}.</p>
      <h2>On the road</h2>
      <div className="tiles">
        <Tile name="Camera confidence, average" value={percent(p.vision_confidence_avg)} note={`${count(p.observations)} observations`} />
        <Tile name="Confidence of all sensors, average" value={percent(p.fused_confidence_avg)} note={`${count(p.observations)} observations`} />
        <Tile name="Bump sensor confirmation rate" value={percent(p.imu_confirmation_rate)} note={of(p.imu_confirmed, p.imu_checked, "checked observations")} />
        <Tile name="Hazards confirmed" value={percent(p.hazard_confirmation_rate)} note={of(p.hazards_confirmed, p.hazards, "hazards")} />
      </div>
      <p className="muted">Confirmed means that the bump sensor confirmed it or that two or more cars saw it. Nobody checked the road by hand, so these rates do not say how often the model is right. A hazard the car did not drive over stays unconfirmed. Resolved hazards count in the total, but not as confirmed.</p>
      <h2>Speed on the car</h2>
      <div className="tiles">
        <Tile name="Pictures per second" value={decimal(p.runtime.fps_avg)} note="average" />
        <Tile name="Time per picture" value={milliseconds(p.runtime.inference_ms_avg)} note="average" />
        <Tile name="Slow pictures (95th percentile)" value={milliseconds(p.runtime.inference_ms_p95_max)} note="highest reported" />
      </div>
      <p className="muted">{p.runtime.samples ? `${count(p.runtime.samples)} measurements, sent along with hazards. The newest is from ${dateTime(p.runtime.latest_at)}.` : "No speed measurements in this period."}</p>
      <h2>By type</h2>
      {p.by_class.length ? <div className="scroll"><table className="data">
        <thead><tr><th scope="col">Type</th><th scope="col">Observations</th><th scope="col">Camera confidence, average</th><th scope="col">Bump sensor confirmed</th></tr></thead>
        <tbody>{[...p.by_class].sort((a, b) => b.observations - a.observations).map(c => (
          <tr key={c.hazard_class}>
            <th scope="row">{label(c.hazard_class)}</th><td className="num">{count(c.observations)}</td>
            <td className="num">{c.vision_confidence_avg !== null && <span className="meter" aria-hidden="true"><i style={{ width: `${Math.min(100, Math.max(0, c.vision_confidence_avg * 100))}%` }} /></span>}{percent(c.vision_confidence_avg)}</td>
            <td className="num">{c.imu_checked ? `${count(c.imu_confirmed)} of ${count(c.imu_checked)}` : "not checked"}</td>
          </tr>))}</tbody>
      </table></div> : <p className="muted">No observations in this period.</p>}
      <h2>Validation, before the road</h2>
      {p.validation ? <div className="validation">
        <p>Measured on labelled validation pictures, not on this road or in this period.</p>
        <div className="tiles">
          <Tile name="Validation precision" value={percent(p.validation.precision)} />
          <Tile name="Validation recall" value={percent(p.validation.recall)} />
          <Tile name="Validation mAP50" value={percent(p.validation.map50)} />
          <Tile name="Validation mAP50-95" value={percent(p.validation.map50_95)} />
        </div>
        <p className="muted">{p.validation.note}</p>
      </div> : <p className="muted">No validation figures are stored.</p>}
    </>
  );
}
