import type { RankedHazard } from "./hazards";
import { origin } from "./hazards";

type Cell = string | number | boolean | null;

/**
 * One CSV cell. A spreadsheet runs text that starts with = + - or @ as a formula, also after spaces, tabs or
 * line breaks, so such text gets a leading apostrophe. Numbers are ours and stay numbers.
 */
export function csvCell(value: Cell): string {
  if (value === null) return "";
  if (typeof value !== "string") return String(value);
  const safe = /^[\s\u0000-\u001f\ufeff]*[=+\-@\uff1d\uff0b\uff0d\uff20]/.test(value) || /^[\t\r\n]/.test(value) ? `'${value}` : value;
  return /[",;\r\n\t]/.test(safe) || safe !== safe.trim() ? `"${safe.replaceAll('"', '""')}"` : safe;
}

const COLUMNS: [string, (h: RankedHazard) => Cell][] = [
  ["rank", h => h.rank],
  ["hazard_id", h => h.feature.id],
  ["type", h => h.feature.properties.hazard_class],
  ["severity", h => h.feature.properties.severity.level],
  ["severity_reason", h => h.feature.properties.severity.reason],
  ["status", h => h.feature.properties.status],
  ["latitude", h => h.feature.geometry.coordinates[1]],
  ["longitude", h => h.feature.geometry.coordinates[0]],
  ["accuracy_m", h => h.feature.properties.accuracy_m],
  ["vision_confidence", h => h.feature.properties.confidence.vision],
  ["fused_confidence", h => h.feature.properties.confidence.fused],
  ["imu_confirmed", h => h.feature.properties.imu_confirmed],
  ["observations", h => h.feature.properties.observation_count],
  ["cars", h => h.feature.properties.device_count],
  ["place", h => h.feature.properties.place_name],
  ["first_seen_at", h => h.feature.properties.first_seen_at],
  ["last_seen_at", h => h.feature.properties.last_seen_at],
  ["data", h => origin(h.feature.properties.sources) || "live"],
];

export function hazardsCsv(hazards: readonly RankedHazard[]): string {
  const rows = [COLUMNS.map(([name]) => name), ...hazards.map(h => COLUMNS.map(([, read]) => csvCell(read(h))))];
  return rows.map(row => row.join(",")).join("\r\n") + "\r\n";
}

export function download(name: string, text: string): void {
  // The byte order mark makes Excel read place names as UTF-8.
  const url = URL.createObjectURL(new Blob(["\ufeff", text], { type: "text/csv;charset=utf-8" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
}
