#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"

VENV_DIR=".venv"
STAMP="$VENV_DIR/.deps_v3"

echo "=============================================="
echo "  CelStudio — Lokalt 2D-tegnefilmsværksted"
echo "=============================================="

if ! command -v python3 >/dev/null 2>&1; then
  echo "❌ python3 blev ikke fundet. Installér Python 3 (fx: brew install python)."
  read -r -p "Tryk Enter for at lukke..."
  exit 1
fi

if [ ! -d "$VENV_DIR" ]; then
  echo "→ Opretter lokalt Python-miljø ($VENV_DIR) så macOS system-Python ikke berøres..."
  if command -v uv >/dev/null 2>&1; then
    uv venv "$VENV_DIR"
  else
    python3 -m venv "$VENV_DIR"
  fi
fi

if [ ! -f "$STAMP" ]; then
  echo "→ Installerer billedmotor (pillow + numpy) i $VENV_DIR..."
  if command -v uv >/dev/null 2>&1; then
    uv pip install --python "$VENV_DIR/bin/python" --quiet pillow numpy
  else
    "$VENV_DIR/bin/python" -m pip install --upgrade --quiet pip
    "$VENV_DIR/bin/python" -m pip install --quiet pillow numpy
  fi
  touch "$STAMP"
  echo "✓ Miljø klar!"
fi

echo "→ Starter CelStudio på http://localhost:8765 ..."
(sleep 1.2 && open "http://localhost:8765") &
exec "$VENV_DIR/bin/python" server.py
