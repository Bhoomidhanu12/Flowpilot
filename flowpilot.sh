#!/usr/bin/env bash
# FlowPilot launcher: one command to install, start and open the app.
#
#   ./flowpilot.sh            start (first run installs everything and sets up the administrator)
#   ./flowpilot.sh stop       stop the app
#   ./flowpilot.sh status     is it running? which addresses?
#   ./flowpilot.sh logs       follow the server logs
#   ./flowpilot.sh share      publish it on a public HTTPS address via a Cloudflare Tunnel
#   ./flowpilot.sh unshare    take the public address down (the app keeps running locally)
#
# On a Mac you can also double-click "FlowPilot.command" in Finder.
# Phones and tablets on the same Wi-Fi open the "Network" address shown at start.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"
RUN="$ROOT/.run"
API_PORT="${FLOWPILOT_API_PORT:-8000}"
WEB_PORT="${FLOWPILOT_WEB_PORT:-3000}"
PY="$ROOT/.venv/bin/python"
mkdir -p "$RUN"

say()  { printf '\033[1;36m▸\033[0m %s\n' "$*"; }
ok()   { printf '\033[1;32m✓\033[0m %s\n' "$*"; }
fail() { printf '\033[1;31m✗ %s\033[0m\n' "$*" >&2; exit 1; }

lan_ip() {
  (ipconfig getifaddr en0 2>/dev/null || ipconfig getifaddr en1 2>/dev/null || hostname -I 2>/dev/null | awk '{print $1}') | head -n1
}

running() { [ -f "$RUN/$1.pid" ] && kill -0 "$(cat "$RUN/$1.pid")" 2>/dev/null; }

port_busy() { lsof -nP -iTCP:"$1" -sTCP:LISTEN >/dev/null 2>&1; }

kill_tree() {  # a process and all its children (next start runs a child next-server)
  local pid=$1 child
  for child in $(pgrep -P "$pid" 2>/dev/null); do kill_tree "$child"; done
  kill "$pid" 2>/dev/null || true
}

tunnel_url() { grep -Eo 'https://[a-z0-9-]+\.trycloudflare\.com' "$RUN/tunnel.log" 2>/dev/null | head -n1 || true; }

share() {
  running api && running web || start
  if running tunnel; then ok "Already public at $(tunnel_url)"; return 0; fi
  local cf; cf="$(command -v cloudflared || true)"
  [ -n "$cf" ] || fail "cloudflared is not installed: https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/"
  say "Opening a Cloudflare Tunnel…"
  : >"$RUN/tunnel.log"
  nohup "$cf" tunnel --no-autoupdate --url "http://localhost:$WEB_PORT" >"$RUN/tunnel.log" 2>&1 &
  echo $! >"$RUN/tunnel.pid"
  for _ in $(seq 1 45); do
    local url; url="$(tunnel_url)"
    if [ -n "$url" ] && curl -fs -o /dev/null --max-time 5 "$url/" 2>/dev/null; then
      echo; ok "FlowPilot is public at $url"
      echo "   HTTPS: the scribe microphone and \"Install app\" work on phones too."
      echo "   The address changes each time you share. Take it down with ./flowpilot.sh unshare."
      return 0
    fi
    running tunnel || { tail -15 "$RUN/tunnel.log"; fail "The tunnel stopped (log: .run/tunnel.log)"; }
    sleep 1
  done
  [ -n "$(tunnel_url)" ] && { ok "Tunnel at $(tunnel_url) (still warming up: try it in a minute)"; return 0; }
  fail "No public address after 45 s (log: .run/tunnel.log)"
}

unshare() {
  if running tunnel; then kill_tree "$(cat "$RUN/tunnel.pid")"; ok "Public address taken down"; else say "Not shared"; fi
  rm -f "$RUN/tunnel.pid"
}

stop_app() {
  unshare >/dev/null 2>&1 || true
  local any=0
  for svc in web api; do
    if running "$svc"; then
      kill_tree "$(cat "$RUN/$svc.pid")"
      any=1
    fi
    rm -f "$RUN/$svc.pid"
  done
  for _ in $(seq 1 20); do  # wait until the ports are free again
    port_busy "$API_PORT" || port_busy "$WEB_PORT" || break
    sleep 0.25
  done
  if [ "$any" = 1 ]; then ok "FlowPilot stopped"; else say "FlowPilot was not running"; fi
}

status() {
  if running api && running web; then
    ok "FlowPilot is running"
    echo "   This computer: http://localhost:$WEB_PORT"
    local ip; ip="$(lan_ip)"; [ -n "$ip" ] && echo "   Network:       http://$ip:$WEB_PORT"
    running tunnel && echo "   Public:        $(tunnel_url)"
  else
    say "FlowPilot is not running (start it with ./flowpilot.sh)"
  fi
}

