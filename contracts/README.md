# Safemob contracts, version 1.2

Built from section 5 of `SAFEMOB_KAMPUNG_SESSION.md` and tagged `contracts-v1`. Version 1.1 adds only `alert`. Version 1.2 is
described in `CONTRACT-1.2.md` and marked `x-since: '1.2'` in `openapi.yaml`. After the tag, any
change needs a `CONTRACT-CHANGE` message to all leads and the user's approval.

| File | Content |
|---|---|
| `hazard.schema.json` | One hazard observation (JSON Schema 2020-12) |
| `openapi.yaml` | Every HTTP endpoint, and the messages of the live stream |
| `CONTRACT-1.2.md` | What 1.2 adds, and what "detected correctly" means |
| `schema.sql` | The whole database, for reading: all files in `services/backend/migrations/`, in order. After adding a migration, append it here. A test compares them |
| `examples/` | Example payloads. All of it is invented and marked `mock` |

`hazard_class` is not an enum. Names come from `model.names` at run time.

## Tokens

| Token | May do |
|---|---|
| `DEVICE_TOKEN` | `POST /v1/observations:batch` only |
| `APP_TOKEN` | Every `GET` |
| `MCP_TOKEN` | Every `GET`, plus `POST /v1/hazards/{id}/report` and `POST /v1/reports` |

A missing or unknown token gets 401. A valid token without the permission gets 403.

## Additions to section 5, approved by the user on 2026-12-23

All are optional. Clients that ignore them still work. They are marked `x-additive` in `openapi.yaml`.

| Addition | Why section 5 is not enough |
|---|---|
| `device_status` in the upload batch | Nothing else carries cache backlog and sensor health to the backend |
| `passes` in the upload batch, ignored by default since 1.2 | `resolved` needs passes that saw nothing, and nothing reports them |
| `GET /v1/hazards?reported=false` | `list_unreported_hazards` |
| `GET /v1/hazards?include=device_status` | `get_system_health` needs all devices without knowing their ids |
| `GET /v1/hazards?limit=` and `truncated` | Keeps responses bounded |
| `alert` in live `hazard` messages (added in 1.1) | The map stores a hazard's own severity. Critical because the car may not stop in time depends on one car's speed, so it is only for live alerts |

There are also three supporting tables: `clear_passes`, `geocode_cache` and `geocode_throttle`.

## Details of version 1.2

- **Only hazards reach the database** unless two settings say otherwise. `CONTRACT-1.2.md` has the rule and what follows
  from it: `online` only means "uploaded recently", and hazards are never resolved automatically.
- **`last_position`** without a track is calculated from the newest observation that has a location, a heading and
  `position_vehicle_m`. `location` is the hazard, so the backend steps back by the distance between car and hazard.
- **Windows** include `since` and exclude `until`, so consecutive windows never count anything twice. `since` later than
  `until` gets 422.
- **Track upload.** Points are checked one by one. The answer then has a `track` object with the numbers stored, already
  known and rejected, and the first reason. A point dated more than a day ahead of the server is rejected, because it
  would stay the last position of its device. More than 500 points in one request gets 422.
- **Test data.** `ModelRuntime` does not say whether it is live. The backend uses the `source` of what the device last sent.
  A device that has never said so is not known to be a test, so it counts.
- **`device_id` in model performance** limits observations and speed to that device, and hazards to those it has seen.
  The status of such a hazard can still come from other cars.
- **Resolved hazards** count in `hazards` but not in `hazards_confirmed`, even if they were confirmed before.
- **`runtime` averages** are weighted: `fps_avg` by the length of each report, `inference_ms_avg` by its frames.
- **`validation`** is about the model file on the server, at the confidence with the best F1. It does not depend on the
  window or the device. It is null when the server does not have the file.
- **Live `health` messages** can carry `model` too, measured since the previous health message.
- **Summary report facts** follow `SummaryFacts`. Extra keys are kept.

## How ambiguities were resolved

- **Nulls.** All observation keys are required, and unmeasured values are `null`. `confidence.fused`,
  `severity` and `model_version` may be null only when `source` is `external`.
- **`imu_confirmed`** is `null` when no check was possible, and `false` when the check found nothing.
- **Dynamic hazards** in a batch are acknowledged and kept as observations, but never become a map
  hazard. The same applies to observations without a location. Their `hazard_id` is null.
- **Mock and replay data** merge with each other, so the bench test works, but never with `live` data.
  A mock car therefore cannot confirm a real hazard. Clients must label hazards whose `sources`
  contain `mock`.
- **`source: external`** is rejected by the upload endpoint. External records live in
  `external_hazards` and never confirm anything.
- **Merge radius** is 10 m. It grows by the metres by which the worse `accuracy_m` exceeds 5, up to
  30 m in total. Travel directions must be within 45 degrees. An unknown heading matches any.
- **Merged values.** Severity is the most severe level seen. Confidence is the highest seen. Location
  is the average weighted by accuracy.
- **Resolved** (only with `STORE_WITHOUT_HAZARDS=true`, because it needs `passes`) means three separate clear passes since the hazard was last seen. A later detection
  reopens it.
- **`since`** compares `updated_at`, because cached uploads can arrive long after `detected_at`.
- **Reports** are kept when a new one is posted. The newest is served.
- **Live stream.** `StreamMessage` in `openapi.yaml` defines the three message types. Browsers cannot
  set an `Authorization` header on a WebSocket. Suggested for J1 and X2 to confirm: offer the
  subprotocols `bearer` and the token, and have the server select `bearer`. Do not put it in the URL.
- **`DEVICE_TOKEN` is shared,** so the backend trusts the `device_id` a vehicle sends.
