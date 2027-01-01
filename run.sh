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
COMMAND=${1:-start}
IP=$(tailscale ip -4 2>/dev/null | head -1)
if [ -z "$IP" ] && { [ "$COMMAND" = start ] || [ "$COMMAND" = restart ]; }; then
  echo "Tailscale IPv4 address not found; start tailscaled or sign in first" >&2
  exit 1
fi
NAME=$(hostname)
FQDN=$(tailscale whois "$IP" 2>/dev/null | sed -n 's/^[[:space:]]*Name:[[:space:]]*//p' | head -1)
FQDN=${FQDN%.}
IS_MAC=$([ "$(uname)" = Darwin ] && echo 1 || echo "")

mac_bootstrap() {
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
}

if [ "$IS_MAC" ]; then
  mac_bootstrap
  SID_PORT="$PORT" SID_BIND_HOST="$IP" SID_HOST_NAME="$NAME" SID_HOST_FQDN="$FQDN" \
    SID_LLM_KEY="${SID_LLM_KEY:-}" SID_COMPACT_TOKENS="${SID_COMPACT_TOKENS:-65536}" \
    SID_LLM_URL="${SID_LLM_URL:-http://127.0.0.1:8101/v1}" SID_MODEL="${SID_MODEL:-deepseek-v4.1-flash}" \
    SID_ANDROID_HOME="${SID_ANDROID_HOME:-}" SID_ANDROID_IMAGE="${SID_ANDROID_IMAGE:-}" \
    SID_EMULATOR_GPU="${SID_EMULATOR_GPU:-host}" SID_EMULATOR_PORT="${SID_EMULATOR_PORT:-}" \
    SID_PCD_PORT="${SID_PCD_PORT:-8765}" SID_PC_CPUS="${SID_PC_CPUS:-}" \
    SID_PC_MEMORY="${SID_PC_MEMORY:-}" SID_PC_PLATFORM="${SID_PC_PLATFORM:-}" \
    SID_GRPC_TARGET="${SID_GRPC_TARGET:-}" \
    .venv/bin/python sid/mac_launcher.py "$COMMAND"
  exit
fi

case $(uname -m) in
  arm64|aarch64) PC_ARCH=arm64 ;;
  *) PC_ARCH=amd64 ;;
esac
PC_PLATFORM=${SID_PC_PLATFORM:-linux/$PC_ARCH}

ensure_pc_image() {
  docker build --platform "$PC_PLATFORM" -t sid-pc:latest desktop
}

# The virtual PC. SID talks to it over a Unix socket in data/pcsock.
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
  docker run -d --name sid-pc --restart unless-stopped --init --user "$(id -u):$(id -g)" --shm-size 2g \
    --platform "$PC_PLATFORM" --cpus "$pc_cpus" --memory "$pc_memory" --security-opt no-new-privileges \
    -e TZ=Asia/Tokyo -v "$PWD/pchome":/home/sid -v "$PWD/data/pcsock":/run/sid \
    sid-pc:latest >/dev/null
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

case "$COMMAND" in
  start) start_linux ;;
  stop) docker rm -f sid sid-pc ;;
  restart-pc)
    ensure_pc_image
    docker rm -f sid-pc >/dev/null 2>&1 || true
    mkdir -p pchome data/pcsock
    start_pc
    ;;
  restart)
    docker stop sid >/dev/null 2>&1 || true
    start_linux
    ;;
  logs) docker logs -f --tail 100 sid ;;
  status)
    docker ps -a --filter name=^sid$
    if [ -n "$IP" ]; then
      curl -s -m 5 "http://$IP:$PORT/state"; echo
    fi
    ;;
  *) echo "usage: $0 [start|stop|restart|restart-pc|logs|status]"; exit 2 ;;
esac
