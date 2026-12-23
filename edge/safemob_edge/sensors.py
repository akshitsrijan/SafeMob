"""Readings from the Pico, over USB serial.

Two formats are understood, and told apart line by line:
  * edge/firmware/safemob_pico.py: one JSON object 20 times a second.
  * TOTAL_HARDWARE.py: a text block once a second. Enough for position, speed
    and distances, too slow for the IMU to confirm a pothole.
"""
import json
import re
import threading
import time
from dataclasses import dataclass
from typing import Optional, Tuple

Vec = Tuple[float, float, float]


@dataclass(frozen=True)
class Reading:
    """One set of readings. None always means "not measured", never zero."""
    t_s: float
    far_m: Optional[float] = None
    near_m: Optional[float] = None
    far_status: str = "unknown"             # ok, no echo, no reply, unknown
    near_status: str = "unknown"
    accel_mps2: Optional[Vec] = None
    gyro_dps: Optional[Vec] = None
    accel_min: Optional[Vec] = None         # extremes since the previous reading
    accel_max: Optional[Vec] = None
    lat: Optional[float] = None
    lon: Optional[float] = None
    fix_age_s: float = 0.0
    hdop: Optional[float] = None
    satellites: Optional[int] = None
    gps_heard: bool = False                 # the module is talking, with or without a fix
    speed_mps: Optional[float] = None
    course_deg: Optional[float] = None


def _vec(value):
    return None if value is None else tuple(float(x) for x in value)


def nmea_degrees(value, hemisphere):
    # type: (str, str) -> float
    """"2837.2822", "N" (degrees and minutes) to decimal degrees."""
    dot = value.index(".")
    degrees = int(value[:dot - 2]) + float(value[dot - 2:]) / 60
    return -degrees if hemisphere in ("S", "W") else degrees


def parse_json(line, now):
    # type: (str, float) -> Optional[Reading]
    try:
        d = json.loads(line)
        if not isinstance(d, dict) or "far" not in d:
            return None

        def metres(name):
            return None if d.get(name) is None else d[name] / 100.0
        gps = d.get("gps") or {}
        raw = gps.get("raw")
        lat, lon = (nmea_degrees(*raw[:2]), nmea_degrees(*raw[2:])) if raw else (None, None)
        return Reading(
            now, metres("far"), metres("near"), d.get("far_st", "unknown"), d.get("near_st", "unknown"),
            _vec(d.get("a")), _vec(d.get("g")), _vec(d.get("a_lo")), _vec(d.get("a_hi")),
            lat, lon, (gps.get("age") or 0) / 1000.0, gps.get("hdop"),
            gps.get("sats"), bool(gps.get("ok")),
            None if gps.get("kmh") is None else gps["kmh"] / 3.6, gps.get("course"))
    except (ValueError, TypeError, KeyError, AttributeError):
        return None


_NUM = r"(-?\d+(?:\.\d+)?)"
_LIDAR = re.compile(r"^LiDAR\s+0x10:\s*(.+?)\s+0x20:\s*(.+?)\s*$")
_XYZ = re.compile(r"X\s*%s\s+Y\s*%s\s+Z\s*%s" % (_NUM, _NUM, _NUM))
_FIX = re.compile(r"^GPS\s+%s, %s\s+alt \S+ m\s+(\d+) sats" % (_NUM, _NUM))
_SPEED = re.compile(r"^Speed\s+%s km/h\s+\((GPS|IMU estimate)\)" % _NUM)


class TextParser:
    """The status block of TOTAL_HARDWARE.py. A Reading comes out when a block is complete."""

    def __init__(self):
        self._block = None

    @staticmethod
    def _lidar(text):
        m = re.match(r"^(\d+) cm$", text)
        return (int(m.group(1)) / 100.0, "ok") if m else (None, text)

    def feed(self, line, now):
        # type: (str, float) -> Optional[Reading]
        line = line.strip()
        done = None
        m = _LIDAR.match(line)
        if m:
            done = self.flush()
            (far, fs), (near, ns) = self._lidar(m.group(1)), self._lidar(m.group(2))
            self._block = dict(t_s=now, far_m=far, near_m=near, far_status=fs, near_status=ns)
        elif self._block is not None:
            xyz = _XYZ.search(line)
            if line.startswith("Accel") and xyz:
                self._block["accel_mps2"] = _vec(xyz.groups())
            elif line.startswith("Gyro") and xyz:
                self._block["gyro_dps"] = _vec(xyz.groups())
            elif line.startswith("GPS"):
                self._block["gps_heard"] = "no data" not in line
                fix = _FIX.match(line)
                if fix:
                    self._block.update(lat=float(fix.group(1)), lon=float(fix.group(2)),
                                       satellites=int(fix.group(3)))
            speed = _SPEED.match(line)
            if speed:       # always the last line of the block
                # The IMU estimate drifts, so it is not passed on as a measured speed.
                if speed.group(2) == "GPS":
                    self._block["speed_mps"] = float(speed.group(1)) / 3.6
                done = self.flush()
        return done

    def flush(self):
        block, self._block = self._block, None
        return Reading(**block) if block else None


class SerialSensors(threading.Thread):
    """Reads the Pico and calls on_reading. Reconnects by itself if the cable is pulled."""

    def __init__(self, port, on_reading, baud=115200):
        super().__init__(name="sensors", daemon=True)
        self._port, self._baud, self._on_reading = port, baud, on_reading
        self.connected = False
        self._stop_now = threading.Event()

    @staticmethod
    def find_port():
        from serial.tools import list_ports
        ports = list(list_ports.comports())
        for p in ports:
            if p.vid == 0x2E8A:             # Raspberry Pi
                return p.device
        return None

    def run(self):
        import serial
        text = TextParser()
        said = None
        while not self._stop_now.is_set():
            port = self.find_port() if self._port == "auto" else self._port
            try:
                if port is None:
                    raise OSError("no Pico found on USB")
                with serial.serial_for_url(port, self._baud, timeout=1) as link:
                    self.connected, said = True, None
                    print("Pico connected on %s" % port, flush=True)
                    while not self._stop_now.is_set():
                        raw = link.readline()
                        if not raw:
                            continue
                        line, now = raw.decode("utf-8", "replace"), time.time()
                        got = parse_json(line, now) if line.startswith("{") else text.feed(line, now)
                        if got:
                            self._on_reading(got)
            except (OSError, serial.SerialException) as e:
                if str(e) != said:
                    said = str(e)
                    print("Pico not available: %s. Trying again." % said, flush=True)
            self.connected = False
            self._stop_now.wait(2)

    def stop(self):
        self._stop_now.set()
