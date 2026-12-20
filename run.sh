#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"

SF="$(which stockfish 2>/dev/null || true)"
if [[ -z "$SF" && -x /opt/homebrew/bin/stockfish ]]; then SF=/opt/homebrew/bin/stockfish; fi
if [[ -z "$SF" && -x /usr/local/bin/stockfish ]]; then SF=/usr/local/bin/stockfish; fi
if [[ -z "$SF" ]]; then
  if command -v brew >/dev/null 2>&1; then
    brew install stockfish || true
    SF="$(which stockfish 2>/dev/null || true)"
  fi
fi
if [[ -z "$SF" ]]; then
  command -v git >/dev/null && command -v make >/dev/null || { echo "Install Homebrew or git and make to install Stockfish." >&2; exit 1; }
  git clone --depth 1 https://github.com/official-stockfish/stockfish.git /tmp/stockfish-build
  ARCH=x86-64-modern
  [[ "$(uname -m)" == arm64 ]] && ARCH=apple-silicon
  make -C /tmp/stockfish-build -j"$(sysctl -n hw.ncpu 2>/dev/null || echo 4)" build "ARCH=$ARCH"
  SF="$(find /tmp/stockfish-build -type f -name stockfish -perm -111 | head -1)"
fi
export STOCKFISH_BIN="$SF"
[[ -d .venv ]] || python3 -m venv .venv
.venv/bin/python -m pip install --quiet --upgrade pip
.venv/bin/python -m pip install --quiet fastapi uvicorn python-chess
echo "Starting local chess analyzer with $SF"
open http://127.0.0.1:8765
exec .venv/bin/uvicorn server:app --host 127.0.0.1 --port 8765
