#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"

TOOLS_DIR="$(pwd)/tools/rife"
FALLBACK_URL="https://github.com/nihui/rife-ncnn-vulkan/releases/download/20221029/rife-ncnn-vulkan-20221029-macos.zip"

echo "========================================================"
echo "  CelStudio — Lokal RIFE (Metal) 2x/4x Installer (Mac)"
echo "========================================================"
echo ""

mkdir -p "$TOOLS_DIR"
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

# 1. Resolve verified macOS release URL dynamically from GitHub API (fallback to verified 20221029 release)
echo "→ Finder nyeste macOS-udgivelse af nihui/rife-ncnn-vulkan..."
DL_URL="$(curl -fsSL https://api.github.com/repos/nihui/rife-ncnn-vulkan/releases/latest 2>/dev/null \
  | python3 -c 'import sys, json
try:
    d = json.load(sys.stdin)
    for a in d.get("assets", []):
        if "macos" in a.get("name","").lower() and a.get("name","").endswith(".zip"):
            print(a.get("browser_download_url",""))
            break
except Exception:
    pass' || true)"

if [ -z "$DL_URL" ]; then
  DL_URL="$FALLBACK_URL"
  echo "  Bruger verificeret udgivelse: $DL_URL"
else
  echo "  Fundet udgivelse: $DL_URL"
fi

ZIP_FILE="$TMP_DIR/rife-macos.zip"
echo "→ Henter RIFE + modeller (gratis open-source, ca. 35 MB)..."
curl -fL --progress-bar "$DL_URL" -o "$ZIP_FILE"

echo "→ Pakker ud i tools/rife/ ..."
rm -rf "$TOOLS_DIR"
mkdir -p "$TOOLS_DIR"
unzip -q "$ZIP_FILE" -d "$TOOLS_DIR"

# 2. Remove macOS Gatekeeper quarantine & make binary executable
echo "→ Fjerner macOS Gatekeeper-karantæne og sætter eksekveringsret..."
if command -v xattr >/dev/null 2>&1; then
  xattr -dr com.apple.quarantine "$TOOLS_DIR" 2>/dev/null || true
fi

RIFE_BIN="$(find "$TOOLS_DIR" -type f -name "rife-ncnn-vulkan" | head -n 1)"
if [ -z "$RIFE_BIN" ]; then
  echo "❌ FEJL: Kunne ikke finde binæren rife-ncnn-vulkan efter udpakning!"
  read -r -p "Tryk Enter for at lukke..."
  exit 1
fi
chmod +x "$RIFE_BIN"

# 3. Auto-detect all unpacked rife-* model folders (never hardcode one single path)
echo "→ Auto-detekterer installerede RIFE-modeller..."
MODELS_FOUND=()
while IFS= read -r mdir; do
  MODELS_FOUND+=("$mdir")
done < <(find "$TOOLS_DIR" -type f -name "*.param" -exec dirname {} \; | sort -u)

if [ "${#MODELS_FOUND[@]}" -eq 0 ]; then
  echo "❌ FEJL: Ingen rife-* modelmapper (.param/.bin) fundet i $TOOLS_DIR!"
  read -r -p "Tryk Enter for at lukke..."
  exit 1
fi

CHOSEN_MODEL=""
for pref in "rife-v4.6" "rife-anime" "rife-v4" "rife-v3.1" "rife-v2.3"; do
  for m in "${MODELS_FOUND[@]}"; do
    if [[ "$(basename "$m")" == "$pref"* ]]; then
      CHOSEN_MODEL="$m"
      break 2
    fi
  done
done
if [ -z "$CHOSEN_MODEL" ]; then
  CHOSEN_MODEL="${MODELS_FOUND[0]}"
fi

echo "  Binær  : $RIFE_BIN"
echo "  Modeller fundet (${#MODELS_FOUND[@]}):"
for m in "${MODELS_FOUND[@]}"; do
  echo "    - $(basename "$m")"
done
echo "  Valgt standardmodel til smoke-test: $(basename "$CHOSEN_MODEL")"

# 4. Real 2-frame smoke test on Apple Silicon Metal
echo ""
echo "→ Kører smoke-test (genererer 1 rigtig mellemframe på din Mac)..."
PY_BIN="python3"
if [ -x ".venv/bin/python" ]; then
  PY_BIN=".venv/bin/python"
fi

TEST_0="$TMP_DIR/test0.png"
TEST_1="$TMP_DIR/test1.png"
TEST_OUT="$TMP_DIR/test_out.png"

"$PY_BIN" - <<PYEOF
import struct, zlib
def write_png(path, r, g, b):
    w, h = 64, 64
    raw = b''.join(b'\x00' + bytes([r, g, b]) * w for _ in range(h))
    def chunk(tag, data):
        return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xffffffff)
    ihdr = struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0)
    png = b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', ihdr) + chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b'')
    open(path, 'wb').write(png)
write_png("$TEST_0", 40, 80, 140)
write_png("$TEST_1", 180, 120, 60)
PYEOF

if "$RIFE_BIN" -0 "$TEST_0" -1 "$TEST_1" -o "$TEST_OUT" -m "$CHOSEN_MODEL" && [ -s "$TEST_OUT" ]; then
  echo ""
  echo "✅ RIFE smoke-test OK! ($(basename "$CHOSEN_MODEL") kørte fejlfrit på din Mac)"
  echo "   Start/genindlæs CelStudio — du kan nu vælge Smoothness: 2× og 4× i Karakter-studiet!"
else
  echo ""
  echo "❌ RIFE smoke-test FEJLEDE. Tjek fejlbeskeden ovenfor."
  echo "   Tip: Hvis macOS stadig blokerer binæren, gå til Systemindstillinger → Anonymitet og sikkerhed → Tillad alligevel."
  read -r -p "Tryk Enter for at lukke..."
  exit 1
fi

echo ""
read -r -p "Tryk Enter for at lukke..."
