#!/usr/bin/env bash
# Runs the car software on a Jetson, in the Ultralytics container for its JetPack version.
#   edge/jetson.sh              start (Ctrl+C stops it)
#   edge/jetson.sh benchmark    measure YOLO speed and memory
#   edge/jetson.sh export       make the faster TensorRT model, and measure it
set -euo pipefail
cd "$(dirname "$0")/.."
command="${1:-run}"

[ -r /etc/nv_tegra_release ] || { echo "This is not a Jetson."; exit 1; }
case "$(sed -n 's/^# R\([0-9]*\).*/\1/p' /etc/nv_tegra_release | head -1)" in
  32) jetpack=4 ;;   # original Nano
  35) jetpack=5 ;;
  36) jetpack=6 ;;
  *) echo "Unknown JetPack version:"; head -1 /etc/nv_tegra_release; exit 1 ;;
esac
tr -d '\0' < /proc/device-tree/model 2>/dev/null && echo " (JetPack $jetpack)"
command -v docker >/dev/null || { echo "Docker is missing. Install it with: sudo apt install docker.io nvidia-container-runtime"; exit 1; }
docker info >/dev/null 2>&1 || { echo "Docker needs permission. Run this script with sudo."; exit 1; }

echo "Preparing the container. The first time downloads several GB."
docker build -q --build-arg "BASE=ultralytics/ultralytics:latest-jetson-jetpack$jetpack" -t safemob-edge edge >/dev/null

options=(--rm --name safemob-edge --runtime nvidia --network host --ipc host -v "$PWD:/safemob")
[ -t 0 ] && options+=(-it)
size="$(sed -n 's/^IMGSZ=\([0-9]*\).*/\1/p' edge/.env 2>/dev/null || true)"
case "$command" in
  benchmark) exec docker run "${options[@]}" safemob-edge python3 -m safemob_edge.benchmark \
               --model models/safemob_yolo26m.pt --imgsz "${size:-640}" ;;
  export)    exec docker run "${options[@]}" safemob-edge python3 -m safemob_edge.benchmark \
               --model models/safemob_yolo26m.pt --imgsz "${size:-640}" --export ;;
  run) ;;
  *) echo "Use: edge/jetson.sh [run|benchmark|export]"; exit 1 ;;
esac

[ -f edge/.env ] || { echo "Copy edge/.env.example to edge/.env and fill it in first."; exit 1; }
camera="$(sed -n 's/^CAMERA=\([^ #]*\).*/\1/p' edge/.env)"
# The Pico (166) and USB cameras (81) may be plugged in later, so allow the kind of device, not one name.
options+=(-v /dev:/dev --device-cgroup-rule "c 166:* rmw" --device-cgroup-rule "c 81:* rmw")

if [ "$camera" = csi ]; then
  # The container's OpenCV cannot open the CSI camera, so GStreamer on the Jetson hands over JPEG frames.
  # Only this Jetson can connect to the port. The camera program restarts if it stops.
  (
    trap 'kill $! 2>/dev/null; exit' TERM INT
    while true; do
      gst-launch-1.0 -q nvarguscamerasrc ! 'video/x-raw(memory:NVMM),width=1280,height=720,framerate=30/1' \
        ! nvvidconv ! 'video/x-raw(memory:NVMM),format=I420' ! nvjpegenc \
        ! queue leaky=downstream max-size-buffers=2 \
        ! tcpserversink host=127.0.0.1 port=5000 sync=false recover-policy=latest sync-method=latest &
      wait $! || true
      echo "The camera stopped. Starting it again."
      sleep 3
    done
  ) &
  feeder=$!
  trap 'kill $feeder 2>/dev/null || true' EXIT
  options+=(-e CAMERA=tcp://127.0.0.1:5000)
fi
docker run "${options[@]}" safemob-edge
