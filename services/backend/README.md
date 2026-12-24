# Safemob backend

FastAPI service for observation upload, merged hazards, reports, devices, tracks, statistics, model performance and maps. It
implements the endpoints marked `x-owner: C1` in `contracts/openapi.yaml` and validates requests
against that file, so the `contracts/` folder must be present at run time.

## Run

```bash
uv sync
uv run --env-file .env python -m safemob_backend.check_db     # look first. Changes nothing
uv run --env-file .env python -m safemob_backend.migrate      # needs PostgreSQL 14+ with PostGIS
uv run --env-file .env uvicorn safemob_backend.app:create_app --factory --host 127.0.0.1 --port 8000
uv run --env-file .env python -m safemob_backend.mock_data    # optional, all marked "mock"
```

Copy `.env.example` to `.env` first. The maps endpoint (`services/maps`) runs inside this process.
There is no unauthenticated health endpoint. Use `GET /v1/maps/config` with a token, or a TCP check.

## Connect a database

1. Put its address in `.env` as `DATABASE_URL`. Neon works, including its pooled address (`-pooler` in the host name),
   because the code uses no session state and no prepared statements.
2. Run `check_db`. In one read-only transaction it reports the server version, whether PostGIS is installed or available,
   whether the user may create tables and extensions, which migrations are applied, and which existing tables would clash
   with ours. It never prints the address or the password. It exits with 0 when `migrate` should work, 1 when something
   is in the way, and 2 when it could not connect.
3. Run `migrate`. It applies what is missing in one transaction. If anything fails, for example a table with the same name,
   nothing has changed. `safemob.py` also runs it on every start.

An applied migration is never edited. Add a new file, and append it to `contracts/schema.sql`.

## What is stored

By default **only hazards**. A batch without a stored or duplicate hazard observation writes nothing and does not even open
a connection. Next to hazards, only the status of the car that saw them is stored. The server enforces this whatever a
client sends, answers 200 and names what it left out in `ignored`. Consequences:

- `online` means "uploaded within `DEVICE_ONLINE_SECONDS`". A car that finds nothing looks offline.
- Hazards are never marked `resolved` automatically, because that needs passes that found nothing.
- Tracks are empty. `last_position` is where the car was when it last saw a hazard, worked out from the observation.

`STORE_WITHOUT_HAZARDS=true`, with `UPLOAD_WITHOUT_HAZARDS=true` on the cars, stores routes, passes and regular status too.

Two things are written without an upload: place names, looked up once per new hazard or when someone asks for one
(`GEOCODE_HAZARDS`), and the reports from Hermes.

## What is kept

| Data | Kept |
|---|---|
| Hazards, observations, clear passes, reports, summary reports | Always |
| `track_points`: at most one a second per car, and only when it moved 5 m or 30 s passed | `TRACK_RETENTION_DAYS`, 30 |
| `model_runtime`: one row per health report, about every 30 s per car | `RUNTIME_RETENTION_DAYS`, 90 |

0 keeps everything. Pruning runs after an upload, at most once an hour per process, in short transactions of 5000 rows. Of
several server processes only one prunes at a time, and an idle server does not wake the database. When all points of a
car have been pruned, its `last_position` is null.

## Test

```bash
TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:5432/postgres uv run pytest
```

**Do not point `TEST_DATABASE_URL` at the server with your real data.** The tests CREATE temporary databases on that
server (`safemob_test_...`) and DROP them at the end. Use a throwaway server. The user in the URL must be able to create
databases and the PostGIS extension, and the address must not be a pooled one. `DATABASE_URL` is never used by the tests.

Without the variable the database tests are skipped, and only the tests that need no database run. Nominatim is always
stubbed.

## Notes

- `THRESHOLDS_FILE` names the model's `thresholds.json` (default `models/thresholds.json` in the repository). It is read
  at start. Without it, `validation` in the model performance is null.
- Merge thresholds are in `MergeRules` in `settings.py`. They are starting values.
- Polling clients should pass a `since` a few seconds before their last poll, because an upload in
  progress becomes visible slightly after its `updated_at`.
- New hazards are sent to Nominatim once to get a place name. Hazards that are only mock are not.
  Set `GEOCODE_HAZARDS=false` to turn this off.
