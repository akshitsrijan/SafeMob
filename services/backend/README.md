# Safemob backend

FastAPI service for observation upload, merged hazards, reports, device status and maps. It
implements the endpoints marked `x-owner: C1` in `contracts/openapi.yaml` and validates requests
against that file, so the `contracts/` folder must be present at run time.

## Run

```bash
uv sync
uv run --env-file .env python -m safemob_backend.migrate      # needs PostgreSQL 14+ with PostGIS
uv run --env-file .env uvicorn safemob_backend.app:create_app --factory --host 127.0.0.1 --port 8000
uv run --env-file .env python -m safemob_backend.mock_data    # optional, all marked "mock"
```

Copy `.env.example` to `.env` first. The maps endpoint (`services/maps`) runs inside this process.
There is no unauthenticated health endpoint. Use `GET /v1/maps/config` with a token, or a TCP check.

`migrate` fails and changes nothing if the database already has tables with the same names.

## Test

```bash
TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:5432/postgres uv run pytest
```

The user in that URL must be able to create databases and the PostGIS extension. Each run uses its
own temporary database. Without the variable, only the tests that need no database run. Nominatim is
always stubbed.

## Notes

- A device counts as online for `DEVICE_ONLINE_SECONDS` after any upload. A car with nothing to
  report should send `{"observations": [], "device_status": {...}}` about once a minute.
- Merge thresholds are in `MergeRules` in `settings.py`. They are starting values.
- Polling clients should pass a `since` a few seconds before their last poll, because an upload in
  progress becomes visible slightly after its `updated_at`.
- New hazards are sent to Nominatim once to get a place name. Hazards that are only mock are not.
  Set `GEOCODE_HAZARDS=false` to turn this off.
