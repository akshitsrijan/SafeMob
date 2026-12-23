"""YOLO. Class names come from the model, never from this code."""
import json
import time
from dataclasses import dataclass
from typing import Tuple


@dataclass(frozen=True)
class Detection:
    name: str
    confidence: float
    box: Tuple[float, float, float, float]      # x1, y1, x2, y2 in pixels


class Yolo:
    def __init__(self, path, thresholds_path=None, imgsz=640, default_threshold=0.5):
        from ultralytics import YOLO
        self._model = YOLO(str(path), task="detect")
        self._imgsz = imgsz
        self._default = default_threshold
        self._limits = {}
        if thresholds_path:
            with open(str(thresholds_path), encoding="utf-8") as fh:
                data = json.load(fh)
            self._default = data["global_threshold"]["conf"]
            self._limits = {k: v["conf"] for k, v in data["per_class"].items()}
        self.names = None
        self.seconds = None                     # of the last frame

    def threshold(self, name):
        return self._limits.get(name, self._default)

    def __call__(self, image):
        start = time.perf_counter()
        lowest = min(list(self._limits.values()) + [self._default])
        result = self._model.predict(image, imgsz=self._imgsz, conf=lowest, verbose=False)[0]
        self.names = result.names
        out = []
        for box, conf, cls in zip(result.boxes.xyxy.tolist(), result.boxes.conf.tolist(),
                                  result.boxes.cls.tolist()):
            name = result.names[int(cls)]
            if conf >= self.threshold(name) and box[2] - box[0] >= 1 and box[3] - box[1] >= 1:
                out.append(Detection(name, float(conf), tuple(box)))
        self.seconds = time.perf_counter() - start
        return out
