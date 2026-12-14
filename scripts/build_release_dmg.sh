#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RAW_VER="${1:-v$(cat "$ROOT/.appversion" 2>/dev/null || echo '9.1.0')}"
CLEAN_VER="${RAW_VER#v}"
case "$CLEAN_VER" in
  *.*.*) ;;
  *.*) CLEAN_VER="${CLEAN_VER}.0" ;;
  *) CLEAN_VER="${CLEAN_VER}.0.0" ;;
esac
TAG_VER="v${CLEAN_VER}"

DIST_DIR="$ROOT/dist"
DMG_OUT="$DIST_DIR/CelStudio-${TAG_VER}-macOS.dmg"
ZIP_OUT="$DIST_DIR/CelStudio-${TAG_VER}-Installer.zip"
PY_BIN="${PY_BIN:-$ROOT/.venv/bin/python}"
[ -x "$PY_BIN" ] || PY_BIN="$(command -v python3)"

if [ "$(uname -s)" != "Darwin" ]; then
  echo "build_release_dmg.sh requires macOS (Darwin)." >&2
  exit 1
fi

echo "==> [1/5] Compiling Apple Silicon native Swift helpers"
mkdir -p "$ROOT/bin"
swiftc -O "$ROOT/scripts/vision_segment.swift" -o "$ROOT/bin/vision_segment" \
  -framework Vision -framework CoreImage -framework AppKit
swiftc -O "$ROOT/scripts/depth_anything.swift" -o "$ROOT/bin/depth_anything" \
  -framework CoreML -framework Vision -framework CoreImage -framework AppKit
swiftc -O "$ROOT/scripts/metal_compositor.swift" -o "$ROOT/bin/metal_compositor" \
  -framework Metal -framework CoreImage -framework AppKit
swiftc -O "$ROOT/scripts/image_meta.swift" -o "$ROOT/bin/image_meta" \
  -framework ImageIO -framework Foundation
chmod +x "$ROOT/bin/"{vision_segment,depth_anything,metal_compositor,image_meta}

if [ "${SKIP_TESTS:-0}" != "1" ]; then
  echo "==> [2/5] Running all 8 regression test suites"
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
    tests/test_v92_studio_fabric.py
  do
    [ -f "$suite" ] && "$PY_BIN" "$suite"
  done
else
  echo "==> [2/5] SKIP_TESTS=1; skipping test suite execution"
fi

echo "==> [3/5] Staging clean distributable CelStudio.app ($TAG_VER)"
STAGE_TMP="$(mktemp -d /tmp/celstudio_dmg_stage.XXXXXX)"
MNT_DIR=""
cleanup() {
  if [ -n "$MNT_DIR" ] && [ -d "$MNT_DIR" ]; then
    hdiutil detach "$MNT_DIR" -quiet || hdiutil detach -force "$MNT_DIR" -quiet || true
  fi
  rm -rf "$STAGE_TMP"
}
trap cleanup EXIT

DMG_ROOT="$STAGE_TMP/dmg_root"
APP_DIR="$DMG_ROOT/CelStudio.app"
APP_RES="$APP_DIR/Contents/Resources"
CEL_RES="$APP_RES/celstudio"

mkdir -p "$APP_DIR/Contents/MacOS" "$CEL_RES/bin" "$CEL_RES/library" "$CEL_RES/scenes" "$CEL_RES/films"

# App icon
ICON_SRC=""
for cand in \
  "$ROOT/packaging/CelStudio.icns" \
  "/Users/ianropke/dev/celstudio/packaging/CelStudio.icns" \
  "/Users/ianropke/Downloads/CelStudio 3/CelStudio.app/Contents/Resources/CelStudio.icns"
do
  if [ -f "$cand" ]; then
    ICON_SRC="$cand"
    break
  fi
done
if [ -n "$ICON_SRC" ]; then
  cp -f "$ICON_SRC" "$APP_RES/CelStudio.icns"
fi

# Info.plist
cat > "$APP_DIR/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleName</key><string>CelStudio</string>
<key>CFBundleDisplayName</key><string>CelStudio</string>
<key>CFBundleIdentifier</key><string>dk.celstudio.app</string>
<key>CFBundleVersion</key><string>${CLEAN_VER}</string>
<key>CFBundleShortVersionString</key><string>${CLEAN_VER}</string>
<key>CFBundleExecutable</key><string>CelStudio</string>
<key>CFBundleIconFile</key><string>CelStudio</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>LSMinimumSystemVersion</key><string>12.0</string>
<key>NSHighResolutionCapable</key><true/>
<key>LSApplicationCategoryType</key><string>public.app-category.graphics-design</string>
</dict></plist>
EOF

