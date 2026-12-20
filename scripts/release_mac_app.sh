#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_BUNDLE="${APP_BUNDLE:-/Applications/CelStudio.app/Contents/Resources/celstudio}"
GIT_MIRROR="${GIT_MIRROR:-/Users/ianropke/dev/celstudio}"
PY_BIN="${PY_BIN:-$ROOT/.venv/bin/python}"
if [ ! -x "$PY_BIN" ]; then
  PY_BIN="$(command -v python3)"
fi

echo "==> [1/4] Checking Apple Silicon native helpers (bin/*)"
if [ "$(uname -s)" = "Darwin" ] && command -v swiftc >/dev/null 2>&1; then
  mkdir -p "$ROOT/bin"
  if [ ! -x "$ROOT/bin/vision_segment" ] || [ "$ROOT/scripts/vision_segment.swift" -nt "$ROOT/bin/vision_segment" ]; then
    echo "    Compiling scripts/vision_segment.swift -> bin/vision_segment"
    swiftc -O "$ROOT/scripts/vision_segment.swift" -o "$ROOT/bin/vision_segment" \
      -framework Vision -framework CoreImage -framework AppKit
  fi
  if [ ! -x "$ROOT/bin/depth_anything" ] || [ "$ROOT/scripts/depth_anything.swift" -nt "$ROOT/bin/depth_anything" ]; then
    echo "    Compiling scripts/depth_anything.swift -> bin/depth_anything"
    swiftc -O "$ROOT/scripts/depth_anything.swift" -o "$ROOT/bin/depth_anything" \
      -framework CoreML -framework Vision -framework CoreImage -framework AppKit
  fi
  if [ ! -x "$ROOT/bin/metal_compositor" ] || [ "$ROOT/scripts/metal_compositor.swift" -nt "$ROOT/bin/metal_compositor" ]; then
    echo "    Compiling scripts/metal_compositor.swift -> bin/metal_compositor"
    swiftc -O "$ROOT/scripts/metal_compositor.swift" -o "$ROOT/bin/metal_compositor" \
      -framework Metal -framework CoreImage -framework AppKit
  fi
  if [ ! -x "$ROOT/bin/image_meta" ] || [ "$ROOT/scripts/image_meta.swift" -nt "$ROOT/bin/image_meta" ]; then
    echo "    Compiling scripts/image_meta.swift -> bin/image_meta"
    swiftc -O "$ROOT/scripts/image_meta.swift" -o "$ROOT/bin/image_meta" \
      -framework ImageIO -framework Foundation
  fi
  echo "    bin/ helpers verified: vision_segment, depth_anything, metal_compositor, image_meta"
fi

if [ "${SKIP_TESTS:-0}" != "1" ]; then
  echo "==> [2/4] Running CelStudio regression test suites (v3–v10.3)"
  cd "$ROOT"
  for suite in \
    tests/test_v3_pipeline.py \
    tests/test_v7_capabilities.py \
    tests/test_v8_animation_engine.py \
    tests/test_v81_mixed_media_and_acting.py \
    tests/test_v82_photo_sketch_fusion.py \
    tests/test_v84_studio_platform.py \
    tests/test_v90_neural_metal_engine.py \
    tests/test_v91_blueprints_and_packaging.py \
    tests/test_v92_studio_fabric.py \
    tests/test_v100_agentic_comics.py \
    tests/test_v101_vector_linkedin_4x5.py \
    tests/test_v102_exponential_transitions.py \
    tests/test_v103_history_and_web_overlays.py \
    tests/test_v104_music_reel_pipeline.py
  do
    if [ -f "$suite" ]; then
      echo "    Running $suite"
      "$PY_BIN" "$suite"
    fi
  done
else
  echo "==> [2/4] SKIP_TESTS=1 set; skipping test execution"
fi