setup() {
  if [ ! -x "$PY" ]; then
    local sys_py
    sys_py="$(command -v python3.11 || command -v python3.12 || command -v python3 || true)"
    [ -n "$sys_py" ] || fail "Python 3.11+ is needed: install it from https://www.python.org/downloads/"
    "$sys_py" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' || fail "Python 3.11+ is needed (found $("$sys_py" -V))"
    say "First run: creating the Python environment (a few minutes)…"
    "$sys_py" -m venv .venv
    "$PY" -m pip install -q --upgrade pip
    "$PY" -m pip install -q -r backend/requirements.txt
    ok "Python environment ready"
  fi
  if [ ! -d frontend/node_modules ]; then
    command -v npm >/dev/null || fail "Node.js 18+ is needed: install it from https://nodejs.org/"
    say "First run: installing the web app (a few minutes)…"
    (cd frontend && npm ci --silent --no-audit --no-fund)
    ok "Web app installed"
  fi
  if [ ! -f .env ]; then
    cp .env.example .env
    ok "Created .env (add LLM keys there later if you have them)"
  fi
  if grep -q '^JWT_SECRET=replace-with-a-long-random-secret' .env; then  # never run on the public placeholder
    local secret; secret="$("$PY" -c 'import secrets; print(secrets.token_urlsafe(48))')"
    sed -i.bak "s|^JWT_SECRET=replace-with-a-long-random-secret|JWT_SECRET=$secret|" .env && rm -f .env.bak
    ok "Generated a private sign-in key in .env"
  fi

  local users
  users="$("$PY" - <<'EOF' 2>/dev/null || echo 0
from sqlalchemy import func, select
from backend.models import Base, User
from backend.services.database import SessionLocal, engine
Base.metadata.create_all(bind=engine)
with SessionLocal() as db:
    print(db.scalar(select(func.count()).select_from(User)))
EOF
)"
  if [ "${users:-0}" = "0" ]; then
    say "First run: set up the hospital administrator account."
    local admin_name admin_email
    read -r -p "  Your name: " admin_name
    while true; do
      read -r -p "  Your email (used to sign in): " admin_email
      case "$admin_email" in *@*.*) break ;; *) echo "  Enter an email address like name@hospital.in" ;; esac
    done
    while [ -z "${ADMIN_PASSWORD:-}" ]; do
      local p1 p2
      read -r -s -p "  Choose a password (12+ characters, not your email name): " p1; echo
      read -r -s -p "  Type it again: " p2; echo
      if [ "$p1" != "$p2" ]; then echo "  The two passwords differ, try again."; elif [ "${#p1}" -lt 12 ]; then echo "  Too short."; else ADMIN_PASSWORD="$p1"; fi
    done
    ADMIN_PASSWORD="$ADMIN_PASSWORD" "$PY" -m backend.scripts.setup_hospital --admin-email "$admin_email" \
      --admin-name "${admin_name:-Hospital Administrator}" || fail "Setup failed (see the message above)"
    LLM_MODE=off "$PY" -m evals.run >/dev/null 2>&1 || true
    ok "Hospital ready. Add your staff in the app: Administration → Add staff."
  fi

  # Production build of the web app, rebuilt only when the source changed.
  local build=frontend/.next/BUILD_ID
  if [ ! -f "$build" ] || [ -n "$(find frontend/app frontend/public frontend/package.json frontend/next.config.mjs -newer "$build" -print -quit 2>/dev/null)" ]; then
    say "Building the web app (about a minute)…"
    (cd frontend && node node_modules/next/dist/bin/next build >"$RUN/build.log" 2>&1) || { tail -30 "$RUN/build.log"; fail "Web app build failed (log: .run/build.log)"; }
    ok "Web app built"
  fi
}

start() {
  if running api && running web; then status; open_browser; exit 0; fi
  stop_app >/dev/null 2>&1 || true
  port_busy "$API_PORT" && fail "Port $API_PORT is in use by another program. Close it, or set FLOWPILOT_API_PORT."
  port_busy "$WEB_PORT" && fail "Port $WEB_PORT is in use by another program. Close it, or set FLOWPILOT_WEB_PORT."
  setup

  say "Starting FlowPilot…"
  nohup "$PY" -m uvicorn backend.api.main:app --host 0.0.0.0 --port "$API_PORT" >"$RUN/api.log" 2>&1 &
  echo $! >"$RUN/api.pid"
  (cd frontend && nohup node node_modules/next/dist/bin/next start -H 0.0.0.0 -p "$WEB_PORT" >"$RUN/web.log" 2>&1 & echo $! >"$RUN/web.pid")

  for _ in $(seq 1 60); do
    if curl -fs "http://localhost:$API_PORT/api/v1/health" >/dev/null 2>&1 && curl -fs -o /dev/null "http://localhost:$WEB_PORT/"; then
      echo
      ok "FlowPilot is running"
      echo "   This computer: http://localhost:$WEB_PORT"
      local ip; ip="$(lan_ip)"
      [ -n "$ip" ] && echo "   Network:       http://$ip:$WEB_PORT   (phones and tablets on the same Wi-Fi)"
      echo "   Sign in with your FlowPilot account. Stop with Ctrl+C or ./flowpilot.sh stop."
      open_browser
      return 0
    fi
    running api || { tail -20 "$RUN/api.log"; fail "The server stopped (log: .run/api.log)"; }
    running web || { tail -20 "$RUN/web.log"; fail "The web app stopped (log: .run/web.log)"; }
    sleep 1
  done
  fail "FlowPilot did not start within 60 s (logs in .run/)"
}

open_browser() {
  [ "${FLOWPILOT_NO_BROWSER:-}" = 1 ] && return 0
  local url="http://localhost:$WEB_PORT"
  if command -v open >/dev/null; then open "$url"; elif command -v xdg-open >/dev/null; then xdg-open "$url" >/dev/null 2>&1 & fi
}

case "${1:-start}" in
  start)
    start
    if [ -t 0 ] && [ "${FLOWPILOT_DETACH:-}" != 1 ]; then
      trap 'echo; stop_app; exit 0' INT TERM
      echo "   (Keep this window open while FlowPilot is in use.)"
      while running api && running web; do sleep 2; done
      stop_app
    fi
    ;;
  stop) stop_app ;;
  status) status ;;
  logs) tail -f "$RUN/api.log" "$RUN/web.log" ;;
  share) share ;;
  unshare) unshare ;;
  *) echo "usage: ./flowpilot.sh [start|stop|status|logs|share|unshare]"; exit 2 ;;
esac