# App launcher (preserves library/, scenes/, films/, models/, .venv, frames_rife)
cat > "$APP_DIR/Contents/MacOS/CelStudio" <<'EOF'
#!/bin/bash
APP_RES="$(cd "$(dirname "$0")/../Resources" && pwd)"
HOME_DIR="$HOME/CelStudio"
LOG="$HOME/Library/Logs/CelStudio.log"
PORT="${CELSTUDIO_PORT:-8765}"
VERSION="$(cat "$APP_RES/celstudio/.appversion" 2>/dev/null || echo 0)"
mkdir -p "$HOME_DIR" "$(dirname "$LOG")"

dialog() { osascript -e "display dialog \"$1\" buttons {\"OK\"} default button 1 with icon caution with title \"CelStudio\"" >/dev/null 2>&1; }
notify() { osascript -e "display notification \"$1\" with title \"CelStudio\"" >/dev/null 2>&1; }

if curl -s -o /dev/null "http://127.0.0.1:$PORT/api/system"; then
  open "http://localhost:$PORT"; exit 0
fi

PY=""
for c in /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3; do
  [ -x "$c" ] && "$c" -c "import sys,venv;sys.exit(0 if sys.version_info>=(3,9) else 1)" 2>/dev/null && { PY="$c"; break; }
done
if [ -z "$PY" ]; then
  dialog "Python 3 mangler. Installér Apple Command Line Tools eller 'brew install python' og start CelStudio igen."
  /usr/bin/python3 --version >/dev/null 2>&1
  exit 1
fi

INSTALLED="$(cat "$HOME_DIR/.appversion" 2>/dev/null || echo 0)"
NEWEST="$(printf '%s\n%s\n' "$INSTALLED" "$VERSION" | sort -V | tail -1)"
if { [ "$INSTALLED" != "$VERSION" ] && [ "$NEWEST" = "$VERSION" ]; } || [ ! -f "$HOME_DIR/server.py" ]; then
  notify "Opdaterer CelStudio…"
  rsync -a --exclude 'library/' --exclude 'scenes/' --exclude 'films/' --exclude 'models/' --exclude '.venv' --exclude 'frames_rife' --exclude 'exports/' --exclude 'dist/' "$APP_RES/celstudio/" "$HOME_DIR/"
  for d in library scenes films models; do [ -d "$HOME_DIR/$d" ] || mkdir -p "$HOME_DIR/$d"; done
fi

if [ ! -f "$HOME_DIR/.venv/.deps_v6" ]; then
  notify "Første opstart: installerer billedmotor (ca. 1 min)…"
  { "$PY" -m venv "$HOME_DIR/.venv" && "$HOME_DIR/.venv/bin/python" -m pip install --quiet --upgrade pip \
    && "$HOME_DIR/.venv/bin/python" -m pip install --quiet pillow numpy && touch "$HOME_DIR/.venv/.deps_v6"; } >>"$LOG" 2>&1
  if [ ! -f "$HOME_DIR/.venv/.deps_v6" ]; then
    dialog "Kunne ikke installere billedmotoren. Se log: ~/Library/Logs/CelStudio.log"
    exit 1
  fi
fi

cd "$HOME_DIR"
"$HOME_DIR/.venv/bin/python" server.py >>"$LOG" 2>&1 &
SRV=$!
trap 'kill $SRV 2>/dev/null; exit 0' TERM INT HUP
for i in $(seq 1 40); do curl -s -o /dev/null "http://127.0.0.1:$PORT/api/system" && break; sleep 0.25; done
open "http://localhost:$PORT"
wait $SRV
EOF
chmod +x "$APP_DIR/Contents/MacOS/CelStudio"

# Clean source runtime + compiled native helpers (zero personal photos, MP4s or weights)
rsync -a --delete --exclude '__pycache__' --exclude '*.pyc' "$ROOT/engine/" "$CEL_RES/engine/"
rsync -a --delete "$ROOT/static/" "$CEL_RES/static/"
rsync -a --delete --exclude '__pycache__' --exclude '*.pyc' "$ROOT/scripts/" "$CEL_RES/scripts/"
rsync -a --delete --exclude '__pycache__' --exclude '*.pyc' --exclude '*.png' --exclude '*.mp4' "$ROOT/tests/" "$CEL_RES/tests/"
for hb in vision_segment depth_anything metal_compositor image_meta; do
  cp -f "$ROOT/bin/$hb" "$CEL_RES/bin/$hb"
  chmod +x "$CEL_RES/bin/$hb"
