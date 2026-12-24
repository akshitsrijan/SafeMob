"""Sensor text, the Pico program on fake chips, camera stream, cache, upload and live stream."""
import asyncio
import json
import socket
import sqlite3
import struct
import sys
import threading
import time
import types
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
import websockets
from safemob_edge.record import ModelMeter, TrackRecorder
from safemob_edge.sensors import TextParser, nmea_degrees, parse_json
from safemob_edge.store import Cache, Uploader
from safemob_edge.stream import Stream

FIRMWARE = Path(__file__).resolve().parents[1] / "firmware" / "safemob_pico.py"

BLOCK = """
--------------------------------------------------------
LiDAR   0x10: 1187 cm     0x20: no echo
Accel   X   0.12  Y  -0.05  Z   9.79  m/s2
Gyro    X    0.1  Y   -0.2  Z    1.5  deg/s
GPS     28.62137, 77.21896   alt 215.3 m   12 sats
Speed   27.5 km/h  (GPS)
"""


# ---------- sensor text ----------

def feed(text):
    parser = TextParser()
    return [r for r in (parser.feed(line, 5.0) for line in text.splitlines()) if r]


def test_text_from_total_hardware():
    (r,) = feed(BLOCK)
    assert (r.far_m, r.near_m, r.near_status) == (11.87, None, "no echo")
    assert (r.accel_mps2, r.gyro_dps) == ((0.12, -0.05, 9.79), (0.1, -0.2, 1.5))
    assert (r.lat, r.lon, r.satellites) == (28.62137, 77.21896, 12)
    assert r.speed_mps == pytest.approx(27.5 / 3.6) and r.course_deg is None and r.hdop is None


def test_text_without_fix_or_imu():
    text = "LiDAR   0x10: no reply    0x20: 300 cm\nIMU     no reply\nGPS     searching, 4 satellites in view\n"
    (r,) = feed(text + BLOCK)[:1]
    assert r.accel_mps2 is None and r.lat is None and r.speed_mps is None and r.gps_heard
    assert feed("LiDAR   0x10: 5 cm  0x20: 5 cm\nSpeed   9.0 km/h  (IMU estimate)")[0].speed_mps is None


def test_damaged_lines_are_ignored():
    for line in ("{", "{}", "[1]", '{"far": "x"}', '{"far": 1, "gps": 5}', '{"far": 1, "gps": {"raw": ["1"]}}'):
        assert parse_json(line, 0) is None
    assert feed("garbage\n\x00\ufffd\n>> POTHOLE: depth about 5.3 cm") == []


def test_nmea():
    assert nmea_degrees("2837.2822", "N") == pytest.approx(28.62137)
    assert nmea_degrees("07713.1376", "W") == pytest.approx(-77.21896)


# ---------- Pico program on fake chips ----------

def nmea(body):
    check = 0
    for c in body.encode():
        check ^= c
    return ("$%s*%02X\r\n" % (body, check)).encode()


class Stop(Exception):
    pass


