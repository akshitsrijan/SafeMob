"""Safemob car software.

    python -m safemob_edge --simulate                    a made-up car, no hardware
    python -m safemob_edge --camera 0 --serial auto      real camera and Pico

Addresses and tokens come from the environment or from edge/.env. See edge/.env.example.
"""
import argparse
import os
import signal
import sqlite3
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE.parent / "packages" / "hazard_geo"))

from hazard_geo import classes_without_rules, load_config  # noqa: E402

from .fusion import Fusion, Tuning  # noqa: E402
from .record import ModelMeter, TrackRecorder  # noqa: E402
from .store import Cache, Uploader  # noqa: E402
from .stream import Stream, now_iso  # noqa: E402

EXAMPLE_CALIBRATION = HERE.parent / "packages" / "hazard_geo" / "examples" / "calibration.mock.json"


def read_env_file(path):
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            name, eq, value = line.strip().partition("=")
            if eq and not name.startswith("#"):
                os.environ.setdefault(name.strip(), value.strip())


def arguments():
    env = os.environ.get
    p = argparse.ArgumentParser(prog="safemob_edge", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--simulate", action="store_true", help="made-up sensors and hazards, labelled mock")
    p.add_argument("--once", action="store_true", help="stop at the end of the simulated route or video")
    p.add_argument("--speedup", type=float, default=1.0, help="simulation only")
    p.add_argument("--camera", default=env("CAMERA", "0"), help="USB camera number, video file or tcp://host:port")
    p.add_argument("--serial", default=env("SERIAL_PORT", "auto"), help="Pico port, auto, or none")
    p.add_argument("--model", default=env("MODEL", str(HERE.parent / "models" / "safemob_yolo26m.pt")))
    p.add_argument("--thresholds", default=env("THRESHOLDS", str(HERE.parent / "models" / "thresholds.json")))
    p.add_argument("--imgsz", type=int, default=int(env("IMGSZ", "640")))
    p.add_argument("--calibration", default=env("CALIBRATION", ""), help="measured calibration file")
    p.add_argument("--device-id", default=env("DEVICE_ID", "car-01"))
    p.add_argument("--backend", default=env("BACKEND_URL", ""), help="empty: keep hazards in the cache")
    p.add_argument("--upload-without-hazards", action="store_true",
                   default=env("UPLOAD_WITHOUT_HAZARDS", "false").strip().lower() in ("1", "true", "yes"),
                   help="also upload the route, and the status every 30 s. Normally only hazards are sent")
    p.add_argument("--cache", default=env("CACHE_FILE", str(HERE / "cache.sqlite")))
    p.add_argument("--host", default=env("STREAM_HOST", "0.0.0.0"))
    p.add_argument("--port", type=int, default=int(env("STREAM_PORT", "8766")))
    return p.parse_args()


class Car:
    def __init__(self, args):
        for name in ("APP_TOKEN", "DEVICE_TOKEN"):
            if len(os.environ.get(name, "")) < 16:
                sys.exit("%s is missing. Copy edge/.env.example to edge/.env and fill it in." % name)
        self.args = args
        self.cfg = load_config(args.calibration or str(EXAMPLE_CALIBRATION))
        self.cache = Cache(args.cache)
        self.stream = Stream(args.host, args.port, os.environ["APP_TOKEN"])
        self.uploader = Uploader(self.cache, args.backend, os.environ["DEVICE_TOKEN"], self.status,
                                 without_hazards=args.upload_without_hazards) \
            if args.backend else None
        self.lock = threading.Lock()
        self.stopping = threading.Event()
        self.camera = self.sensors = self.detector = None
        self.last_frame = None
        self.frame_times = []
        self.ahead_s = 0.0          # a sped-up simulation runs ahead of the clock
        self.model_name = "mock" if args.simulate else Path(args.model).stem
        self.fusion = self._new_fusion()
        self.track = TrackRecorder(self.cache.add_track) if args.upload_without_hazards else None
        if not args.upload_without_hazards:
            self.cache.drop_route()
        self.meters = None          # for the live stream and for the backend, from the moment the model runs

    def _new_fusion(self):
        env = os.environ.get
        tuning = Tuning(front_axle_x_m=float(env("FRONT_AXLE_X_M", "0.8")),
                        imu_min_peak_g=float(env("IMU_MIN_PEAK_G", "0.3")))
        return Fusion(self.cfg, self.args.device_id, self.model_name, self.on_live, self.on_store,
                      self.cache.add_pass if self.args.upload_without_hazards else None, self.args.simulate, tuning)

    # ----- results -----

    def on_live(self, observation, alert):
        self.stream.send("hazard", observation, alert)      # always before the cache
        if alert:
            print("ALERT %-8s %s: %s" % (alert["level"], observation["hazard_class"], alert["reason"]), flush=True)

    def on_store(self, observation):
        self.cache.add(observation)
        if self.uploader:
            self.uploader.wake()

    def fps(self):
        recent = [t for t in self.frame_times if t > time.time() - 5]
        return round((len(recent) - 1) / (recent[-1] - recent[0]), 1) if len(recent) > 1 else 0.0

    def health(self):
        r, now = self.fusion.reading, time.time()
        car_now = now + self.ahead_s
        fresh = r is not None and car_now - r.t_s < 5
        seen = now_iso()

        def state(status, detail=None):
            return {"status": status, "last_reading_at": seen if status == "ok" else None, "detail": detail}

        def lidar(status):
            if not fresh:
                return state("dead", "no data from the Pico")
            return state("ok") if status == "ok" else state("dead" if status == "no reply" else "degraded", status)
        sensors = {
            "lidar_far": lidar(r.far_status if r else ""), "lidar_near": lidar(r.near_status if r else ""),
            "imu": state("ok") if fresh and r.accel_mps2 else state("dead", "no data"),
        }
        pose = self.fusion.poses.pose_at(car_now)
        if not fresh or not (r.gps_heard or r.lat is not None):
            sensors["gps"] = state("dead", "no data")
        else:
            sensors["gps"] = state("ok") if pose.method == "gps" else state("degraded", pose.reason[:200])
        if self.last_frame and now - self.last_frame < 10:
            sensors["camera"] = state("ok", "%.1f frames per second" % self.fps())
        else:
            sensors["camera"] = state("dead", "no frames")
        if self.args.simulate:
            for s in sensors.values():
                s["detail"] = "mock" + (": " + s["detail"] if s["detail"] else "")
        return {"device_id": self.args.device_id, "reported_at": seen, "cache_backlog": self.cache.backlog(),
                "sensors": sensors}

    def start_meters(self):
        self.meters = ModelMeter(self.model_name), ModelMeter(self.model_name)

    def _with_model(self, health, meter):
        model = self.meters[meter].take(timed=not self.args.simulate) if self.meters else None
        if model:
            health["model"] = model
        return health

    def status(self):
        """For the backend, called by the uploader."""
        with self.lock:
            health = self.health()
        return self._with_model(health, 1)

    # ----- loops -----

    def report_loop(self):
        n, said = 0, False
        while not self.stopping.wait(0.2):
            with self.lock:
                now = time.time() + self.ahead_s
                message = self.fusion.telemetry(now)
                health = self.health() if n % 25 == 0 else None
            self.stream.send("telemetry", message)
            if health:
                self.stream.send("health", self._with_model(health, 0))
            n += 1
            if self.track is None:
                continue
            try:                    # after the live messages, and outside the lock
                self.track.add(now, message)
            except sqlite3.Error as e:
                if not said:
                    said = True
                    print("The route cannot be recorded: %s" % e, flush=True)

    def on_reading(self, reading):
        with self.lock:
            self.fusion.add_reading(reading)

    def on_frame(self, t, detections, size, seconds=None):
        with self.lock:
            self.fusion.add_frame(t, detections, size)
        for meter in self.meters or ():
            meter.add(len(detections), seconds)
        self.last_frame = time.time()
        self.frame_times = self.frame_times[-60:] + [self.last_frame]

    def preview(self, image, detections):
        import cv2
        for d in detections:
            x1, y1, x2, y2 = (int(v) for v in d.box)
            cv2.rectangle(image, (x1, y1), (x2, y2), (0, 190, 255), 3)
            cv2.putText(image, "%s %.0f%%" % (d.name.replace("_", " "), d.confidence * 100),
                        (x1, max(24, y1 - 8)), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 190, 255), 2)
        small = cv2.resize(image, (640, int(640 * image.shape[0] / image.shape[1])))
        ok, jpeg = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 60])
        if ok:
            self.stream.send_preview(jpeg.tobytes())

    def run_simulation(self):
        from .simulator import Simulator
        try:
            import cv2
            import numpy as np
        except ImportError:
            cv2 = np = None
        size = (self.cfg.camera.image_width_px, self.cfg.camera.image_height_px)
        self.start_meters()
        while not self.stopping.is_set():
            began = time.time()
            car, shown = Simulator(self.cfg, began), 0.0
            for t, reading, boxes in car.steps():
                self.stopping.wait(max(0.0, began + (t - began) / self.args.speedup - time.time()))
                if self.stopping.is_set():
                    return
                self.ahead_s = max(0.0, t - time.time())
                self.on_reading(reading)
                if boxes is not None:
                    self.on_frame(t, boxes, size)
                    if cv2 is not None and self.stream.has_viewers() and time.time() - shown > 0.2:
                        shown = time.time()
                        self.preview(car.picture(cv2, np, t - began), boxes)
            with self.lock:
                self.fusion.flush()
                if self.args.once:
                    return
                self.fusion = self._new_fusion()            # the car is back at the start
            self.stopping.wait(3)

    def run_hardware(self):
        from .camera import Camera
        from .detector import Yolo
        from .sensors import SerialSensors
        limits = self.args.thresholds if os.path.exists(self.args.thresholds) else None
        print("Loading %s" % self.model_name, flush=True)
        self.detector = Yolo(self.args.model, limits, self.args.imgsz)
        size = (self.cfg.camera.image_width_px, self.cfg.camera.image_height_px)
        self.camera = Camera(self.args.camera, *size)
        self.camera.start()
        if self.args.serial != "none":
            self.sensors = SerialSensors(self.args.serial, self.on_reading)
            self.sensors.start()
        seq, shown, checked = 0, 0.0, False
        self.start_meters()
        while not self.stopping.is_set():
            got = self.camera.latest(seq, 1.0)
            if got is None:
                if self.camera.finished and self.args.once:
                    break
                with self.lock:
                    self.fusion.tick(time.time())
                continue
            seq, t, image = got
            detections = self.detector(image)
            if not checked:
                checked = True
                missing = classes_without_rules(self.detector.names.values())
                if missing:
                    print("No rules for these classes, they are ignored: %s" % ", ".join(missing), flush=True)
            self.on_frame(t, detections, size, self.detector.seconds)
            if self.stream.has_viewers() and time.time() - shown > 0.2:
                shown = time.time()
                self.preview(image, detections)
        with self.lock:
            self.fusion.flush()

    def run(self):
        self.stream.start()
        self.stream.ready.wait(10)
        if self.stream.error:
            sys.exit("Cannot open the live stream on port %d: %s" % (self.args.port, self.stream.error))
        print("Live stream on port %d. Data is labelled %r." % (self.args.port, self.fusion.source), flush=True)
        if self.fusion.source == "replay":
            print("The calibration has not been measured, so this counts as TEST data, not live map data.", flush=True)
        if self.uploader:
            self.uploader.start()
        threading.Thread(target=self.report_loop, daemon=True).start()
        try:
            self.run_simulation() if self.args.simulate else self.run_hardware()
        except KeyboardInterrupt:
            pass
        finally:
            self.stopping.set()
            for part in (self.sensors, self.camera):
                if part:
                    part.stop()
            if self.uploader:
                self.uploader.stop()
                self.uploader.join(5)
                if not self.uploader.is_alive():
                    try:                # one last try, so a short drive is complete on the map
                        self.uploader.upload_once(True)
                        if self.args.upload_without_hazards:
                            self.uploader.upload_track(at_once=True)
                    except OSError:
                        pass
            self.stream.stop()
        print("Stopped. %d hazards are waiting to be uploaded." % self.cache.backlog(), flush=True)


def main():
    read_env_file(HERE / ".env")
    args = arguments()
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    Car(args).run()


if __name__ == "__main__":
    main()
