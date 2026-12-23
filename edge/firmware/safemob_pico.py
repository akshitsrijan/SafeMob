# Safemob fast sensor output for the Jetson - Raspberry Pi Pico W (MicroPython)
# Made from TOTAL_HARDWARE.py, which is unchanged. Same wiring. Save it on the Pico as main.py.
# Prints one JSON line 20 times a second instead of a text block once a second, with the highest
# and lowest acceleration in between, so that a short bump is not missed. The Jetson decides what
# is a hazard. The MPU6050 is also looked for on GP4/GP5, where the new PCB has it.
# LiDAR 0x10 (upper, aimed far)  : finds the hazard first
# LiDAR 0x20 (lower, aimed near) : measures its height or depth
# MPU6050                        : acceleration, gyro, speed when GPS is lost
# Foxeer M10Q GPS                : position and speed
# LiDARs:  Red -> VBUS | Black -> GND | White -> GP2 (SDA) | Green -> GP3 (SCL)
# MPU6050: VCC -> 3V3  | GND -> GND   | SDA -> GP2         | SCL -> GP3
# GPS:     TX -> GP9   | RX -> GP8    | GND -> GND         | VCC -> as before
from machine import Pin, SoftI2C, UART
import gc
import json
import struct
import time

PERIOD_MS = 10           # 10 = 100 readings/s. Use 20 if you see "no reply"
SEND_MS = 50             # one line to the Jetson this often

GPS_BAUDS = (115200, 38400, 9600, 57600, 230400, 19200, 4800)
GET_CM = b"\x5A\x05\x00\x01\x60"

bus = SoftI2C(sda=Pin(2, Pin.IN, Pin.PULL_UP),
              scl=Pin(3, Pin.IN, Pin.PULL_UP),
              freq=100000, timeout=50000)


imu_bus = SoftI2C(sda=Pin(4, Pin.IN, Pin.PULL_UP),
                  scl=Pin(5, Pin.IN, Pin.PULL_UP),
                  freq=100000, timeout=50000)


class Lidar:
    def __init__(self, addr):
        self.addr = addr
        self.cm = None           # latest distance
        self.status = "no reply"

    def request(self):
        try:
            bus.writeto(self.addr, GET_CM)
        except OSError:
            pass

    def read(self):
        """Fetch the reading asked for in the previous cycle, then ask again."""
        self.cm = None
        self.status = "no reply"
        try:
            d = bus.readfrom(self.addr, 9)
            if d[0] == 0x59 and d[1] == 0x59 and (sum(d[:8]) & 0xFF) == d[8]:
                cm = d[2] | d[3] << 8
                strength = d[4] | d[5] << 8
                if strength < 100 or strength == 65535 or cm == 0 or cm > 1200:
                    self.status = "no echo"
                else:
                    self.cm = cm
                    self.status = "ok"
        except OSError:
            pass
        self.request()


class Imu:
    """MPU6050: acc in m/s2 (includes gravity), gyro in deg/s with the resting offset removed."""

    def __init__(self):
        self.ok = False
        self.bus = bus
        self.addr = 0
        self.misses = 0
        self.tried = time.ticks_ms()
        self.acc = self.gyro = None
        self.bias = [0.0, 0.0, 0.0]
        self.clear()

    def clear(self):
        self.lo = self.hi = None

    def start(self):
        for i2c in (bus, imu_bus):
            for addr in (0x68, 0x69):
                try:
                    i2c.writeto_mem(addr, 0x6B, b"\x01")    # wake up
                    i2c.writeto_mem(addr, 0x1A, b"\x03")    # 44 Hz low-pass filter
                    i2c.writeto_mem(addr, 0x1B, b"\x08")    # gyro  +-500 deg/s
                    i2c.writeto_mem(addr, 0x1C, b"\x08")    # accel +-4 g
                    self.bus = i2c
                    self.addr = addr
                    self.ok = True
                    self.misses = 0
                    return
                except OSError:
                    pass

    def read(self):
        if not self.ok:
            if time.ticks_diff(time.ticks_ms(), self.tried) > 500:
                self.tried = time.ticks_ms()     # look for it again
                self.start()
            return
        try:
            v = struct.unpack(">7h", self.bus.readfrom_mem(self.addr, 0x3B, 14))
        except OSError:
            self.misses += 1
            if self.misses >= 5:             # one bad reading is not a lost sensor
                self.ok = False
            return
        self.misses = 0
        if v[0] == v[1] == v[2] == 0:        # it reset itself and is asleep
            self.ok = False
            return
        a = [v[i] * 9.80665 / 8192 for i in (0, 1, 2)]
        self.acc = a
        self.gyro = [v[i + 4] / 65.5 - self.bias[i] for i in (0, 1, 2)]
        self.lo = a if self.lo is None else [min(p, q) for p, q in zip(self.lo, a)]
        self.hi = a if self.hi is None else [max(p, q) for p, q in zip(self.hi, a)]


