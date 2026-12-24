-- The whole Safemob database, contract 1.2. For reading only: nothing runs this file.
-- It is every file in services/backend/migrations/, in order and unchanged. A test checks that.
-- An applied migration is never edited, so the note below that 0001 is a copy of this file is out of date.

-- Safemob contracts-v1. PostgreSQL 14+ with PostGIS 3.
-- services/backend/migrations/0001_init.sql is an exact copy of this file.

CREATE EXTENSION IF NOT EXISTS postgis;

CREATE TABLE devices (
    device_id      text PRIMARY KEY,
    first_seen_at  timestamptz NOT NULL DEFAULT now(),
    last_seen_at   timestamptz NOT NULL DEFAULT now(),
    reported_at    timestamptz,          -- device time of the health report below
    cache_backlog  integer CHECK (cache_backlog >= 0),
    sensors        jsonb                 -- NULL means never reported, not healthy
);

-- Merged static hazards. Derived from observations and clear_passes.
CREATE TABLE hazards (
    hazard_id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    hazard_class       text NOT NULL,
    is_test            boolean NOT NULL,  -- replay and mock data never merge with live data
    status             text NOT NULL CHECK (status IN ('unconfirmed', 'confirmed', 'resolved')),
    severity_level     text NOT NULL CHECK (severity_level IN ('low', 'medium', 'high', 'critical')),
    severity_reason    text NOT NULL,
    confidence_vision  double precision CHECK (confidence_vision BETWEEN 0 AND 1),
    confidence_fused   double precision NOT NULL CHECK (confidence_fused BETWEEN 0 AND 1),
    location           geography(Point, 4326) NOT NULL,
    accuracy_m         double precision NOT NULL CHECK (accuracy_m >= 0),
    heading_deg        double precision CHECK (heading_deg BETWEEN 0 AND 360),
    imu_confirmed      boolean NOT NULL,
    observation_count  integer NOT NULL,
    device_count       integer NOT NULL,
    sources            text[] NOT NULL,
    first_seen_at      timestamptz NOT NULL,
    last_seen_at       timestamptz NOT NULL,
    created_at         timestamptz NOT NULL DEFAULT now(),
    updated_at         timestamptz NOT NULL DEFAULT now(),
    place_name         text,
    geocoded_at        timestamptz        -- set once, so a hazard is looked up once
);
CREATE INDEX hazards_location_gist ON hazards USING gist (location);
CREATE INDEX hazards_location_geom_gist ON hazards USING gist ((location::geometry));
CREATE INDEX hazards_updated_at ON hazards (updated_at DESC);

CREATE TABLE observations (
    observation_id  uuid PRIMARY KEY,
    device_id       text NOT NULL REFERENCES devices,
    hazard_id       uuid REFERENCES hazards,  -- NULL for dynamic hazards or no location
    source          text NOT NULL CHECK (source IN ('live', 'replay', 'mock')),
    detected_at     timestamptz NOT NULL,
    received_at     timestamptz NOT NULL DEFAULT now(),
    hazard_class    text NOT NULL,
    kind            text NOT NULL CHECK (kind IN ('static', 'dynamic')),
    location        geography(Point, 4326),
    payload         jsonb NOT NULL            -- the observation exactly as received
);
CREATE INDEX observations_location_gist ON observations USING gist (location);
CREATE INDEX observations_hazard ON observations (hazard_id, detected_at DESC);
CREATE INDEX observations_device ON observations (device_id, detected_at DESC);

-- A vehicle drove over a hazard with the detector running and saw nothing.
CREATE TABLE clear_passes (
    hazard_id  uuid NOT NULL REFERENCES hazards,
    device_id  text NOT NULL REFERENCES devices,
    passed_at  timestamptz NOT NULL,
    PRIMARY KEY (hazard_id, device_id, passed_at)
);

CREATE TABLE reports (
    report_id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    hazard_id         uuid NOT NULL REFERENCES hazards,
    created_at        timestamptz NOT NULL DEFAULT now(),
    facts             jsonb NOT NULL,
    summary           text NOT NULL,
    summary_source    text NOT NULL CHECK (summary_source IN ('llm', 'template')),
    llm_model         text,
    suggested_action  text NOT NULL,
    flags             jsonb NOT NULL DEFAULT '[]'
);
CREATE INDEX reports_hazard ON reports (hazard_id, created_at DESC);

-- Written by X1. Kept apart from observations so that it can never confirm a hazard.
CREATE TABLE external_hazards (
    external_id     uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    source_name     text NOT NULL,
    licence         text NOT NULL,
    original_id     text NOT NULL,
    original_class  text NOT NULL,
    hazard_class    text,                     -- NULL when it matches nothing in model.names
    imported_at     timestamptz NOT NULL DEFAULT now(),
    location        geography(Point, 4326) NOT NULL,
    payload         jsonb NOT NULL,
    UNIQUE (source_name, original_id)
);
CREATE INDEX external_hazards_location_gist ON external_hazards USING gist (location);

-- Geocoding is limited to one outside request per second across all processes.
CREATE TABLE geocode_cache (
    cache_key     text PRIMARY KEY,           -- rounded "lat,lon"
    road          text,
    place_name    text,
    display_name  text,                       -- all NULL when nothing was found
    fetched_at    timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE geocode_throttle (
    id               boolean PRIMARY KEY DEFAULT true CHECK (id),
    next_request_at  timestamptz NOT NULL DEFAULT '-infinity'
);
INSERT INTO geocode_throttle DEFAULT VALUES;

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
