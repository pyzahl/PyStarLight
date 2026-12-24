#!/usr/bin/env bash
# Compile the test clock firmware and load it onto the ESP32.
#   ./flash.sh              compile + upload (port: first /dev/ttyUSB* or /dev/ttyACM*)
#   ./flash.sh -c           compile only
#   ./flash.sh -m           compile + upload, then open the serial monitor (115200 baud, Ctrl-C ends)
#   ./flash.sh -p /dev/ttyUSB1 ...   another port
# Needs arduino-cli with the esp32 core (arduino-cli core install esp32:esp32).
set -euo pipefail

FQBN=${FQBN:-esp32:esp32:esp32}
SKETCH="$(cd "$(dirname "$0")" && pwd)/testclock_esp32"
BAUD=115200
PORT="" COMPILE_ONLY=0 MONITOR=0

while getopts "cmp:h" opt; do
  case $opt in
    c) COMPILE_ONLY=1 ;;
    m) MONITOR=1 ;;
    p) PORT=$OPTARG ;;
    *) sed -n '2,7p' "$0"; exit 0 ;;
  esac
done

arduino-cli compile --fqbn "$FQBN" "$SKETCH"
[ "$COMPILE_ONLY" = 1 ] && exit 0

if [ -z "$PORT" ]; then
  PORT=$(ls /dev/ttyUSB* /dev/ttyACM* 2>/dev/null | head -n 1 || true)
  [ -n "$PORT" ] || { echo "no ESP32 found on /dev/ttyUSB* or /dev/ttyACM* (plugged in?)" >&2; exit 1; }
fi
echo "uploading to $PORT"
arduino-cli upload --fqbn "$FQBN" -p "$PORT" "$SKETCH"

if [ "$MONITOR" = 1 ]; then
  arduino-cli monitor -p "$PORT" -c baudrate=$BAUD
fi
