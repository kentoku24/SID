#!/bin/bash
# ./run.sh [start|stop|restart|restart-pc|logs|status]
set -e
cd "$(dirname "$(readlink -f "$0")")"
[ -f .env ] && . ./.env
PORT=${SID_PORT:-8620}
IP=$(tailscale ip -4 | head -1)
NAME=$(hostname)
FQDN=$(tailscale status --json | python3 -c 'import json,sys;print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))')

# The virtual PC. No published ports: SID talks to it over a Unix socket in data/pcsock.
# A running one is left alone (it may hold unsaved work); `./run.sh restart-pc` recreates it.
start_pc() {
  [ "$(docker inspect -f '{{.State.Running}}' sid-pc 2>/dev/null)" = true ] && return
  docker rm -f sid-pc >/dev/null 2>&1 || true
  docker run -d --name sid-pc --restart unless-stopped --init --user $(id -u):$(id -g) --shm-size 2g \
    --cpus "${SID_PC_CPUS:-16}" --memory "${SID_PC_MEMORY:-32g}" --security-opt no-new-privileges -e TZ=Asia/Tokyo \
    -v "$PWD/pchome":/home/sid -v "$PWD/data/pcsock":/run/sid sid-pc:latest >/dev/null
}

start() {
  docker image inspect sid:latest >/dev/null 2>&1 || docker build -t sid:latest docker
  [ -x sdk/emulator/emulator ] && [ -d avd/sid.avd ] || docker run --rm --user $(id -u):$(id -g) -v "$PWD":/app sid:latest /app/docker/setup-sdk.sh
  docker image inspect sid-pc:latest >/dev/null 2>&1 || docker build -t sid-pc:latest desktop
  mkdir -p pchome data/pcsock
  start_pc
  docker rm -f sid >/dev/null 2>&1 || true
  # Only the web port is published, and only on the tailnet address.
  docker run -d --name sid --restart unless-stopped --init --stop-timeout 40 \
    --user $(id -u):$(id -g) --group-add $(stat -c %g /dev/kvm) --device /dev/kvm --shm-size 2g \
    --add-host host.docker.internal:host-gateway -v "$PWD":/app -p "$IP:$PORT:$PORT" \
    -e SID_PORT=$PORT -e SID_LLM_KEY="$SID_LLM_KEY" -e SID_COMPACT_TOKENS="${SID_COMPACT_TOKENS:-65536}" \
    -e SID_LLM_URL="${SID_LLM_URL:-http://host.docker.internal:8101/v1}" \
    -e SID_MODEL="${SID_MODEL:-deepseek-v4.1-flash}" \
    -e SID_ALLOWED_HOSTS="$IP:$PORT,$NAME:$PORT,$FQDN:$PORT" \
    sid:latest /app/docker/entrypoint.sh >/dev/null
  echo "SID: http://$NAME:$PORT/  (http://$IP:$PORT/)"
}

case "${1:-start}" in
  start) start ;;
  stop) docker rm -f sid sid-pc ;;
  restart-pc) docker rm -f sid-pc >/dev/null 2>&1 || true; mkdir -p pchome data/pcsock; start_pc ;;
  restart) docker stop sid >/dev/null 2>&1 || true; start ;;
  logs) docker logs -f --tail 100 sid ;;
  status) docker ps -a --filter name=^sid$; curl -s -m 5 "http://$IP:$PORT/state"; echo ;;
  *) echo "usage: $0 [start|stop|restart|restart-pc|logs|status]"; exit 2 ;;
esac