class Gps:
    """Foxeer M10Q on UART1. Never blocks, and never stores more than ~600 bytes."""

    def __init__(self):
        self.uart = None
        self.baud = 0
        self.buf = b""
        self.last = {}               # when each kind of sentence was last used
        self.view = {}               # satellites in view, per system
        self.used = 0
        self.raw = None              # position as the GPS wrote it: the Pico's own numbers are
                                     # too coarse and would move it by up to a metre
        self.speed = None            # km/h. None until the GPS gives one
        self.course = None           # degrees from north. The GPS leaves it empty when slow
        self.hdop = None
        self.moved = time.ticks_ms()
        self.fix = False
        self.heard = self.fixed = time.ticks_ms()

    def find(self):
        """Try each baud rate until valid GPS sentences arrive."""
        for baud in GPS_BAUDS:
            uart = UART(1, baudrate=baud, tx=Pin(8), rx=Pin(9), rxbuf=4096, timeout=0)
            time.sleep_ms(50)
            uart.read()                          # drop anything stale
            data = b""
            for _ in range(150):
                if uart.any():
                    lines = (data + uart.read(512)).split(b"\n")
                    data = lines.pop()[-120:]
                    for line in lines:
                        if self.fields(line):
                            self.uart = uart
                            self.baud = baud
                            self.heard = time.ticks_ms()
                            return True
                time.sleep_ms(10)
            uart.deinit()
        return False

    def fields(self, line):
        """Return the fields if the checksum is right, otherwise None."""
        line = line.strip()
        if not line.startswith(b"$") or len(line) < 9 or line[-3:-2] != b"*":
            return None
        calc = 0
        for b in line[1:-3]:
            calc ^= b
        try:
            if calc != int(line[-2:], 16):
                return None
            return line[1:-3].decode().split(",")
        except ValueError:
            return None

    def due(self, key, now, ms):
        """True if this kind of sentence was not used in the last ms."""
        if key in self.last and time.ticks_diff(now, self.last[key]) < ms:
            return False
        self.last[key] = now
        return True

    def read(self, now):
        if self.uart is None:
            return
        if self.fix and time.ticks_diff(now, self.fixed) > 3000:
            self.fix = False                     # position is too old to trust
        if not self.uart.any():
            return
        lines = (self.buf + self.uart.read(512)).split(b"\n")
        self.buf = lines.pop()[-120:]            # unfinished sentence, kept short
        for line in lines:
            kind = line[3:6]
            if kind == b"GSV":                   # only part 1, once a second
                if line[9:10] == b"1" and self.due(line[:3], now, 1000):
                    self.use(kind, line, now)
            elif kind in (b"GGA", b"RMC") and self.due(kind, now, 200):
                self.use(kind, line, now)

    def use(self, kind, line, now):
        f = self.fields(line)
        if not f:
            self.last.pop(kind, None)            # damaged, take the next one
            return
        self.heard = now
        try:
            if kind == b"GSV":
                self.view[f[0]] = int(f[3] or 0)
            elif kind == b"GGA":
                self.fix = f[6] not in ("", "0") and f[2] != "" and f[4] != ""
                self.used = int(f[7] or 0)
                if self.fix:
                    self.raw = f[2:6]
                    self.hdop = float(f[8]) if f[8] else None
                    self.fixed = now
            elif f[2] == "A" and f[7]:           # RMC with a valid speed
                self.speed = float(f[7]) * 1.852
                self.course = float(f[8]) if f[8] else None
                self.moved = now
        except (ValueError, IndexError):
            pass


gps = Gps()
imu = Imu()
far = Lidar(0x10)
near = Lidar(0x20)


def start_up():
    print("Starting, keep the device still...")
    gps.find()
    imu.start()
    total, n = [0.0, 0.0, 0.0], 0
    for _ in range(150):
        far.read()
        near.read()
        imu.read()
        gps.read(time.ticks_ms())
        if imu.ok and imu.gyro:
            total = [total[i] + imu.gyro[i] for i in (0, 1, 2)]
            n += 1
        time.sleep_ms(PERIOD_MS)
    # Only trust the resting offset if it looks like one. A turning car must not become "zero".
    if n and max([abs(x / n) for x in total]) < 5:
        imu.bias = [x / n for x in total]
    imu.clear()
    print("Ready.")


def rounded(v, digits):
    return None if v is None else [round(x, digits) for x in v]


def line(now):
    """Anything not measured is null, never 0."""
    heard = gps.uart is not None and time.ticks_diff(now, gps.heard) < 3000
    moving = heard and gps.speed is not None and time.ticks_diff(now, gps.moved) < 1500
    out = {
        "far": far.cm, "far_st": far.status, "near": near.cm, "near_st": near.status,
        "a": rounded(imu.acc, 3) if imu.ok else None,
        "g": rounded(imu.gyro, 2) if imu.ok else None,
        "a_lo": rounded(imu.lo, 3) if imu.ok else None,
        "a_hi": rounded(imu.hi, 3) if imu.ok else None,
        "gps": {
            "ok": heard,
            "raw": gps.raw if gps.fix else None,
            "age": time.ticks_diff(now, gps.fixed) if gps.fix else None,
            "hdop": gps.hdop if gps.fix else None,
            "sats": gps.used,
            "kmh": round(gps.speed, 2) if moving else None,
            "course": gps.course if moving else None,
        },
    }
    imu.clear()
    return json.dumps(out)


def main():
    start_up()
    tick = sent = time.ticks_ms()
    lines = 0
    while True:
        now = time.ticks_ms()
        far.read()
        near.read()
        imu.read()
        gps.read(now)
        if time.ticks_diff(now, sent) >= SEND_MS:
            sent = now
            print(line(now))
            lines += 1
            if lines % 20 == 0:
                gc.collect()             # free memory once a second
        tick = time.ticks_add(tick, PERIOD_MS)
        rest = time.ticks_diff(tick, time.ticks_ms())
        if rest > 0:
            time.sleep_ms(rest)
        else:
            tick = time.ticks_ms()       # running late, do not try to catch up


main()
