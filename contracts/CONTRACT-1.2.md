# Contract 1.2: additions to 1.1

Everything here is additive: existing 1.1 clients keep working. Missing readings are `null`, never `0`.
TypeScript shapes of all responses are in `apps/web/src/contract.ts`; the two must agree.

## Meaning of "detected correctly"

There is no human ground truth on the road. A hazard counts as correctly detected when its status is `confirmed`:
the IMU confirmed it, or two or more different cars saw it. Reports and screens say "confirmed", and never call a
confirmation rate "accuracy". Validation-set precision and recall are shown separately and labelled as such.

## Only hazards reach the database

The user's rule: nothing is sent or stored unless a road hazard was detected.

- **Car:** uploads as soon as a hazard observation is final, and never without one. `device_status`, with `model`, goes
  along as it is at that moment. The live stream is separate and does not change.
- **Backend:** a batch without a stored or duplicate observation writes nothing at all. `track` and `passes` are ignored
  even next to hazards, and so is the status of a car that has no hazard in the batch. The answer is still 200, and lists
  what was left out in `ignored`.
- `UPLOAD_WITHOUT_HAZARDS=true` on the car and `STORE_WITHOUT_HAZARDS=true` on the backend, both together, bring back the
  route, the passes and a status every 30 s.

What follows from this rule:

- `online` means "uploaded in the last 120 s". A car that finds nothing looks offline.
- Hazards are never marked `resolved` automatically, because that needs passes that found nothing.
- `GET /v1/devices/{id}/track` returns no points. `last_position` is where the car was when it last saw a hazard.
- `runtime` in the model performance has one sample per upload.

## Upload: `POST /v1/observations:batch` (DEVICE_TOKEN), two optional additions

- `track`, only with the two settings above: up to 500 `TrackPoint`. The car records a point after moving 5 m or after 30 s, at most one a second.
  The key is (`device_id`, `recorded_at`), so sending one again never duplicates it.
- `device_status.model`: `ModelRuntime`, measured since the previous status. The simulator sends null timings.

## New endpoints

| Endpoint | Token | Returns |
|---|---|---|
| `GET /v1/devices` | APP, MCP | `{devices: DeviceSummary[]}`, most recently seen first |
| `GET /v1/devices/{id}/track?since=&until=&limit=` | APP, MCP | `{device_id, points: TrackPoint[], truncated}`. The newest `limit` points (default 1000, max 5000), oldest first |
| `GET /v1/stats?since=&until=&include_test=` | APP, MCP | `Stats` |
| `GET /v1/model/performance?since=&until=&device_id=&include_test=` | APP, MCP | `ModelPerformance` |
| `POST /v1/reports` | MCP | Stores a `SummaryReportInput`. 201 when new, 200 when `report_id` is already stored |
| `GET /v1/reports?limit=&before=` | APP, MCP | `{reports: SummaryReport[], truncated}`, newest first (default 20, max 100) |
| `GET /v1/reports/{id}` | APP, MCP | `SummaryReport` |

- `since` defaults to 24 hours before `until`, and `until` to now. For hazards the window applies to `last_seen_at`,
  for observations to `detected_at`.
- `include_test` defaults to false: mock and replay data are left out unless asked for.
- `HazardObservation`, `HazardFeature` and the live stream messages do not change.

## Tables (migration `0002`)

`track_points`, `model_runtime`, `summary_reports`. `0001_init.sql` is never edited. Old track points and runtime rows
are pruned after a configurable number of days. Hazards, observations and reports are never pruned.

## New MCP tools

`list_devices`, `get_device_track`, `get_stats`, `get_model_performance`, `list_summary_reports`,
`submit_summary_report`. In the last one the LLM supplies only the summary; code builds the facts.
