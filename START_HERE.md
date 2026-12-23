# SafeMob: start here

One application that finds road hazards from a car, warns the driver, puts them on a map ranked by severity,
and writes a report on each one.

```text
Pico (LiDAR, IMU, GPS) --USB--> Jetson: YOLO + sensor fusion --live alerts--> web application
Camera ------------------------> Jetson: cache on disk ------upload---------> backend, database, reports
```

Live alerts go straight from the Jetson to the application, so they work without internet. Hazards are kept
on the Jetson until the backend has them.

## 1. Try it without hardware

Install [uv](https://docs.astral.sh/uv/), then, in this folder:

```bash
uv run safemob.py demo
```

The browser opens with a simulated car. Everything in it is made up and labelled "simulated".

### Database

Safemob needs PostgreSQL 14+ with PostGIS. It uses the first of these that it finds:

1. `DATABASE_URL=postgresql://...` in `.env`, for example from Neon. The first start creates the tables. The demo
   prefers a local database if there is one, so that made-up data stays out of Neon.
2. PostgreSQL with PostGIS in `.local/pgsql`, or installed with `pg_ctl` on the PATH.

## 2. Use the real car

The computer and the Jetson must be on the same Wi-Fi or phone hotspot.

**Computer**

```bash
uv run safemob.py run --jetson <address of the Jetson>
```

It prints the `BACKEND_URL` for the Jetson and the address for phones. Allow Python through the Windows firewall
on private networks if asked. Other devices need the access code, which is `APP_TOKEN` in `.env`. The connection is
not encrypted, so use your own Wi-Fi or hotspot and not a public one.

**Pico:** in Thonny, save `edge/firmware/safemob_pico.py` on the Pico as `main.py`. Keep a copy of what is there now.
The wiring is the same as for `TOTAL_HARDWARE.py`. That program also works, but it reports once a second,
which is too slow to confirm bumps. Close Thonny before starting the Jetson: only one program can use the port.

**Jetson**

```bash
git clone -b safemob-system https://github.com/akshitsrijan/SafeMob && cd SafeMob
cp edge/.env.example edge/.env      # fill in the two tokens and BACKEND_URL
edge/jetson.sh benchmark            # real speed and memory of YOLO on your Jetson
edge/jetson.sh export               # makes a faster model. Then set MODEL in edge/.env
edge/jetson.sh                      # start
```

If the speed is below about 3 frames per second, set `IMGSZ=480` or `320`, run `export` again, and compare. If that
is not enough, a smaller model such as YOLO26n has to be trained on the same data.

**No Jetson yet?** Plug the Pico and a USB camera into the computer. Set `CAMERA=0` in `edge/.env`:

```bash
uv sync --extra vision
cd edge
uv run --no-sync python -m safemob_edge
```

## 3. Measure before you trust positions

Copy `packages/hazard_geo/examples/calibration.template.json` to `edge/calibration.json`, fill it in and set
`CALIBRATION` in `edge/.env`. Until then an example is used, the application shows "Test data: calibration not
measured", and the hazards never mix with real ones. The most important values:

- camera checkerboard calibration at 1280 x 720, camera height, and tilt
- position and angle of both LiDARs
- which way the IMU is mounted: with the box still, the axis that reads about +9.8 is up

## What is where

| Folder | Content |
|---|---|
| `safemob.py` | Starts everything on the computer |
| `app/` | Web application and the server that joins all parts |
| `edge/` | Car software: sensors, camera, YOLO, fusion, cache, live stream, Pico program |
| `models/` | Trained YOLO26m model and its confidence limits per class |
| `packages/hazard_geo/` | Position, severity, confidence |
| `services/` | Backend, maps, reports and the MCP server for Hermes |
| `contracts/` | Data formats shared by all parts |
| `apps/public_demo/` | The public demonstration website |

## Test

```bash
uv run python -m pytest edge/tests app
```

Each folder in `services/` and `packages/` has its own tests. The backend tests need `TEST_DATABASE_URL`.

## Limits

- Not yet run on a real Jetson, Pico, camera or road.
- The plan asked for ROS. The Jetson reads the Pico directly instead, which leaves more of its memory for YOLO.
- A LiDAR depth is only a minimum. Severity limits and sensor weights are starting values, not calibrated.
- With 90% precision, the model finds about 38% of potholes in single validation pictures, 7% of fallen trees and
  1% of debris (`models/thresholds.json`). Lower the limits there to find more, at the price of more false alarms.
- This is a driver aid for demonstration. It must not be relied on for safety.
