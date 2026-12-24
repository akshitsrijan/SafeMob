import { useEffect, useRef, type ReactNode } from "react";
import type { HazardDetail as Detail, HazardFeature, HazardObservation, HazardReport } from "../contract";
import { coordinates, dateTime, decimal, gForce, heading, kmh, metres, NOT_MEASURED, percent, plural } from "../lib/format";
import { label, origin } from "../lib/hazards";
import { usePolled } from "../lib/usePolled";
import { Empty, Facts, SeverityTag } from "./bits";

const method = (m: string) => m === "dead_reckoning" ? "estimated without GPS (dead reckoning)" : m === "gps" ? "GPS" : m;
const source = (s: string) => s === "mock" ? "simulated" : s === "replay" ? "test data" : s;

export function HazardDetail({ id, listed, rank, token, onClose }: {
  id: string; listed: HazardFeature | null; rank: number | null; token: string; onClose(): void;
}) {
  const polled = usePolled<Detail>(`/v1/hazards/${encodeURIComponent(id)}`, token, 10_000, undefined, false);
  const title = useRef<HTMLHeadingElement>(null);
  useEffect(() => { title.current?.focus({ preventScroll: true }); }, [id]);
  const f = polled.data ?? listed;
  const back = <button type="button" className="back" onClick={onClose}>Back to the list</button>;
  if (!f) return (
    <article className="detail">{back}<h2 ref={title} tabIndex={-1}>Hazard</h2>
      {polled.error ? <Empty title={polled.error.status === 404 || polled.error.status === 422 ? "This hazard is not stored here" : "This hazard could not be loaded"} /> : <p className="muted">Loading</p>}
    </article>);
  const p = f.properties, [lon, lat] = f.geometry.coordinates;
  const observations = [...(polled.data?.observations ?? [])].sort((a, b) => Date.parse(b.detected_at) - Date.parse(a.detected_at));
  const rows: [string, ReactNode][] = [
    ["Severity", <>{<SeverityTag level={p.severity.level} />}{rank !== null && ` rank ${rank}`}</>],
    ["Reason", p.severity.reason],
    ["Status", p.status],
    ["Confidence, camera", percent(p.confidence.vision)],
    ["Confidence, all sensors", percent(p.confidence.fused)],
    ["Bump sensor (IMU)", p.imu_confirmed ? "confirmed it" : "has not confirmed it"],
    ["GPS position", coordinates(lat, lon)],
    ["Position accuracy", `about ${decimal(p.accuracy_m)} m`],
    ["Direction of travel", heading(p.heading_deg)],
    ["Place", p.place_name ?? "not known"],
    ["Seen", `${plural(p.observation_count, "time")} by ${plural(p.device_count, "car")}`],
    ["First seen", dateTime(p.first_seen_at)],
    ["Last seen", dateTime(p.last_seen_at)],
  ];
  const mark = origin(p.sources);
  return (
    <article className="detail">
      {back}
      <h2 ref={title} tabIndex={-1}>{label(p.hazard_class)}</h2>
      {mark && <p className="chip warn">{mark === "simulated" ? "Simulated: not a real hazard" : "Test data: calibration not measured"}</p>}
      <Facts rows={rows} />
      <h3>Hermes report</h3>
      {polled.data ? <Report report={polled.data.report} /> : <p className="muted">{polled.error ? "The report could not be loaded." : "Loading"}</p>}
      <h3>Observations{polled.data && ` (${observations.length})`}</h3>
      {polled.error && polled.data && <p className="notice">Not up to date: {polled.error.message}.</p>}
      {observations.map((o, i) => <Observation key={o.observation_id} o={o} open={i === 0} />)}
      {polled.data && !observations.length && <p className="muted">None stored</p>}
      {!polled.data && <p className="muted">{polled.error ? "The sensor data could not be loaded." : "Loading"}</p>}
    </article>
  );
}

function Report({ report }: { report: HazardReport | null }) {
  if (!report) return <p className="muted">Not written yet. It usually takes less than a minute.</p>;
  return (
    <>
      <p className="prose">{report.summary}</p>
      <p><strong>Suggested action:</strong> {report.suggested_action}</p>
      {report.flags.length > 0 && <p><strong>Notes:</strong> {report.flags.map(label).join(", ")}</p>}
      <p className="muted">Written {dateTime(report.created_at)} by {report.summary_source === "llm" ? report.llm_model ?? "a language model" : "a fixed template, without a language model"}</p>
    </>
  );
}

function Observation({ o, open }: { o: HazardObservation; open: boolean }) {
  const xyz = o.position_vehicle_m, e = o.evidence;
  const rows: [string, ReactNode][] = [
    ["Severity", `${o.severity.level}: ${o.severity.reason}`],
    ["Confidence, camera", percent(o.confidence.vision)],
    ["Confidence, all sensors", percent(o.confidence.fused)],
    ["Position", o.location ? coordinates(o.location.lat, o.location.lon) : NOT_MEASURED],
    ["Position from", o.location ? `${method(o.location.method)}, accurate to about ${decimal(o.location.accuracy_m)} m` : NOT_MEASURED],
    ["From the car", xyz ? <>X {metres(xyz.x)} ahead<br />Y {metres(xyz.y)} to the left<br />Z {metres(xyz.z)}{xyz.z !== null && " up"}</> : NOT_MEASURED],
    ["LiDAR far", metres(e.lidar_far_m)],
    ["LiDAR near", metres(e.lidar_near_m)],
    ["IMU peak, vertical", gForce(e.imu_z_peak_g)],
    ["IMU result", e.imu_confirmed === null ? "not checked" : e.imu_confirmed ? "confirmed it" : "did not confirm it"],
    ["Car speed", kmh(o.speed_mps)],
    ["Car heading", heading(o.heading_deg)],
    ["Box in the picture", o.bbox_xyxy_px ? `${o.bbox_xyxy_px.map(v => Math.round(v)).join(", ")} px (left, top, right, bottom)` : "none"],
    ["Model", o.model_version],
    ["Kind", o.kind === "static" ? "stays in place" : "moving"],
    ["Car", o.device_id],
    ["Data", source(o.source)],
  ];
  return <details open={open}><summary>{dateTime(o.detected_at)}, {o.device_id}</summary><Facts rows={rows} /></details>;
}
