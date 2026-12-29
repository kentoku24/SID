#!/bin/bash
# ./run.sh [start|stop|restart|restart-pc|logs|status]
set -e
if command -v realpath >/dev/null 2>&1; then
  SCRIPT=$(realpath "$0")
elif command -v perl >/dev/null 2>&1; then
  SCRIPT=$(perl -MCwd=abs_path -e 'print abs_path(shift)' "$0")
else
  SCRIPT=$0
fi
cd "$(dirname "$SCRIPT")"
[ -f .env ] && . ./.env
PORT=${SID_PORT:-8620}
IP=$(tailscale ip -4 | head -1)
NAME=$(hostname)
FQDN=$(tailscale whois "$IP" 2>/dev/null | sed -n 's/^[[:space:]]*Name:[[:space:]]*//p' | head -1)
FQDN=${FQDN%.}
IS_MAC=$([ "$(uname)" = Darwin ] && echo 1 || echo "")
PCD_PORT=${SID_PCD_PORT:-8765}
case $(uname -m) in
  arm64|aarch64) PC_ARCH=arm64 ;;
  *) PC_ARCH=amd64 ;;
esac
PC_PLATFORM=${SID_PC_PLATFORM:-linux/$PC_ARCH}

ensure_pc_image() {
  docker build --platform "$PC_PLATFORM" -t sid-pc:latest desktop
}

# The virtual PC. On Linux SID talks to it over a Unix socket in data/pcsock. On macOS a Unix socket cannot
# cross the Docker Desktop VM boundary, so the daemon listens on a loopback-only TCP port instead.
# A running one is left alone (it may hold unsaved work); `./run.sh restart-pc` recreates it.
start_pc() {
  [ "$(docker inspect -f '{{.State.Running}}' sid-pc 2>/dev/null)" = true ] && return
  docker rm -f sid-pc >/dev/null 2>&1 || true
  if [ -n "${SID_PC_CPUS:-}" ]; then
    pc_cpus=$SID_PC_CPUS
  else
    available_cpus=$(docker info -f '{{.NCPU}}' 2>/dev/null || echo 16)
    pc_cpus=$(( available_cpus < 16 ? available_cpus : 16 ))
  fi
  if [ -n "${SID_PC_MEMORY:-}" ]; then
    pc_memory=$SID_PC_MEMORY
  else
    available_memory=$(docker info -f '{{.MemTotal}}' 2>/dev/null || echo 34359738368)
    pc_memory=$(( available_memory < 34359738368 ? available_memory : 34359738368 ))
  fi
  args=(run -d --name sid-pc --restart unless-stopped --init --user "$(id -u):$(id -g)" --shm-size 2g
    --platform "$PC_PLATFORM" --cpus "$pc_cpus" --memory "$pc_memory" --security-opt no-new-privileges
    -e TZ=Asia/Tokyo -v "$PWD/pchome":/home/sid -v "$PWD/data/pcsock":/run/sid)
  if [ "$IS_MAC" ]; then
    args+=(-e SID_PCD_PORT="$PCD_PORT" -e SID_PCD_TOKEN="$(mac_pc_token)" -p "127.0.0.1:$PCD_PORT:$PCD_PORT")
  fi
  docker "${args[@]}" sid-pc:latest >/dev/null
}

mac_android_home() {
  if [ -n "${SID_ANDROID_HOME:-}" ]; then
    echo "$SID_ANDROID_HOME"
    return
  fi
  for d in /opt/homebrew/share/android-commandlinetools /usr/local/share/android-commandlinetools "$HOME/Library/Android/sdk"; do
    if [ -x "$d/emulator/emulator" ] || [ -x "$d/cmdline-tools/latest/bin/sdkmanager" ]; then
      echo "$d"
      return
    fi
  done
  echo "$PWD/sdk"
}

