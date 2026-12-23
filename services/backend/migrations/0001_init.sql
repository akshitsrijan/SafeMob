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