def run_firmware(monkeypatch, capsys, seconds=4.0, imu_pin=2, lidars=True):
    clock = {"us": 0}

    class Pin:
        IN = PULL_UP = 0

        def __init__(self, number, *_):
            self.number = number

    class Bus:
        def __init__(self, sda, scl, **_):
            self.sda = sda.number

        def writeto(self, addr, data):
            if self.sda != 2 or not lidars:
                raise OSError

        def readfrom(self, addr, n):
            if self.sda != 2 or not lidars:
                raise OSError
            cm = 1150 if addr == 0x10 else 1040
            d = bytes([0x59, 0x59, cm & 255, cm >> 8, 200, 0, 0, 0])
            return d + bytes([sum(d) & 255])

        def writeto_mem(self, addr, reg, data):
            if self.sda != imu_pin or addr != 0x68:
                raise OSError

        def readfrom_mem(self, addr, reg, n):
            if self.sda != imu_pin:
                raise OSError
            ms = clock["us"] // 1000
            z = 2 * 8192 // 1 if ms % 500 < 10 else 8192        # a 10 ms spike twice a second
            return struct.pack(">7h", 10, 0, z, 0, 0, 0, 131)

    class Uart:
        def __init__(self, *_, baudrate=0, **__):
            self.good, self.sent = baudrate == 38400, 0

        def any(self):
            return self.good and clock["us"] // 200000 > self.sent

        def read(self, *_):
            if not self.any():
                return None
            self.sent = clock["us"] // 200000
            return (nmea("GNGGA,081000.00,2837.2822,N,07713.1376,E,1,12,0.90,215.3,M,,M,,")
                    + nmea("GNRMC,081000.00,A,2837.2822,N,07713.1376,E,14.85,92.5,231226,,,A"))

        def deinit(self):
            pass

    machine = types.ModuleType("machine")
    machine.Pin, machine.SoftI2C, machine.UART = Pin, Bus, Uart
    fake = types.ModuleType("time")

    def sleep_ms(ms):
        clock["us"] += int(ms * 1000)
        if clock["us"] > seconds * 1e6:
            raise Stop
    fake.sleep_ms = sleep_ms
    fake.ticks_ms = lambda: clock["us"] // 1000
    fake.ticks_us = lambda: clock["us"]
    fake.ticks_diff = lambda a, b: a - b
    fake.ticks_add = lambda a, b: a + b
    monkeypatch.setitem(sys.modules, "machine", machine)
    monkeypatch.setitem(sys.modules, "time", fake)
    with pytest.raises(Stop):
        exec(compile(FIRMWARE.read_text(encoding="utf-8"), "safemob_pico.py", "exec"), {"__name__": "__main__"})
    monkeypatch.undo()
    return [x for x in capsys.readouterr().out.splitlines() if x.startswith("{")]


@pytest.mark.parametrize("imu_pin", [2, 4])      # breadboard, new PCB
def test_pico_program_output_is_understood(monkeypatch, capsys, imu_pin):
    lines = run_firmware(monkeypatch, capsys, seconds=6, imu_pin=imu_pin)
    readings = [parse_json(x, 1.0) for x in lines]
    assert len(readings) > 30 and None not in readings
    r = readings[-1]
    assert (r.far_m, r.near_m, r.far_status) == (11.5, 10.4, "ok")
    assert r.lat == pytest.approx(28.62137, abs=1e-7) and r.lon == pytest.approx(77.21896, abs=1e-7)
    assert r.course_deg == 92.5 and r.hdop == 0.9 and r.speed_mps == pytest.approx(14.85 * 1.852 / 3.6, abs=0.01)
    assert r.gyro_dps[2] == pytest.approx(0, abs=0.01)              # the resting offset is removed
    # the short spike is between two lines, so only the extremes can show it
    assert max(x.accel_max[2] for x in readings) > 19 and min(x.accel_min[2] for x in readings) > 9


def test_pico_program_with_unplugged_sensors(monkeypatch, capsys):
    lines = run_firmware(monkeypatch, capsys, seconds=6, imu_pin=99, lidars=False)
    r = parse_json(lines[-1], 1.0)
    assert r.far_m is None and r.far_status == "no reply" and r.accel_mps2 is None and r.lat is not None


# ---------- camera ----------

def test_camera_over_tcp_like_on_the_jetson():
    cv2, np = pytest.importorskip("cv2"), pytest.importorskip("numpy")
    from safemob_edge.camera import Camera
    ok, jpeg = cv2.imencode(".jpg", np.full((720, 1280, 3), 90, np.uint8))
    server = socket.create_server(("127.0.0.1", 0))

    def serve():
        link, _ = server.accept()
        with link:
            data = jpeg.tobytes() * 3
            for i in range(0, len(data), 1000):
                link.sendall(data[i:i + 1000])
            time.sleep(1)
    threading.Thread(target=serve, daemon=True).start()
    camera = Camera("tcp://127.0.0.1:%d" % server.getsockname()[1], 1280, 720)
    camera.start()
    try:
        seq, t, image = camera.latest(0, 5)
        assert image.shape == (720, 1280, 3) and abs(t - time.time()) < 5
    finally:
        camera.stop()
        server.close()


# ---------- cache and upload ----------