mac_setup() {
  ANDROID_HOME=$(mac_android_home)
  export ANDROID_HOME
  export ANDROID_SDK_ROOT=$ANDROID_HOME
  export ANDROID_AVD_HOME=$PWD/avd
  if [ ! -x "$ANDROID_HOME/emulator/emulator" ] || [ ! -d "$ANDROID_AVD_HOME/sid.avd" ]; then
    SID_ROOT=$PWD bash docker/setup-sdk.sh
  fi
  if [ ! -x .venv/bin/python ]; then
    if command -v uv >/dev/null 2>&1; then
      uv venv --python "${SID_PYTHON:-3.13}" .venv
    else
      "${SID_PYTHON:-python3}" -m venv .venv
    fi
  fi
  if ! .venv/bin/python -c 'import aiohttp, grpc, PIL, grpc_tools' >/dev/null 2>&1; then
    if command -v uv >/dev/null 2>&1; then
      uv pip install --python .venv/bin/python -r requirements.txt
    else
      .venv/bin/python -m pip install -r requirements.txt
    fi
  fi
  mkdir -p data/proto
  .venv/bin/python -m grpc_tools.protoc -I "$ANDROID_HOME/emulator/lib" --python_out=data/proto --grpc_python_out=data/proto emulator_controller.proto
}

process_stamp() {
  LC_ALL=C TZ=UTC0 ps -p "$1" -o lstart= 2>/dev/null | LC_ALL=C awk '{$1=$1; print}'
}

write_pid_file() {
  file=$1
  pid=$2
  stamp=$(process_stamp "$pid")
  [ -n "$stamp" ] || return 1
  printf '%s\n' "$pid" > "$file"
  printf '%s\n' "$stamp" > "$file.start"
}

pid_matches() {
  [ -f "$1" ] && [ -f "$1.start" ] || return 1
  pid=$(cat "$1" 2>/dev/null) || return 1
  stamp=$(cat "$1.start" 2>/dev/null) || return 1
  [ -n "$pid" ] && [ -n "$stamp" ] || return 1
  kill -0 "$pid" 2>/dev/null || return 1
  [ "$stamp" = "$(process_stamp "$pid")" ] || return 1
  cmd=$(ps -p "$pid" -o command= 2>/dev/null) || return 1
  case $cmd in
    *"$2"*) return 0 ;;
  esac
  return 1
}

server_alive() {
  pid_matches data/server.pid "sid/server.py"
}

emulator_alive() {
  pid_matches data/emulator.pid "qemu-system" && pid_matches data/emulator.pid "-avd sid"
}

stop_pid_file() {
  file=$1
  check=$2
  [ -f "$file" ] || return
  pid=$(cat "$file" 2>/dev/null || true)
  if [ -n "$pid" ] && "$check"; then
    for _ in $(seq 1 50); do
      "$check" || break
      sleep 0.1
    done
    "$check" && kill -9 "$pid" 2>/dev/null || true
  fi
  rm -f "$file" "$file.start"
}

