#!/usr/bin/env bash
set -euo pipefail

ROOT="${CELSTUDIO_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
MODELS_DIR="$ROOT/models"
DEPTH_PKG="$MODELS_DIR/DepthAnythingV2SmallF16.mlpackage"
WHISPER_BIN="$MODELS_DIR/ggml-base.bin"

mkdir -p "$MODELS_DIR" "$DEPTH_PKG/Data/com.apple.CoreML/weights"

echo "==> [1/2] Installing CoreML Depth Anything V2 Small FP16 -> $DEPTH_PKG"
DEPTH_BASE="https://huggingface.co/apple/coreml-depth-anything-v2-small/resolve/main/DepthAnythingV2SmallF16.mlpackage"
for rel in \
  "Manifest.json" \
  "Data/com.apple.CoreML/model.mlmodel" \
  "Data/com.apple.CoreML/weights/weight.bin"
do
  dest="$DEPTH_PKG/$rel"
  if [ -s "$dest" ]; then
    echo "    cached: $rel ($(stat -f%z "$dest") bytes)"
  else
    echo "    downloading: $rel"
    curl -fsSL --http1.1 --retry 4 --retry-all-errors "$DEPTH_BASE/$rel" -o "$dest.part"
    mv "$dest.part" "$dest"
    echo "    saved: $rel ($(stat -f%z "$dest") bytes)"
  fi
done

echo "==> [2/2] Installing Whisper.cpp ggml-base.bin -> $WHISPER_BIN"
if [ -s "$WHISPER_BIN" ]; then
  echo "    cached: ggml-base.bin ($(stat -f%z "$WHISPER_BIN") bytes)"
else
  echo "    downloading: ggml-base.bin"
  curl -fsSL --http1.1 --retry 4 --retry-all-errors "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base.bin" -o "$WHISPER_BIN.part"
  mv "$WHISPER_BIN.part" "$WHISPER_BIN"
  echo "    saved: ggml-base.bin ($(stat -f%z "$WHISPER_BIN") bytes)"
fi

echo "V9_MODELS_OK"
