import { Component, type ReactNode } from "react";
import type { Level, SensorName, Sensors } from "../contract";
import type { Polled } from "../lib/usePolled";
import { dateTime } from "../lib/format";
import { label } from "../lib/hazards";

export const SeverityTag = ({ level }: { level: Level }) => <span className={`tag ${level}`}>{level}</span>;

export function Facts({ rows }: { rows: [string, ReactNode][] }) {
  return <dl className="facts">{rows.map(([name, value]) => <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}</dl>;
}

const SENSOR_NAMES: Record<SensorName, string> = {
  camera: "Camera", lidar_far: "LiDAR far", lidar_near: "LiDAR near", imu: "Bump sensor (IMU)", gps: "GPS",
};
const SENSOR_STATES: Record<string, string> = { ok: "OK", degraded: "Weak", dead: "Not working", unknown: "Unknown" };

export function SensorList({ sensors }: { sensors: Sensors | null | undefined }) {
  const entries = Object.entries(sensors ?? {});
  if (!entries.length) return <p className="muted">No sensor report yet</p>;
  return <ul className="sensors">{entries.map(([name, s]) => (
    <li key={name}>
      <span>{SENSOR_NAMES[name as SensorName] ?? label(name)}{s.detail && <small>{s.detail}</small>}</span>
      <strong className={`state ${s.status}`}>{SENSOR_STATES[s.status] ?? s.status}</strong>
    </li>))}</ul>;
}

/** What a screen says while it has no data, and the warning when its data is old. */
export function Loading({ of, what }: { of: Polled<unknown>; what: string }) {
  if (of.error?.status === 404) return <Empty title={`${what} not available yet`}>The server does not offer this yet. It needs the 1.2 update.</Empty>;
  if (of.error?.auth) return <Empty title="Access code needed">Open Settings and type the access code.</Empty>;
  if (of.error && of.data === null) return (
    <Empty title={`${what} could not be loaded`}>{of.error.message}. Trying again by itself. <button type="button" onClick={of.reload}>Try now</button></Empty>);
  if (of.error) return <p className="notice" role="status">Not up to date: {of.error.message}. This is from {dateTime(new Date(of.updatedAt ?? 0).toISOString())}.</p>;
  if (of.data === null) return <p className="muted pad" role="status">Loading</p>;
  return null;
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return <div className="empty"><h2>{title}</h2>{children && <p>{children}</p>}</div>;
}

export function Tile({ name, value, note }: { name: string; value: string; note?: string }) {
  const missing = value === "not measured" || value === "not known";
  return <div className="tile"><span>{name}</span><strong className={missing ? "missing" : undefined}>{value}</strong>{note && <small>{note}</small>}</div>;
}

export class ErrorBoundary extends Component<{ fallback: ReactNode; children: ReactNode }, { failed: boolean }> {
  override state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }
  override render() { return this.state.failed ? this.props.fallback : this.props.children; }
}
