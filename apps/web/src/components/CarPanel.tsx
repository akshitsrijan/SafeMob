import type { ReactNode } from "react";
import { useCar } from "../live/useCar";
import { coordinates, gForce, heading, metres, plural } from "../lib/format";
import { label } from "../lib/hazards";
import { Facts, SensorList, SeverityTag } from "./bits";

export function carMark(source: string | undefined): string {
  return source === "mock" ? "Simulated car" : source === "replay" ? "Test data: calibration not measured" : "";
}

export function CarPanel({ hasAddress, openSettings }: { hasAddress: boolean; openSettings(): void }) {
  const { connection, telemetry, health, alerts, previewUrl } = useCar();
  const live = connection === "live", t = live ? telemetry : null;      // old readings are never shown as live
  const rows: [string, ReactNode][] = t ? [
    ["Position", t.location ? coordinates(t.location.lat, t.location.lon, 5) : "no GPS position"],
    ["Position from", t.location ? `${t.location.method === "gps" ? "GPS" : "dead reckoning"}, about ${t.location.accuracy_m.toFixed(1)} m` : "nothing"],
    ["Heading", heading(t.heading_deg)],
    ["LiDAR far", metres(t.lidar_far_m, "no reading")],
    ["LiDAR near", metres(t.lidar_near_m, "no reading")],
    ["Bump sensor (IMU)", gForce(t.imu_z_g, "no reading")],
  ] : [];
  const recent = [...alerts].sort((a, b) => b.at - a.at).slice(0, 8);
  const state = live ? "Straight from the car, without the internet."
    : !hasAddress ? "The car's address is not set."
    : connection === "connecting" ? "Connecting to the car. The map shows stored hazards."
    : "Live disconnected. Trying again. The map shows stored hazards.";
  return (
    <div className="car-panel">
      <h2>Live from the car</h2>
      <p className="muted" role="status">{state} {!hasAddress && <button type="button" className="small" onClick={openSettings}>Add address</button>}</p>
      {live && previewUrl && <img className="camera" src={previewUrl} alt="Camera picture with detected hazards" />}
      <p className="speed"><strong>{t?.speed_mps == null ? "--" : Math.round(t.speed_mps * 3.6)}</strong> km/h</p>
      {t && <Facts rows={rows} />}
      <h2>Sensors</h2>
      {live ? <SensorList sensors={health?.sensors} /> : <p className="muted">Not connected</p>}
      {live && Boolean(health?.cache_backlog) && <p>{plural(health?.cache_backlog ?? 0, "hazard")} waiting to upload</p>}
      <h2>Recent alerts</h2>
      {recent.length ? <ol className="recent">{recent.map(({ observation: o, alert, at }) => (
        <li key={`${o.observation_id}-${at}`}><time>{new Date(at).toLocaleTimeString()}</time> <span>{label(o.hazard_class)}</span> <SeverityTag level={alert.level} /></li>))}</ol>
        : <p className="muted">None yet</p>}
    </div>
  );
}