class Backend(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        s = self.server
        s.requests.append((self.headers["Authorization"], body))
        s.times.append(time.perf_counter())
        if s.broken:
            self.send_response(503)
            self.end_headers()
            return
        if s.refuses_status and "device_status" in body or \
                s.old and ("track" in body or "model" in body.get("device_status", {})):    # a backend with contract 1.1
            self.send_response(422)
            self.end_headers()
            return
        results = []
        for i, o in enumerate(body["observations"]):
            bad = o.get("bad")
            outcome = "rejected" if bad else "duplicate" if o["observation_id"] in s.stored else "stored"
            if not bad:
                s.stored.append(o["observation_id"])
            results.append({"index": i, "observation_id": o["observation_id"], "outcome": outcome,
                            "hazard_id": None, "reason": "bad" if bad else None})
        answer = {"results": results}
        if "track" in body and not s.ignores_track:
            s.track += body["track"]
            answer["track"] = {"stored": len(body["track"]), "duplicate": 0, "rejected": 0, "reason": None}
        reply = json.dumps(answer).encode()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(reply)

    def log_message(self, *_):
        pass


@pytest.fixture
def backend():
    server = HTTPServer(("127.0.0.1", 0), Backend)
    server.requests, server.stored, server.broken = [], [], False
    server.track, server.old, server.ignores_track = [], False, False
    server.times, server.refuses_status = [], False
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def test_offline_hazards_survive_a_restart_and_upload_once(tmp_path, backend):
    cache = Cache(tmp_path / "c.sqlite")
    for i in range(120):
        cache.add({"observation_id": str(i)})
        cache.add({"observation_id": str(i)})
    url = "http://127.0.0.1:%d" % backend.server_port
    backend.broken = True
    with pytest.raises(OSError):
        Uploader(cache, url, "t", dict).upload_once(False)
    assert cache.backlog() == 120
    cache.close()

    cache = Cache(tmp_path / "c.sqlite")
    backend.broken = False
    uploader = Uploader(cache, url, "secret-token", lambda: {"device_id": "x"}, without_hazards=True)
    while uploader.upload_once(False):
        pass
    assert cache.backlog() == 0 and sorted(backend.stored, key=int) == [str(i) for i in range(120)]
    assert backend.requests[-1][0] == "Bearer secret-token"
    cache.close()


def test_a_rejected_hazard_is_kept_but_not_sent_again(tmp_path, backend):
    cache = Cache(tmp_path / "c.sqlite")
    cache.add({"observation_id": "1", "bad": True})
    cache.add({"observation_id": "2"})
    uploader = Uploader(cache, "http://127.0.0.1:%d" % backend.server_port, "t", dict)
    uploader.upload_once(False)
    assert cache.backlog() == 0 and uploader.upload_once(False) == 0 and backend.stored == ["2"]
    cache.close()


def test_uploader_reconnects_by_itself(tmp_path, backend):
    cache = Cache(tmp_path / "c.sqlite")
    cache.add({"observation_id": "1"})
    backend.broken = True
    uploader = Uploader(cache, "http://127.0.0.1:%d" % backend.server_port, "t", dict)
    uploader.start()
    time.sleep(0.5)
    assert cache.backlog() == 1
    backend.broken = False
    end = time.time() + 10
    while cache.backlog() and time.time() < end:
        time.sleep(0.05)
    uploader.stop()
    uploader.join(5)
    assert cache.backlog() == 0
    cache.close()


# ---------- route and model speed ----------

@pytest.fixture
def cache(tmp_path):
    cache = Cache(tmp_path / "c.sqlite")
    yield cache
    cache.close()


def uploader_for(cache, backend, status=dict, without_hazards=True):
    return Uploader(cache, "http://127.0.0.1:%d" % backend.server_port, "t", status, without_hazards=without_hazards)


def wait_until(check, seconds=10):
    end = time.time() + seconds
    while not check() and time.time() < end:
        time.sleep(0.005)
    assert check()


def test_nothing_is_sent_without_a_hazard(cache, backend):
    cache.add_track({"i": 1})
    cache.add_pass({"i": 1})
    uploader = uploader_for(cache, backend, with_model, without_hazards=False)
    uploader._next_status = 0.0
    assert uploader.upload_once(True) == 0
    uploader.start()
    time.sleep(1.5)
    assert backend.requests == []
    cache.add({"observation_id": "1"})
    uploader.wake()
    wait_until(lambda: not cache.backlog())
    uploader.stop()
    uploader.join(5)
    (_, body), = backend.requests
    assert set(body) == {"observations", "device_status"} and body["device_status"] == with_model()


def test_a_hazard_is_sent_at_once_even_the_first(cache, backend):
    uploader = uploader_for(cache, backend, with_model, without_hazards=False)
    uploader.start()
    time.sleep(0.3)                     # idle, and never connected before
    for i in range(3):
        stored = time.perf_counter()
        cache.add({"observation_id": str(i)})
        uploader.wake()
        wait_until(lambda: len(backend.times) == i + 1)
        assert backend.times[i] - stored < 0.5
        time.sleep(0.2)
    uploader.stop()
    uploader.join(5)


def test_back_off_holds_and_a_hazard_from_that_time_is_not_forgotten(cache, backend):
    backend.broken = True
    uploader = uploader_for(cache, backend, without_hazards=False)
    uploader.start()
    cache.add({"observation_id": "1"})
    uploader.wake()
    wait_until(lambda: uploader._failing)
    asked = len(backend.requests)
    for i in range(2, 12):
        cache.add({"observation_id": str(i)})
        uploader.wake()
        time.sleep(0.05)
    assert len(backend.requests) == asked and cache.backlog() == 11
    backend.broken = False
    wait_until(lambda: not cache.backlog())
    assert sorted(map(int, backend.stored)) == list(range(1, 12))
    uploader.stop()
    uploader.join(5)


def test_the_status_never_holds_up_a_hazard(cache, backend):
    def broken():
        raise RuntimeError("mock")
    cache.add({"observation_id": "1"})
    assert uploader_for(cache, backend, broken, without_hazards=False).upload_once() == 1
    backend.refuses_status = True
    cache.add({"observation_id": "2"})
    assert uploader_for(cache, backend, with_model, without_hazards=False).upload_once() == 1
    assert backend.stored == ["1", "2"] and "device_status" not in backend.requests[-1][1]


def test_backlog_is_what_is_left_after_the_upload(cache, backend):
    for i in range(53):
        cache.add({"observation_id": str(i)})
    uploader = uploader_for(cache, backend, lambda: {"cache_backlog": cache.backlog()}, without_hazards=False)
    while uploader.upload_once():
        pass
    assert [b["device_status"]["cache_backlog"] for _, b in backend.requests] == [3, 0]


def with_model():
    return {"device_id": "x", "model": {"model_version": "mock"}}


def test_route_goes_in_batches_after_the_hazards(cache, backend):
    for i in range(450):
        cache.add_track({"i": i})
    cache.add({"observation_id": "1"})
    uploader = uploader_for(cache, backend)
    uploader.start()
    end = time.time() + 10
    while len(backend.track) < 450 and time.time() < end:
        time.sleep(0.02)
    uploader.stop()
    uploader.join(5)
    bodies = [b for _, b in backend.requests]
    assert bodies[0]["observations"] and "track" not in bodies[0]           # a hazard never waits for the route
    assert [len(b["track"]) for b in bodies if "track" in b] == [200, 200, 50]
    assert all(not b["observations"] for b in bodies if "track" in b)
    assert [p["i"] for p in backend.track] == list(range(450)) and cache.track(1) == (0, [])


def test_an_old_backend_gets_the_hazards_and_the_route_is_kept(cache, backend):
    backend.old = True
    cache.add({"observation_id": "1"})
    cache.add_track({"i": 1})
    uploader = uploader_for(cache, backend, with_model)
    assert uploader.upload_once(True) == 1 and cache.backlog() == 0 and backend.stored == ["1"]
    assert "model" not in backend.requests[-1][1]["device_status"]
    asked = len(backend.requests)
    uploader.upload_once(True)
    assert len(backend.requests) == asked + 1                               # it does not try the new field each time
    assert uploader.upload_track() is False and len(cache.track(5)[1]) == 1
    asked = len(backend.requests)
    uploader.upload_track()
    assert len(backend.requests) == asked
    backend.old = False                                                     # the backend was updated
    uploader.upload_track(at_once=True)
    assert backend.track == [{"i": 1}] and cache.track(5)[1] == []


def test_route_is_kept_when_it_was_not_stored(cache, backend):
    cache.add_track({"i": 1})
    uploader = uploader_for(cache, backend)
    backend.ignores_track = True
    uploader.upload_track()
    backend.broken = True
    uploader.upload_track(at_once=True)
    assert len(cache.track(5)[1]) == 1


def test_trouble_with_the_route_does_not_stop_hazards(cache, backend, monkeypatch):
    def broken(_):
        raise sqlite3.OperationalError("disk I/O error")
    monkeypatch.setattr(cache, "track", broken)
    uploader = uploader_for(cache, backend)
    uploader.start()
    time.sleep(0.3)
    cache.add({"observation_id": "1"})
    end = time.time() + 5
    while cache.backlog() and time.time() < end:
        time.sleep(0.02)
    assert uploader.is_alive() and cache.backlog() == 0
    uploader.stop()
    uploader.join(5)


def test_route_cache_has_a_limit_and_never_drops_hazards(cache, monkeypatch):
    monkeypatch.setattr(Cache, "MAX_TRACK", 100)
    cache.add({"observation_id": "1"})
    for i in range(1000):
        cache.add_track({"i": i})
    _, points = cache.track(5000)
    assert [p["i"] for p in points] == list(range(900, 1000)) and cache.backlog() == 1


def telemetry(lat, method="gps"):
    return {"device_id": "d", "source": "mock", "measured_at": "2026-01-01T00:00:00.000Z", "heading_deg": None,
            "speed_mps": None, "lidar_far_m": None, "lidar_near_m": 3.0, "imu_z_g": None,
            "location": None if lat is None else {"lat": lat, "lon": 0.0, "accuracy_m": 4.0, "method": method}}


def test_when_a_track_point_is_recorded():
    points, metre = [], 1 / 110574
    recorder = TrackRecorder(points.append)
    assert not recorder.add(0, telemetry(None))                             # no position, no point
    assert recorder.add(0, telemetry(0.0))
    assert not recorder.add(0.9, telemetry(50 * metre))                     # at most one a second
    assert not recorder.add(1.0, telemetry(4 * metre))                      # less than 5 m
    assert recorder.add(1.2, telemetry(6 * metre))
    assert not recorder.add(31.0, telemetry(6 * metre))
    assert recorder.add(31.2, telemetry(6 * metre, "dead_reckoning"))       # standing still: every 30 s
    assert recorder.add(5.0, telemetry(6 * metre))                          # the clock was set back
    assert [p["method"] for p in points] == ["gps", "gps", "dead_reckoning", "gps"]
    assert set(points[0]) == {"device_id", "source", "recorded_at", "lat", "lon", "accuracy_m", "method", "heading_deg",
                              "speed_mps", "lidar_far_m", "lidar_near_m", "imu_z_g"}
    assert points[0]["heading_deg"] is None and points[0]["lidar_near_m"] == 3.0


def test_model_meter():
    clock = [100.0]
    meter = ModelMeter("m", lambda: clock[0])
    for i in range(1, 21):
        meter.add(2, i / 1000)
    clock[0] += 4
    assert meter.take() == {"model_version": "m", "window_s": 4.0, "frames": 20, "detections": 40, "fps": 5.0,
                            "inference_ms_avg": 10.5, "inference_ms_p95": 19.0}
    clock[0] += 10
    idle = meter.take()                                                     # no frames: 0 fps is measured, times are not
    assert (idle["frames"], idle["fps"], idle["inference_ms_avg"], idle["inference_ms_p95"]) == (0, 0.0, None, None)
    meter.add(1, None)
    clock[0] += 0.5
    assert meter.take() is None                                             # too short, and nothing is lost
    clock[0] += 0.5
    simulated = meter.take(timed=False)
    assert simulated["frames"] == simulated["detections"] == 1
    assert simulated["fps"] is simulated["inference_ms_avg"] is simulated["inference_ms_p95"] is None


@pytest.fixture
def car(monkeypatch, tmp_path):
    for name in ("APP_TOKEN", "DEVICE_TOKEN"):
        monkeypatch.setenv(name, name + "-123456789")
    monkeypatch.setattr(sys, "argv", ["x", "--cache", str(tmp_path / "car.sqlite"), "--model", "m1.pt"])
    monkeypatch.setattr(ModelMeter, "MIN_WINDOW_S", 0.0)
    from safemob_edge.__main__ import Car, arguments
    car = Car(arguments())
    yield car
    car.cache.close()


def test_status_and_live_health_each_have_their_own_model_window(car):
    assert "model" not in car.status()                                      # the model is not running yet
    car.start_meters()
    car.on_frame(1.0, [], (1280, 720), 0.05)
    status = car.status()["model"]
    assert (status["model_version"], status["frames"], status["inference_ms_avg"]) == ("m1", 1, 50.0)
    assert car.status()["model"]["frames"] == 0
    assert car._with_model(car.health(), 0)["model"]["frames"] == 1


@pytest.mark.parametrize("value,on", [(None, False), ("false", False), ("true", True)])
def test_the_route_is_only_recorded_when_asked_for(monkeypatch, tmp_path, value, on):
    for name in ("APP_TOKEN", "DEVICE_TOKEN"):
        monkeypatch.setenv(name, name + "-123456789")
    monkeypatch.delenv("UPLOAD_WITHOUT_HAZARDS", raising=False)
    if value:
        monkeypatch.setenv("UPLOAD_WITHOUT_HAZARDS", value)
    earlier = Cache(tmp_path / "c.sqlite")                                  # left by a run with the other setting
    earlier.add_track({"i": 1})
    earlier.add_pass({"i": 1})
    earlier.add({"observation_id": "1"})
    earlier.close()
    monkeypatch.setattr(sys, "argv", ["x", "--cache", str(tmp_path / "c.sqlite"), "--backend", "http://127.0.0.1:1"])
    from safemob_edge.__main__ import Car, arguments
    car = Car(arguments())
    assert (car.track is not None) is on and (car.fusion._on_pass is not None) is on
    assert car.uploader._without_hazards is on
    assert (len(car.cache.track(9)[1]), len(car.cache.passes(9)[1]), car.cache.backlog()) == (on, on, 1)
    car.cache.close()


def test_a_simulated_car_reports_no_speeds(car):
    car.args.simulate = True
    car.start_meters()
    car.on_frame(1.0, [], (1280, 720))
    model = car.status()["model"]
    assert model["frames"] == 1 and model["fps"] is model["inference_ms_avg"] is model["inference_ms_p95"] is None


def test_the_report_loop_records_the_route_and_survives_a_full_disk(car, monkeypatch, capsys):
    sent = []
    monkeypatch.setattr(car.stream, "send", lambda kind, data, alert=None: sent.append(kind))
    monkeypatch.setattr(car.fusion, "telemetry", lambda t: telemetry(t % 1))
    car.track = TrackRecorder(car.cache.add_track)
    car.track.AT_MOST_EVERY_S = 0.0

    def full(_):
        raise sqlite3.OperationalError("disk is full")
    thread = threading.Thread(target=car.report_loop, daemon=True)
    thread.start()
    time.sleep(0.7)
    assert car.cache.track(5)[1]
    car.track._on_point = full
    before = len(sent)
    time.sleep(0.7)
    car.stopping.set()
    thread.join(5)
    assert len(sent) > before and capsys.readouterr().out.count("disk is full") == 1


# ---------- live stream ----------

@pytest.fixture
def stream():
    with socket.create_server(("127.0.0.1", 0)) as s:
        port = s.getsockname()[1]
    stream = Stream("127.0.0.1", port, "app-token-1234567")
    stream.start()
    assert stream.ready.wait(5) and stream.error is None
    yield stream, "ws://127.0.0.1:%d" % port
    stream.stop()
    assert not stream.is_alive()


def test_stream_for_browser_and_app(stream):
    server, url = stream

    async def talk():
        from websockets.asyncio.client import connect
        async with connect(url + "/v1/stream", subprotocols=["bearer", "app-token-1234567"]) as browser, \
                connect(url + "/v1/stream", additional_headers={"Authorization": "Bearer app-token-1234567"}) as app:
            assert browser.subprotocol == "bearer"
            await asyncio.sleep(0.2)
            server.send("hazard", {"x": 1}, {"level": "high", "reason": "r"})
            for client in (browser, app):
                message = json.loads(await asyncio.wait_for(client.recv(), 3))
                assert message["type"] == "hazard" and message["alert"]["level"] == "high" and message["sent_at"]
    asyncio.run(talk())


@pytest.mark.parametrize("path,token,status", [("/v1/stream", "wrong", 401), ("/v1/preview", "wrong", 401),
                                               ("/other", "app-token-1234567", 404)])
def test_stream_refuses(stream, path, token, status):
    async def talk():
        from websockets.asyncio.client import connect
        with pytest.raises(websockets.exceptions.InvalidStatus) as e:
            async with connect(stream[1] + path, additional_headers={"Authorization": "Bearer " + token}):
                pass
        assert e.value.response.status_code == status
    asyncio.run(talk())