done
for f in server.py mcp_server.py README.md .appversion install-rife-mac.command; do
  [ -f "$ROOT/$f" ] && cp -f "$ROOT/$f" "$CEL_RES/$f"
done

codesign --force --deep -s - "$APP_DIR" >/dev/null 2>&1 || true

# DMG Finder layout + convenience installer & README
ln -s /Applications "$DMG_ROOT/Applications"
cat > "$DMG_ROOT/LÆS MIG.txt" <<EOF
CelStudio ${TAG_VER} — Mac Studio Edition (Metal GPU + Neural Depth + Local Whisper)

Installation:
1. Træk CelStudio.app over på Applications-genvejen (eller dobbeltklik på Installér CelStudio.command).
2. Første gang fra uverificeret udvikler: Højreklik -> Åbn -> Åbn.
3. Åbn CelStudio fra Programmer. Browseren åbner automatisk (Cmd+Q lukker serveren).

Valgfri lokale AI-vægte (0 kr. runtime, CoreML Depth Anything V2 + Whisper base):
  ~/CelStudio/scripts/install_v9_models.sh

Valgfri MP4/lyd + lokal Whisper:
  brew install ffmpeg whisper-cpp

Dine projekter gemmes i ~/CelStudio (library, scenes, films, models) og overskrives aldrig ved opdateringer.
EOF

cat > "$DMG_ROOT/Installér CelStudio.command" <<'EOF'
#!/bin/bash
cd "$(dirname "$0")"
DEST="/Applications/CelStudio.app"
if [ ! -d "CelStudio.app" ]; then echo "Kan ikke finde CelStudio.app"; exit 1; fi
pkill -f "CelStudio.app/Contents/MacOS/CelStudio" 2>/dev/null || true
rm -rf "$DEST" 2>/dev/null || sudo rm -rf "$DEST"
cp -R "CelStudio.app" "/Applications/" 2>/dev/null || sudo cp -R "CelStudio.app" "/Applications/"
xattr -dr com.apple.quarantine "$DEST" 2>/dev/null || true
codesign --force --deep -s - "$DEST" >/dev/null 2>&1 || true
echo "✓ CelStudio installeret i /Applications/CelStudio.app"
open "$DEST"
EOF
chmod +x "$DMG_ROOT/Installér CelStudio.command"

echo "==> [4/5] Building compressed .dmg, UTF-8 .zip & SHA256SUMS"
mkdir -p "$DIST_DIR"
rm -f "$DMG_OUT" "$ZIP_OUT"
hdiutil create -volname "CelStudio ${TAG_VER}" -srcfolder "$DMG_ROOT" -ov -format UDZO "$DMG_OUT" >/dev/null
(cd "$DMG_ROOT" && zip -r -y -q "$ZIP_OUT" CelStudio.app "LÆS MIG.txt" "Installér CelStudio.command")
(cd "$DIST_DIR" && shasum -a 256 "$(basename "$DMG_OUT")" "$(basename "$ZIP_OUT")" > SHA256SUMS.txt)

echo "==> [5/5] Mounting & self-verifying $DMG_OUT"
MNT_DIR="$(hdiutil attach -nobrowse -readonly "$DMG_OUT" | awk -F'\t' '/\/Volumes\//{print $NF; exit}')"
if [ -z "$MNT_DIR" ] || [ ! -x "$MNT_DIR/CelStudio.app/Contents/MacOS/CelStudio" ]; then
  echo "DMG mount verification failed!" >&2
  exit 1
fi
for req in \
  "$MNT_DIR/CelStudio.app/Contents/Resources/celstudio/.appversion" \
  "$MNT_DIR/CelStudio.app/Contents/Resources/celstudio/engine/blueprints.py" \
  "$MNT_DIR/CelStudio.app/Contents/Resources/celstudio/bin/vision_segment" \
  "$MNT_DIR/CelStudio.app/Contents/Resources/celstudio/bin/depth_anything" \
  "$MNT_DIR/CelStudio.app/Contents/Resources/celstudio/bin/metal_compositor" \
  "$MNT_DIR/CelStudio.app/Contents/Resources/celstudio/bin/image_meta"
do
  [ -e "$req" ] || { echo "Missing inside mounted DMG: $req" >&2; exit 1; }
done
[ -L "$MNT_DIR/Applications" ] || { echo "Missing Applications symlink in DMG" >&2; exit 1; }

hdiutil detach "$MNT_DIR" -quiet
MNT_DIR=""

echo "DMG_RELEASE_OK: $DMG_OUT ($(stat -f%z "$DMG_OUT") bytes) + $ZIP_OUT ($(stat -f%z "$ZIP_OUT") bytes)"
