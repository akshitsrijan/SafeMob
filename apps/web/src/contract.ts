// Response shapes of the backend and the live stream. Source: contracts/ (1.1) and contracts/CONTRACT-1.2.md.
// Shared by every part of the web app. null always means "not measured".

export type Level = "low" | "medium" | "high" | "critical";
export type Status = "unconfirmed" | "confirmed" | "resolved";
export type Source = "live" | "replay" | "mock";
export type SensorName = "camera" | "lidar_near" | "lidar_far" | "imu" | "gps";
export type SensorState = "ok" | "degraded" | "dead" | "unknown";

export interface Severity { level: Level; reason: string }
export interface Confidence { vision: number | null; fused: number | null }
export interface Position { lat: number; lon: number; accuracy_m: number; method: "gps" | "dead_reckoning" }

export interface HazardObservation {
  observation_id: string; device_id: string; source: Source; detected_at: string;
  hazard_class: string; kind: "static" | "dynamic";
  confidence: Confidence; severity: Severity;
  position_vehicle_m: { x: number; y: number; z: number | null } | null;
  location: Position | null; heading_deg: number | null; speed_mps: number | null;
  evidence: {
    lidar_far_m: number | null; lidar_near_m: number | null;
    imu_z_peak_g: number | null; imu_confirmed: boolean | null;
  };
  bbox_xyxy_px: [number, number, number, number] | null;
  model_version: string;
}

export interface HazardProperties {
  hazard_class: string; status: Status; severity: Severity; confidence: Confidence;
  accuracy_m: number; heading_deg: number | null; imu_confirmed: boolean;
  observation_count: number; device_count: number; sources: Source[];
  first_seen_at: string; last_seen_at: string; updated_at: string; place_name: string | null;
}
export interface HazardFeature {
  type: "Feature"; id: string;
  geometry: { type: "Point"; coordinates: [number, number] };   // lon, lat
  properties: HazardProperties;
}
export interface HazardCollection { type: "FeatureCollection"; features: HazardFeature[]; truncated?: boolean }
export interface HazardReport {
  report_id: string; hazard_id: string; created_at: string; facts: Record<string, unknown>; summary: string;
  summary_source: "llm" | "template"; llm_model: string | null; suggested_action: string; flags: string[];
}
export interface HazardDetail extends HazardFeature { observations: HazardObservation[]; report: HazardReport | null }

export interface SensorReading { status: SensorState; last_reading_at: string | null; detail: string | null }
export type Sensors = Partial<Record<SensorName, SensorReading>>;

// ---- live stream, straight from the car ----
export interface Telemetry {
  device_id: string; source: Source; measured_at: string; location: Position | null;
  heading_deg: number | null; speed_mps: number | null;
  lidar_far_m: number | null; lidar_near_m: number | null; imu_z_g: number | null;
}
export interface Health { device_id: string; reported_at: string; cache_backlog: number | null; sensors: Sensors; model?: ModelRuntime }
export type StreamMessage =
  | { type: "telemetry"; sent_at: string; data: Telemetry }
  | { type: "health"; sent_at: string; data: Health }
  | { type: "hazard"; sent_at: string; data: HazardObservation; alert?: Severity | null };

// ---- 1.2 ----
export interface TrackPoint {
  device_id: string; source: Source; recorded_at: string;
  lat: number; lon: number; accuracy_m: number; method: "gps" | "dead_reckoning";
  heading_deg: number | null; speed_mps: number | null;
  lidar_far_m: number | null; lidar_near_m: number | null; imu_z_g: number | null;
}
export interface ModelRuntime {
  model_version: string; window_s: number; frames: number; detections: number;
  fps: number | null; inference_ms_avg: number | null; inference_ms_p95: number | null;
}
export interface DeviceSummary {
  device_id: string; online: boolean; last_seen_at: string; reported_at: string | null;
  cache_backlog: number | null; sensors: Sensors | null;
  last_position: TrackPoint | null;                 // stored, so never show it as live
  model: (ModelRuntime & { recorded_at: string }) | null;
}
export interface Stats {
  window: { since: string; until: string }; include_test: boolean;
  hazards: { total: number; by_severity: Record<Level, number>; by_status: Record<Status, number>;
             by_class: { hazard_class: string; count: number }[] };
  observations_total: number;
  observations_by_hour: { hour: string; count: number }[];     // UTC hours, empty hours left out
  devices_total: number; devices_online: number;
}
export interface ModelPerformance {
  generated_at: string; window: { since: string; until: string }; include_test: boolean; device_id: string | null;
  model_versions: string[];
  observations: number;
  vision_confidence_avg: number | null; fused_confidence_avg: number | null;
  imu_checked: number; imu_confirmed: number; imu_confirmation_rate: number | null;   // null when nothing was checked
  hazards: number; hazards_confirmed: number; hazard_confirmation_rate: number | null;
  by_class: { hazard_class: string; observations: number; vision_confidence_avg: number | null;
              imu_checked: number; imu_confirmed: number }[];
  runtime: { samples: number; latest_at: string | null; fps_avg: number | null;
             inference_ms_avg: number | null; inference_ms_p95_max: number | null };
  validation: { precision: number; recall: number; map50: number; map50_95: number; note: string } | null;
}
export interface SummaryFacts {
  window: { since: string; until: string }; is_mock: boolean;
  confirmed_total: number; confirmed_truncated: boolean;
  confirmed_hazards: { hazard_id: string; hazard_class: string; severity: Severity; confidence: Confidence;
                       lat: number; lon: number; place_name: string | null; last_seen_at: string }[];
  unconfirmed_total: number;
  model_performance: ModelPerformance;             // generated_at is the time of measurement
}
export interface SummaryReportInput {
  report_id?: string; period_since: string; period_until: string; facts: SummaryFacts;
  summary: string; summary_source: "llm" | "template"; llm_model: string | null;
}
export interface SummaryReport extends Omit<SummaryReportInput, "report_id"> { report_id: string; created_at: string }
