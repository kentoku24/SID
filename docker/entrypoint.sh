#!/bin/bash
set -e
export ANDROID_HOME=/app/sdk ANDROID_AVD_HOME=/app/avd HOME=/app/data
export PATH=$ANDROID_HOME/platform-tools:$ANDROID_HOME/emulator:$PATH
mkdir -p /app/data/proto
python3 -m grpc_tools.protoc -I $ANDROID_HOME/emulator/lib --python_out=/app/data/proto --grpc_python_out=/app/data/proto emulator_controller.proto
rm -f $ANDROID_AVD_HOME/sid.avd/*.lock
# keep the logs of the last runs: after a crash the container restarts by itself
[ -f /app/data/emulator.log ] && mv /app/data/emulator.log "/app/data/emulator.$(date -r /app/data/emulator.log +%Y%m%d-%H%M%S).log"
ls -t /app/data/emulator.*.log 2>/dev/null | tail -n +6 | xargs -r rm -f
adb start-server
emulator -avd sid -port 5554 -grpc 8554 -no-window -no-audio -no-boot-anim -no-snapshot -no-metrics \
  -gpu swangle -feature -Vulkan -timezone Asia/Tokyo -change-locale ja-JP > /app/data/emulator.log 2>&1 &
EMU=$!
python3 -u /app/sid/server.py &
WEB=$!
shutdown() { adb -s emulator-5554 emu kill >/dev/null 2>&1 || true; kill $WEB 2>/dev/null || true; wait $EMU || true; exit ${1:-0}; }
trap shutdown TERM INT
wait -n $EMU $WEB || true
shutdown 1
