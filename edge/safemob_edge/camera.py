"""Camera frames with the time they arrived. Always the newest frame, never a growing queue."""
import socket
import threading
import time

import cv2
import numpy as np


def split_jpegs(buffer):
    # type: (bytearray) -> list
    """Takes complete JPEG images off the front of the buffer."""
    out = []
    while True:
        start = buffer.find(b"\xff\xd8")
        if start < 0:
            del buffer[:-1]
            return out
        end = buffer.find(b"\xff\xd9", start + 2)
        if end < 0:
            del buffer[:start]
            return out
        out.append(bytes(buffer[start:end + 2]))
        del buffer[:end + 2]


class Camera(threading.Thread):
    """source: a USB camera number, a video file, or tcp://host:port with a JPEG stream.

    The JPEG stream is how the CSI camera gets into the Jetson container, whose
    OpenCV cannot open it directly. edge/jetson.sh starts that stream.
    """

    def __init__(self, source, width, height):
        super().__init__(name="camera", daemon=True)
        self.source, self.size = str(source), (width, height)
        self.is_file = not self.source.isdigit() and not self.source.startswith("tcp://")
        self.connected = False
        self.finished = False
        self._cond = threading.Condition()
        self._frame = None
        self._seq = 0
        self._stop_now = threading.Event()

    def _publish(self, image, t):
        if (image.shape[1], image.shape[0]) != self.size:
            image = cv2.resize(image, self.size)
        with self._cond:
            self._frame, self._seq = (t, image), self._seq + 1
            self.connected = True
            self._cond.notify_all()

    def latest(self, after, timeout):
        """(sequence, time, image) newer than `after`, or None."""
        with self._cond:
            self._cond.wait_for(lambda: self._seq > after or self.finished, timeout)
            return (self._seq,) + self._frame if self._seq > after else None

    def _read_tcp(self):
        host, port = self.source[6:].rsplit(":", 1)
        with socket.create_connection((host, int(port)), timeout=5) as link:
            buffer = bytearray()
            while not self._stop_now.is_set():
                data = link.recv(65536)
                if not data:
                    raise OSError("camera stream closed")
                buffer += data
                images = split_jpegs(buffer)
                if images:
                    image = cv2.imdecode(np.frombuffer(images[-1], np.uint8), cv2.IMREAD_COLOR)
                    if image is not None:
                        self._publish(image, time.time())
                if len(buffer) > 20000000:
                    raise OSError("camera stream is not JPEG")

    def _read_opencv(self):
        cap = cv2.VideoCapture(int(self.source) if self.source.isdigit() else self.source)
        try:
            if not self.is_file:
                cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.size[0])
                cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.size[1])
            if not cap.isOpened():
                raise OSError("cannot open %s" % self.source)
            step = 1.0 / (cap.get(cv2.CAP_PROP_FPS) or 25.0)
            due = time.time()
            while not self._stop_now.is_set():
                ok, image = cap.read()
                if not ok:
                    if self.is_file:
                        self.finished = True
                        return
                    raise OSError("camera stopped sending frames")
                if self.is_file:            # play at real speed
                    due += step
                    time.sleep(max(0.0, due - time.time()))
                self._publish(image, time.time())
        finally:
            cap.release()

    def run(self):
        said = None
        while not self._stop_now.is_set() and not self.finished:
            try:
                self._read_tcp() if self.source.startswith("tcp://") else self._read_opencv()
                said = None
            except (OSError, ValueError) as e:
                if str(e) != said:
                    said = str(e)
                    print("Camera not available: %s. Trying again." % said, flush=True)
            self.connected = False
            self._stop_now.wait(0 if self.finished else 2)
        with self._cond:
            self._cond.notify_all()

    def stop(self):
        self._stop_now.set()
