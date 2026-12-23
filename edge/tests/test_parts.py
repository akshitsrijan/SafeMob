"""Sensor text, the Pico program on fake chips, camera stream, cache, upload and live stream."""
import asyncio
import json
import socket
import struct
import sys
import threading
import time
import types
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
import websockets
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
        if s.broken:
            self.send_response(503)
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
        reply = json.dumps({"results": results}).encode()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(reply)

    def log_message(self, *_):
        pass


@pytest.fixture
def backend():
    server = HTTPServer(("127.0.0.1", 0), Backend)
    server.requests, server.stored, server.broken = [], [], False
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
    uploader = Uploader(cache, url, "secret-token", lambda: {"device_id": "x"})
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