mac_pc_token() {
  token_file=data/pcd.token
  token=""
  if [ "$(docker inspect -f '{{.State.Running}}' sid-pc 2>/dev/null)" = true ]; then
    token=$(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' sid-pc 2>/dev/null | sed -n 's/^SID_PCD_TOKEN=//p' | head -1)
  fi
  [ -n "$token" ] || [ ! -s "$token_file" ] || token=$(cat "$token_file")
  [ -n "$token" ] || token=$(openssl rand -hex 32)
  if [ "$(cat "$token_file" 2>/dev/null || true)" != "$token" ]; then
    (umask 077; printf '%s\n' "$token" > "$token_file")
  fi
  chmod 600 "$token_file"
  printf '%s\n' "$token"
}

mac_pc_port() {
  port=""
  if [ "$(docker inspect -f '{{.State.Running}}' sid-pc 2>/dev/null)" = true ]; then
    port=$(docker inspect -f '{{range $p, $bindings := .NetworkSettings.Ports}}{{range $bindings}}{{.HostPort}}{{end}}{{end}}' sid-pc 2>/dev/null || true)
  fi
  echo "${port:-$PCD_PORT}"
}

prune_logs() {
  ls -t "data/$1".*.log 2>/dev/null | tail -n +6 | while read -r old; do rm -f "$old"; done
}

mac_emulator_token() {
  emulator_alive || return 1
  discovery="$HOME/Library/Caches/TemporaryItems/avd/running/pid_$(cat data/emulator.pid).ini"
  [ -f "$discovery" ] || return 1
  sed -n 's/^grpc.token=//p' "$discovery"
}

mac_start_emulator() {
  emulator_alive && return
  rm -f data/emulator.pid data/emulator.pid.start "$ANDROID_AVD_HOME/sid.avd"/*.lock
  [ -f data/emulator.log ] && mv data/emulator.log "data/emulator.$(date -r data/emulator.log +%Y%m%d-%H%M%S).log"
  prune_logs emulator
  "$ANDROID_HOME/platform-tools/adb" start-server >/dev/null 2>&1 || true
  nohup "$ANDROID_HOME/emulator/emulator" -avd sid -port 5554 -grpc 8554 -grpc-use-token -no-window -no-audio \
    -no-boot-anim -no-snapshot -no-metrics -gpu "${SID_EMULATOR_GPU:-host}" -feature -Vulkan \
    -timezone Asia/Tokyo -change-locale ja-JP > data/emulator.log 2>&1 &
  pid=$!
  write_pid_file data/emulator.pid "$pid"
  discovery="$HOME/Library/Caches/TemporaryItems/avd/running/pid_$pid.ini"
  for _ in $(seq 1 100); do
    [ -s "$discovery" ] && grep -q '^grpc.token=' "$discovery" && return
    if ! kill -0 "$pid" 2>/dev/null; then
      echo "Android emulator failed to start; last log lines:" >&2
      tail -30 data/emulator.log >&2
      return 1
    fi
    sleep 0.2
  done
  echo "Android emulator did not advertise its gRPC token" >&2
  return 1
}

mac_emulator_target() {
  target=$(sed -n 's/.*Started GRPC server at \([^,]*\),.*/\1/p' data/emulator.log 2>/dev/null | tail -1 || true)
  echo "${target:-localhost:8554}"
}

mac_start_server() {
  server_alive && return
  token=$(mac_emulator_token || true)
  if [ -z "$token" ]; then
    echo "Android emulator gRPC token is not available" >&2
    return 1
  fi
  [ -f data/server.log ] && mv data/server.log "data/server.$(date -r data/server.log +%Y%m%d-%H%M%S).log"
  prune_logs server
  pc_port=$(mac_pc_port)
  SID_PORT="$PORT" SID_BIND_HOST="$IP" SID_LLM_KEY="${SID_LLM_KEY:-}" SID_COMPACT_TOKENS="${SID_COMPACT_TOKENS:-65536}" \
    SID_LLM_URL="${SID_LLM_URL:-http://127.0.0.1:8101/v1}" SID_MODEL="${SID_MODEL:-deepseek-v4.1-flash}" \
    SID_ALLOWED_HOSTS="$IP:$PORT,$NAME:$PORT,$FQDN:$PORT" SID_PC_URL="http://127.0.0.1:$pc_port" \
    SID_PC_TOKEN="$(mac_pc_token)" \
    SID_GRPC_TARGET="${SID_GRPC_TARGET:-$(mac_emulator_target)}" SID_GRPC_TOKEN="$token" GRPC_ENABLE_FORK_SUPPORT=0 \
    PATH="$ANDROID_HOME/platform-tools:$PATH" \
    nohup .venv/bin/python -u sid/server.py > data/server.log 2>&1 &
  pid=$!
  write_pid_file data/server.pid "$pid"
  sleep 1
  if ! kill -0 "$pid" 2>/dev/null; then
    echo "SID server failed to start; last log lines:" >&2
    tail -30 data/server.log >&2
    return 1
  fi
}

start_mac() {
  mkdir -p pchome data/pcsock avd
  mac_setup
  ensure_pc_image
  start_pc
  mac_start_emulator
  mac_start_server
  echo "SID: http://$FQDN:$PORT/  (http://$IP:$PORT/)"
}

stop_mac_processes() {
  if server_alive; then
    kill "$(cat data/server.pid)" 2>/dev/null || true
  fi
  if emulator_alive; then
    "$ANDROID_HOME/platform-tools/adb" -s emulator-5554 emu kill >/dev/null 2>&1 || kill "$(cat data/emulator.pid)" 2>/dev/null || true
  fi
  stop_pid_file data/server.pid server_alive
  stop_pid_file data/emulator.pid emulator_alive
}

start_linux() {
  if [ "$(uname -m)" != x86_64 ]; then
    echo "Linux hosts are supported only on x86_64: Android does not publish a Linux ARM64 emulator" >&2
    exit 1
  fi
  docker image inspect sid:latest >/dev/null 2>&1 || docker build -t sid:latest docker
  [ -x sdk/emulator/emulator ] && [ -d avd/sid.avd ] || docker run --rm --user "$(id -u):$(id -g)" -v "$PWD":/app sid:latest /app/docker/setup-sdk.sh
  ensure_pc_image
  mkdir -p pchome data/pcsock
  start_pc
  docker rm -f sid >/dev/null 2>&1 || true
  # Only the web port is published, and only on the tailnet address.
  docker run -d --name sid --restart unless-stopped --init --stop-timeout 40 \
    --user "$(id -u):$(id -g)" --group-add "$(stat -c %g /dev/kvm)" --device /dev/kvm --shm-size 2g \
    --add-host host.docker.internal:host-gateway -v "$PWD":/app -p "$IP:$PORT:$PORT" \
    -e SID_PORT=$PORT -e SID_LLM_KEY="$SID_LLM_KEY" -e SID_COMPACT_TOKENS="${SID_COMPACT_TOKENS:-65536}" \
    -e SID_LLM_URL="${SID_LLM_URL:-http://host.docker.internal:8101/v1}" \
    -e SID_MODEL="${SID_MODEL:-deepseek-v4.1-flash}" \
    -e SID_ALLOWED_HOSTS="$IP:$PORT,$NAME:$PORT,$FQDN:$PORT" -e GRPC_ENABLE_FORK_SUPPORT=0 \
    sid:latest /app/docker/entrypoint.sh >/dev/null
  echo "SID: http://$NAME:$PORT/  (http://$IP:$PORT/)"
}

start() {
  if [ "$IS_MAC" ]; then start_mac; else start_linux; fi
}

stop() {
  if [ "$IS_MAC" ]; then
    ANDROID_HOME=$(mac_android_home)
    export ANDROID_HOME
    stop_mac_processes
    docker rm -f sid-pc >/dev/null 2>&1 || true
  else
    docker rm -f sid sid-pc
  fi
}

case "${1:-start}" in
  start) start ;;
  stop) stop ;;
  restart-pc)
    ensure_pc_image
    docker rm -f sid-pc >/dev/null 2>&1 || true
    mkdir -p pchome data/pcsock
    start_pc
    if [ "$IS_MAC" ]; then
      ANDROID_HOME=$(mac_android_home)
      export ANDROID_HOME
    fi
    if [ "$IS_MAC" ] && server_alive; then
      kill "$(cat data/server.pid)" 2>/dev/null || true
      stop_pid_file data/server.pid server_alive
      mac_start_server
    fi
    ;;
  restart)
    if [ "$IS_MAC" ]; then
      ANDROID_HOME=$(mac_android_home)
      export ANDROID_HOME
      stop_mac_processes
    else
      docker stop sid >/dev/null 2>&1 || true
    fi
    start
    ;;
  logs)
    if [ "$IS_MAC" ]; then tail -f data/emulator.log data/server.log; else docker logs -f --tail 100 sid; fi
    ;;
  status)
    if [ "$IS_MAC" ]; then
      echo "emulator: $(emulator_alive && echo running || echo stopped)"
      echo "server: $(server_alive && echo running || echo stopped)"
      docker ps -a --filter name=^sid-pc$
    else
      docker ps -a --filter name=^sid$
    fi
    curl -s -m 5 "http://$IP:$PORT/state"; echo
    ;;
  *) echo "usage: $0 [start|stop|restart|restart-pc|logs|status]"; exit 2 ;;
esac
