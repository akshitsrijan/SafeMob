"""A simulated car. It makes up sensor readings and boxes, and everything after that is the real code.

All of it is labelled "mock". Positions are on real roads, the hazards are invented.
"""
import json
import math
import random
from bisect import bisect_right
from pathlib import Path

from hazard_geo.pose import G, east_north_m, offset_latlon, vehicle_to_east_north
from hazard_geo.position import project

from .detector import Detection
from .sensors import Reading

ROADS = Path(__file__).resolve().parents[1] / "demo_route.json"

# metres along the route, class, metres left of the car, width, depth(+)/height(-) in m, confidence
HAZARDS = [
    (150, "pothole", 0.0, 0.9, 0.062, .88), (300, "vehicle", -3.5, 1.8, 0, .92), (383, "speed_bump", 0.0, 3.0, -0.09, .79),
    (480, "pedestrian", -3.4, 0.6, 0, .81), (567, "manhole_cover", 1.2, 0.8, 0, .71), (800, "debris", 0.8, 0.5, 0, .86),
    (870, "animal_large", 0.5, 1.6, 0, .83), (941, "pothole", 0.0, 0.8, 0.034, .77), (1186, "open_manhole", 0.9, 0.8, 0, .91),
    (1336, "waterlogging", 0.2, 2.5, 0, .76), (1465, "pothole", 0.1, 0.7, 0.045, .74),
]
HEIGHTS = {"vehicle": 1.5, "pedestrian": 1.7, "animal_large": 1.4, "debris": 0.3}
AXLE_M = 0.8


