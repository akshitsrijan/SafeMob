-- Contract 1.2: the route each car drove, how fast its model ran, and the summary reports from Hermes.
-- Only adds to 0001, so it is safe on a database that already holds data.

-- The kind of data a device last sent. NULL until it sends something that says so.
ALTER TABLE devices ADD COLUMN source text CHECK (source IN ('live', 'replay', 'mock'));
UPDATE devices d SET source = (
    SELECT o.source FROM observations o WHERE o.device_id = d.device_id ORDER BY o.detected_at DESC LIMIT 1);

-- Old rows are pruned (TRACK_RETENTION_DAYS). Plain coordinates, because no query searches tracks by area.
CREATE TABLE track_points (
    device_id     text NOT NULL REFERENCES devices,
    recorded_at   timestamptz NOT NULL,      -- device time. One point per moment, so a repeated upload adds nothing
    lat           double precision NOT NULL CHECK (lat BETWEEN -90 AND 90),
    lon           double precision NOT NULL CHECK (lon BETWEEN -180 AND 180),
    accuracy_m    double precision NOT NULL CHECK (accuracy_m >= 0),
    heading_deg   double precision CHECK (heading_deg BETWEEN 0 AND 360),
    speed_mps     double precision,          -- NULL in this and the next columns means not measured
    lidar_far_m   double precision,
    lidar_near_m  double precision,
    imu_z_g       double precision,
    source        text NOT NULL CHECK (source IN ('live', 'replay', 'mock')),
    method        text NOT NULL CHECK (method IN ('gps', 'dead_reckoning')),
    PRIMARY KEY (device_id, recorded_at)
);

-- Speed of the detector on the car, one row per health report. Old rows are pruned (RUNTIME_RETENTION_DAYS).
CREATE TABLE model_runtime (
    device_id         text NOT NULL REFERENCES devices,
    recorded_at       timestamptz NOT NULL,  -- device time at the end of the measured window
    window_s          double precision NOT NULL CHECK (window_s >= 0),
    fps               double precision CHECK (fps >= 0),
    inference_ms_avg  double precision CHECK (inference_ms_avg >= 0),
    inference_ms_p95  double precision CHECK (inference_ms_p95 >= 0),
    frames            integer NOT NULL CHECK (frames >= 0),
    detections        integer NOT NULL CHECK (detections >= 0),
    model_version     text NOT NULL,
    source            text CHECK (source IN ('live', 'replay', 'mock')),   -- copied from devices.source
    PRIMARY KEY (device_id, recorded_at)
);
CREATE INDEX model_runtime_recorded_at ON model_runtime (recorded_at);

-- One report over a period. The per-hazard reports stay in "reports". Never pruned.
CREATE TABLE summary_reports (
    report_id       uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    -- Whole milliseconds, as in the API, so that paging with "before" is exact.
    created_at      timestamptz NOT NULL DEFAULT date_trunc('milliseconds', clock_timestamp()),
    period_since    timestamptz NOT NULL,
    period_until    timestamptz NOT NULL CHECK (period_until >= period_since),
    facts           jsonb NOT NULL,          -- built by code, never by the LLM
    summary         text NOT NULL,
    summary_source  text NOT NULL CHECK (summary_source IN ('llm', 'template')),
    llm_model       text
);
CREATE INDEX summary_reports_created_at ON summary_reports (created_at DESC);

-- For the time windows of /v1/stats and /v1/model/performance.
CREATE INDEX observations_detected_at ON observations (detected_at);
CREATE INDEX hazards_last_seen_at ON hazards (last_seen_at);
