#!/usr/bin/env bash
# 必须保持 LF：shebang 末尾的 \r 会让 Linux 找不到 /usr/bin/env。
# Linux counterpart of start.bat.
#
#   ./start.sh          WebUI with the default (headless/pipe) transport
#   ./start.sh real     attach to a running QQ through the native pipe path
#   ./start.sh mock     synthetic runtime (no QQ)
#   ./start.sh signature pure-protocol signature transport (no QQ client needed)
#   ./start.sh --check  verify uv / node / Python dependencies and exit
set -u

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT" || exit 1

MODE=""
case "${1:-}" in
  real|pipe) MODE="--pipe" ;;
  mock) MODE="--mock" ;;
  signature) MODE="--signature" ;;
esac

say() { printf '[QSICK] %s\n' "$*"; }
die() { printf '[QSICK] %s\n' "$*" >&2; exit 1; }

command -v uv >/dev/null 2>&1 || die "uv was not found. Install it with: curl -LsSf https://astral.sh/uv/install.sh | sh"

if [ "${1:-}" = "--check" ]; then
  say "uv:"
  uv --version || die "uv is not runnable"
  say "node:"
  if command -v node >/dev/null 2>&1; then
    node --version
  else
    say "  not installed - the headless client needs Node.js 18+"
  fi
  say "python deps:"
  if uv run python -c "import fastapi, uvicorn, jinja2; print('   ok')"; then
    :
  else
    say "dependencies missing, running uv sync..."
    uv sync || die "dependency install failed"
  fi
  say "linux helpers:"
  command -v Xvfb >/dev/null 2>&1 && say "  Xvfb: $(command -v Xvfb)" || say "  Xvfb: not found (required when DISPLAY is empty)"
  command -v ffmpeg >/dev/null 2>&1 && say "  ffmpeg: $(command -v ffmpeg)" || say "  ffmpeg: not found (voice conversion falls back to silk input)"
  exit 0
fi

if [ ! -x ".venv/bin/python" ]; then
  say "first run: installing Python dependencies..."
  uv sync || die "dependency install failed"
fi

if [ "$MODE" = "--pipe" ]; then
  say "real mode: start QQ first and make sure offsets.json has a verified entry."
  say "an unverified Linux build is rejected by the inithook guard."
fi

PORT="${QSICK_WEBUI_PORT:-5754}"
URL="http://127.0.0.1:${PORT}/"
if command -v curl >/dev/null 2>&1; then
  BODY="$(curl -fsS --max-time 2 "$URL" 2>/dev/null || true)"
  if printf '%s' "$BODY" | grep -qi 'QSICK'; then
    say "QSICK is already running on port ${PORT}."
    command -v xdg-open >/dev/null 2>&1 && xdg-open "$URL" >/dev/null 2>&1 || true
    exit 0
  fi
  if printf '%s' "$BODY" | grep -q .; then
    say "port ${PORT} is occupied by another application (SnowLuma?)."
    say "close it, or set a different WebUI port, for example:"
    say "  export QSICK_WEBUI_PORT=5098"
    say "  export QSICK_ONEBOT_PORT=3001"
    say "  ./start.sh"
    exit 1
  fi
fi

say "starting..."
say "WebUI:  ${URL}"
say "OneBot: http://127.0.0.1:3000/"
say "press Ctrl+C to stop."
if command -v xdg-open >/dev/null 2>&1; then
  ( sleep 3; xdg-open "$URL" >/dev/null 2>&1 || true ) &
fi

uv run qsick $MODE
CODE=$?
say "exited with code ${CODE}."
if [ -t 0 ]; then
  read -r -p "Press Enter to close..." _
fi
exit "$CODE"