class Simulator:
    READING_S = 0.05
    FRAME_S = 0.1

    def __init__(self, cfg, start_s, seed=1):
        self.cfg, self.start = cfg, start_s
        self._random = random.Random(seed)
        self._line, self._at = [], [0.0]
        with open(str(ROADS), encoding="utf-8") as fh:
            self._line = json.load(fh)["line"]
        for a, b in zip(self._line, self._line[1:]):
            self._at.append(self._at[-1] + math.hypot(*east_north_m(a[0], a[1], b[0], b[1])))
        self.length = self._at[-1]
        self._previous_heading = None

    @staticmethod
    def speed(s):
        return 4.5 if 640 < s < 1040 else 8.0

    def place(self, s):
        """Position on the road, with corners rounded so the car turns smoothly."""
        def point(d):
            d = min(max(d, 0.0), self.length - 0.01)
            i = bisect_right(self._at, d) - 1
            a, b = self._line[i], self._line[i + 1]
            k = (d - self._at[i]) / max(self._at[i + 1] - self._at[i], 1e-6)
            return a[0] + (b[0] - a[0]) * k, a[1] + (b[1] - a[1]) * k
        a, b = point(s - 6), point(s + 6)
        east, north = east_north_m(a[0], a[1], b[0], b[1])
        here = point(s)
        return here[0], here[1], math.degrees(math.atan2(east, north)) % 360

    def steps(self):
        """Yields (time, reading or None, detections or None) until the end of the route."""
        s, n = 0.0, 0
        next_frame = 0.0
        while s < self.length - 1:
            t = n * self.READING_S
            v = self.speed(s)
            reading = self._reading(self.start + t, s, v, n)
            frame = None
            if t >= next_frame - 1e-9:
                next_frame += self.FRAME_S
                frame = self._boxes(s)
            yield self.start + t, reading, frame
            s += v * self.READING_S
            n += 1

    def _range(self, mount, s):
        """What the beam measures: the road, or the hazard in it."""
        plain = mount.z_m / math.sin(math.radians(mount.pitch_down_deg))
        x = plain * math.cos(math.radians(mount.pitch_down_deg))
        for at, _, y, width, depth, _ in HAZARDS:
            if depth and abs(at - (s + x)) < 0.5 and abs(y) < width / 2 + 0.05:
                plain *= (mount.z_m + depth) / mount.z_m
        value = plain + self._random.gauss(0, 0.02)
        return round(value, 2) if value <= mount.max_range_m else None

    def _vertical(self, s):
        g = self._random.gauss(0, 0.015)
        for at, _, y, width, depth, _ in HAZARDS:
            d = s + AXLE_M - at
            if depth and abs(y) < width / 2 + 0.3 and 0 <= d < 1.2:
                first = -0.7 if depth > 0 else 0.6
                g += first if d < 0.5 else -first
        return g

    def _reading(self, t, s, v, n):
        lat, lon, heading = self.place(s)
        previous = heading if self._previous_heading is None else self._previous_heading
        left = -((heading - previous + 180) % 360 - 180) / self.READING_S
        self._previous_heading = heading
        up = self._vertical(s)
        mounts = {m.name: m for m in self.cfg.lidars}
        far, near = self._range(mounts["far"], s), self._range(mounts["near"], s)
        gps = {}
        if n % 4 == 0:              # five fixes a second
            east, north = self._random.gauss(0, 0.5), self._random.gauss(0, 0.5)
            la, lo = offset_latlon(lat, lon, east, north)
            gps = dict(lat=la, lon=lo, hdop=0.9, satellites=14, speed_mps=v, course_deg=heading)
        accel = (0.0, 0.0, (1 + up) * G)
        return Reading(t, far, near, "ok" if far else "no echo", "ok" if near else "no echo", accel,
                       (0.0, 0.0, left), accel, accel, gps_heard=True, **gps)

    def _boxes(self, s):
        cam, mount = self.cfg.camera, self.cfg.camera_mount
        out = []
        for at, name, y, width, _, confidence in HAZARDS:
            x = at - s
            if not 3.5 < x < 28:
                continue
            tall = HEIGHTS.get(name)
            if tall:
                corners = [(x, y + width / 2, 0), (x, y - width / 2, 0), (x, y, tall)]
            else:
                corners = [(x, y + width / 2, 0), (x, y - width / 2, 0), (x + 0.8, y, 0)]
            px = [project(cam, mount, c) for c in corners]
            if None in px:
                continue
            x1, x2, bottom, top = px[0][0], px[1][0], px[0][1], px[2][1]
            jitter = [self._random.gauss(0, 1.0) for _ in range(4)]
            box = (max(0.0, x1 + jitter[0]), max(0.0, top + jitter[1]),
                   min(cam.image_width_px - 1.0, x2 + jitter[2]), min(cam.image_height_px - 1.0, bottom + jitter[3]))
            if box[2] - box[0] >= 3 and box[3] - box[1] >= 3:
                far_off = max(0.0, x - 12) * 0.01
                out.append(Detection(name, round(max(0.3, confidence - far_off), 3), box))
        return out

    def picture(self, cv2, np, s_time):
        """A plain drawn road, so the preview shows something without a camera."""
        cam, mount = self.cfg.camera, self.cfg.camera_mount
        image = np.full((cam.image_height_px, cam.image_width_px, 3), (214, 205, 190), np.uint8)
        horizon = int(cam.cy_px - cam.fy_px * math.tan(math.radians(mount.pitch_down_deg)))
        image[horizon:] = (104, 116, 110)

        def quad(x1, x2, y1, y2, colour):
            points = [project(cam, mount, p) for p in ((x1, y1, 0), (x1, y2, 0), (x2, y2, 0), (x2, y1, 0))]
            if None not in points:
                cv2.fillPoly(image, [np.array(points, np.int32)], colour)
        quad(3.0, 300.0, 5.2, -5.2, (82, 82, 82))
        for i in range(24):
            x = i * 6 + 6 - (s_time * 8.0) % 6
            if x > 3:
                quad(x, x + 3, 1.85, 1.7, (230, 230, 230))
        cv2.putText(image, "SIMULATED", (20, 50), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (40, 40, 40), 2)
        return image
