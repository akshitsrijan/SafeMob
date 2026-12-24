import { useEffect, useState } from "react";
import { api } from "../api";
import type { HazardDetail, HazardFeature, HazardObservation, Source } from "../contract";
import { bump, className, gForce, metres, percent, time } from "./text";

const origin = (sources: Source[]) => sources.includes("mock") ? "Simulated, not a real hazard"
  : sources.includes("replay") ? "Test data, not a live drive" : null;

function Rows({ rows }: { rows: [string, string | null][] }) {
  return <dl>{rows.map(([name, value]) => value !== null && <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}</dl>;
}

const readings = (o: HazardObservation): [string, string | null][] => [
  ["LiDAR far", metres(o.evidence.lidar_far_m)],
  ["LiDAR near", metres(o.evidence.lidar_near_m)],
  ["Bump sensor (IMU)", `${gForce(o.evidence.imu_z_peak_g)}, ${bump(o.evidence.imu_confirmed)}`],
  ["From the car", o.position_vehicle_m ? `${o.position_vehicle_m.x.toFixed(1)} m ahead, ${Math.abs(o.position_vehicle_m.y).toFixed(1)} m ${o.position_vehicle_m.y >= 0 ? "left" : "right"}` : "not measured"],
  ["Model", o.model_version],
];

export function LivePopup({ observation: o }: { observation: HazardObservation }) {
  return <section className="sm-popup" aria-label="Hazard details">
    <h3>{className(o.hazard_class)}</h3>
    <p className={`sm-level ${o.severity.level}`}>{o.severity.level}</p>
    <p>{o.severity.reason}</p>
    <Rows rows={[
      ["State", o.kind === "dynamic" ? "Live from the car, not stored" : "Live from the car, not on the server yet"],
      ["Data", origin([o.source])],
      ["Vision confidence", percent(o.confidence.vision)],
      ["Fused confidence", percent(o.confidence.fused)],
      ["Coordinates", o.location && `${o.location.lat.toFixed(6)}, ${o.location.lon.toFixed(6)}`],
      ["Accuracy", o.location && `about ${o.location.accuracy_m.toFixed(1)} m, ${o.location.method === "gps" ? "GPS" : "dead reckoning"}`],
      ...readings(o),
      ["Detected", time(o.detected_at)],
    ]} />
  </section>;
}

export function StoredPopup({ hazard, token }: { hazard: HazardFeature; token: string }) {
  const [detail, setDetail] = useState<HazardDetail | "loading" | "failed">("loading");
  const { id, properties: p, geometry: { coordinates: [lon, lat] } } = hazard;
  useEffect(() => {
    const stop = new AbortController();
    api<HazardDetail>(`/v1/hazards/${encodeURIComponent(id)}`, token, stop.signal)
      .then(setDetail, () => { if (!stop.signal.aborted) setDetail("failed"); });
    return () => stop.abort();
  }, [id, token, p.updated_at]);
  const newest = typeof detail === "object"
    ? detail.observations.reduce<HazardObservation | null>((a, o) => (!a || Date.parse(o.detected_at) > Date.parse(a.detected_at) ? o : a), null) : null;
  return <section className="sm-popup" aria-label="Hazard details">
    <h3>{className(p.hazard_class)}</h3>
    <p className={`sm-level ${p.severity.level}`}>{p.severity.level}</p>
    <p>{p.severity.reason}</p>
    <Rows rows={[
      ["Status", p.status],
      ["Data", origin(p.sources)],
      ["Vision confidence", percent(p.confidence.vision)],
      ["Fused confidence", percent(p.confidence.fused)],
      ["Place", p.place_name],
      ["Coordinates", `${lat.toFixed(6)}, ${lon.toFixed(6)}`],
      ["Accuracy", `about ${p.accuracy_m.toFixed(1)} m`],
      ["Seen", `${p.observation_count} ${p.observation_count === 1 ? "time" : "times"} by ${p.device_count} ${p.device_count === 1 ? "car" : "cars"}`],
      ["Last seen", time(p.last_seen_at)],
    ]} />
    {newest && <><h4>Newest sighting, {time(newest.detected_at)}</h4><Rows rows={readings(newest)} /></>}
    {!newest && <p role="status">{detail === "loading" ? "Loading sensor readings" : "The sensor readings could not be loaded."}</p>}
  </section>;
}
