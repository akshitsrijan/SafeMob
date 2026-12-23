"""Measures YOLO on this machine, and makes a faster TensorRT copy on a Jetson.

    python -m safemob_edge.benchmark --model models/safemob_yolo26m.pt --imgsz 640
    python -m safemob_edge.benchmark --model models/safemob_yolo26m.pt --imgsz 480 --export
"""
import argparse
import platform
import time


def memory():
    """(used, total) memory of the whole machine in MB. On a Jetson the GPU shares it."""
    try:
        rows = {}
        with open("/proc/meminfo") as fh:
            for line in fh:
                name, value = line.split(":")
                rows[name] = int(value.split()[0]) / 1024
        return rows["MemTotal"] - rows["MemAvailable"], rows["MemTotal"]
    except OSError:
        return None


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--model", required=True)
    p.add_argument("--imgsz", type=int, default=640)
    p.add_argument("--seconds", type=float, default=20)
    p.add_argument("--image", help="a road picture. Without one, noise is used, which gives the same speed")
    p.add_argument("--export", action="store_true", help="make a TensorRT FP16 file first, and measure that")
    args = p.parse_args()

    import numpy as np
    import torch
    from ultralytics import YOLO
    before = memory()
    path = args.model
    if args.export:
        path = YOLO(path, task="detect").export(format="engine", half=True, imgsz=args.imgsz)
    model = YOLO(path, task="detect")
    if args.image:
        import cv2
        image = cv2.imread(args.image)
        if image is None:
            raise SystemExit("Cannot read %s" % args.image)
    else:
        image = np.random.RandomState(0).randint(0, 255, (720, 1280, 3), np.uint8)
    for _ in range(3):
        model.predict(image, imgsz=args.imgsz, verbose=False)
    times, end = [], time.perf_counter() + args.seconds
    while time.perf_counter() < end:
        start = time.perf_counter()
        model.predict(image, imgsz=args.imgsz, verbose=False)
        times.append(time.perf_counter() - start)
    times.sort()
    print("\nmodel      %s at %d px" % (path, args.imgsz))
    print("machine    %s, %s" % (platform.machine(), torch.cuda.get_device_name(0) if torch.cuda.is_available()
                                 else "processor only, no GPU"))
    print("speed      %.1f frames per second" % (len(times) / sum(times)))
    print("per frame  %.0f ms typical, %.0f ms slowest 5%%" % (times[len(times) // 2] * 1000,
                                                             times[int(len(times) * .95)] * 1000))
    after = memory()
    if before and after:
        print("memory     %.0f MB used of %.0f MB, %.0f MB more than before" % (after[0], after[1], after[0] - before[0]))


if __name__ == "__main__":
    main()