echo "==> [3/4] Syncing runtime + native helpers to CelStudio.app"
if [ -d "$APP_BUNDLE" ]; then
  rsync -a --delete --exclude '__pycache__' --exclude '*.pyc' \
    "$ROOT/engine/" "$APP_BUNDLE/engine/"
  rsync -a --delete "$ROOT/static/" "$APP_BUNDLE/static/"
  rsync -a --delete --exclude '__pycache__' --exclude '*.pyc' \
    "$ROOT/scripts/" "$APP_BUNDLE/scripts/"
  rsync -a --delete --exclude '__pycache__' --exclude '*.pyc' --exclude '*.png' --exclude '*.mp4' \
    "$ROOT/tests/" "$APP_BUNDLE/tests/"
  if [ -d "$ROOT/templates" ]; then
    rsync -a --delete "$ROOT/templates/" "$APP_BUNDLE/templates/"
  fi
  mkdir -p "$APP_BUNDLE/bin"
  for hb in vision_segment depth_anything metal_compositor image_meta; do
    if [ -x "$ROOT/bin/$hb" ]; then
      cp -f "$ROOT/bin/$hb" "$APP_BUNDLE/bin/$hb"
      chmod +x "$APP_BUNDLE/bin/$hb"
    fi
  done
  for f in server.py mcp_server.py README.md .appversion; do
    [ -f "$ROOT/$f" ] && cp -f "$ROOT/$f" "$APP_BUNDLE/$f"
  done
  echo "    Synced -> $APP_BUNDLE"
  if [ "$(uname -s)" = "Darwin" ] && command -v codesign >/dev/null 2>&1; then
    case "$APP_BUNDLE" in
      */Contents/Resources/celstudio)
        APP_ROOT="${APP_BUNDLE%/Contents/Resources/celstudio}"
        if [ -d "$APP_ROOT" ]; then
          codesign --force --deep --sign - "$APP_ROOT"
          codesign --verify --deep --strict "$APP_ROOT"
          echo "    Ad-hoc signed -> $APP_ROOT"
        fi
        ;;
    esac
  fi
else
  echo "    App bundle target not found at $APP_BUNDLE (skipped)"
fi

echo "==> [4/4] Syncing clean source-only tree to Git mirror ($GIT_MIRROR)"
if [ -d "$GIT_MIRROR" ] && [ "$(cd "$GIT_MIRROR" && pwd)" != "$ROOT" ]; then
  rsync -a --delete --exclude '__pycache__' --exclude '*.pyc' \
    "$ROOT/engine/" "$GIT_MIRROR/engine/"
  rsync -a --delete "$ROOT/static/" "$GIT_MIRROR/static/"
  rsync -a --delete --exclude '__pycache__' --exclude '*.pyc' \
    "$ROOT/scripts/" "$GIT_MIRROR/scripts/"
  rsync -a --delete --exclude '__pycache__' --exclude '*.pyc' --exclude '*.png' --exclude '*.mp4' \
    "$ROOT/tests/" "$GIT_MIRROR/tests/"
  if [ -d "$ROOT/templates" ]; then
    rsync -a --delete "$ROOT/templates/" "$GIT_MIRROR/templates/"
  fi
  if [ -d "$ROOT/.github" ]; then
    mkdir -p "$GIT_MIRROR/.github"
    rsync -a --delete "$ROOT/.github/" "$GIT_MIRROR/.github/"
  fi
  rm -rf "$GIT_MIRROR/bin" "$GIT_MIRROR/models" "$GIT_MIRROR/dist"
  if [ -d "$ROOT/packaging" ]; then
    mkdir -p "$GIT_MIRROR/packaging"
    rsync -a "$ROOT/packaging/" "$GIT_MIRROR/packaging/"
  fi
  for f in server.py mcp_server.py README.md .appversion .gitignore; do
    [ -f "$ROOT/$f" ] && cp -f "$ROOT/$f" "$GIT_MIRROR/$f"
  done
  echo "    Synced -> $GIT_MIRROR (source-only, no binaries/models/exports/raw-media)"
else
  echo "    Git mirror target not found at $GIT_MIRROR (skipped)"
fi

echo "RELEASE_SYNC_OK"
