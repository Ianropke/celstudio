#!/usr/bin/env bash
# Unified dev -> live sync for CelStudio, CutStudio & /Users/ianropke/Downloads/filmprojket/.agents
# Preserves live media/project/venv/model/cache directories and verifies byte parity + hook sanity.
#
# Usage: scripts/sync_studio.sh [--sync-shared] [--skip-live-tests]
set -euo pipefail

CEL_DEV="${CEL_DEV:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
CUT_DEV="${CUT_DEV:-$HOME/dev/cutstudio}"
CEL_LIVE="${CEL_LIVE:-$HOME/CelStudio}"
CUT_LIVE="${CUT_LIVE:-$HOME/CutStudio}"
FILMPROJKET_AGENTS="${FILMPROJKET_AGENTS:-/Users/ianropke/Downloads/filmprojket/.agents}"
GLOBAL_SKILL_DIR="${GLOBAL_SKILL_DIR:-$HOME/.agents/skills/kreativ-indsparker}"
GLOBAL_AGENT_FILE="${GLOBAL_AGENT_FILE:-$HOME/.gemini/config/agents/kreativ-indsparker.md}"

SYNC_SHARED=0
SKIP_LIVE_TESTS="${SKIP_LIVE_TESTS:-0}"
for arg in "$@"; do
  case "$arg" in
    --sync-shared) SYNC_SHARED=1 ;;
    --skip-live-tests) SKIP_LIVE_TESTS=1 ;;
    *) echo "Ukendt flag: $arg (brug --sync-shared og/eller --skip-live-tests)"; exit 2 ;;
  esac
done

step() { echo "==> $*"; }

SHARED_PY=(studio_fabric.py web_overlay.py direction.py)
SHARED_TPL=(editorial_callout.html location_card.html chapter_card.html)

if [ "$SYNC_SHARED" = 1 ]; then
  step "[0/5] Pushing shared files CelStudio dev -> CutStudio dev"
  for f in "${SHARED_PY[@]}"; do
    cp -f "$CEL_DEV/engine/$f" "$CUT_DEV/cutstudio/$f"
  done
  mkdir -p "$CUT_DEV/cutstudio/templates/overlays"
  for t in "${SHARED_TPL[@]}"; do
    cp -f "$CEL_DEV/templates/overlays/$t" "$CUT_DEV/cutstudio/templates/overlays/$t"
  done
fi

step "[1/5] Checking cmp -s byte parity ($CEL_DEV <-> $CUT_DEV)"
for f in "${SHARED_PY[@]}"; do
  cmp -s "$CEL_DEV/engine/$f" "$CUT_DEV/cutstudio/$f" \
    || { echo "ERROR: $f mismatch between CelStudio and CutStudio"; exit 1; }
  echo "    PARITY_OK: $f"
done
for t in "${SHARED_TPL[@]}"; do
  cmp -s "$CEL_DEV/templates/overlays/$t" "$CUT_DEV/cutstudio/templates/overlays/$t" \
    || { echo "ERROR: templates/overlays/$t mismatch between CelStudio and CutStudio"; exit 1; }
  echo "    PARITY_OK: templates/overlays/$t"
done

step "[2/5] Syncing $CEL_DEV -> $CEL_LIVE (preserving media/films/scenes/.venv/models/bin/caches)"
mkdir -p "$CEL_LIVE"
rsync -a --delete --exclude '__pycache__' --exclude '*.pyc' "$CEL_DEV/engine/" "$CEL_LIVE/engine/"
rsync -a --delete --exclude '__pycache__' --exclude '*.pyc' "$CEL_DEV/scripts/" "$CEL_LIVE/scripts/"
rsync -a --delete "$CEL_DEV/static/" "$CEL_LIVE/static/"
rsync -a --delete "$CEL_DEV/templates/" "$CEL_LIVE/templates/"
rsync -a --delete --exclude '__pycache__' --exclude '*.pyc' --exclude '*.png' --exclude '*.mp4' "$CEL_DEV/tests/" "$CEL_LIVE/tests/"
if [ -d "$CEL_DEV/.agents" ]; then
  rsync -a --delete --exclude '__pycache__' --exclude '*.pyc' "$CEL_DEV/.agents/" "$CEL_LIVE/.agents/"
fi
for f in server.py mcp_server.py README.md .appversion; do
  [ -f "$CEL_DEV/$f" ] && cp -f "$CEL_DEV/$f" "$CEL_LIVE/$f"
done
chmod +x "$CEL_LIVE/mcp_server.py" "$CEL_LIVE/server.py" 2>/dev/null || true
cmp -s "$CEL_DEV/.appversion" "$CEL_LIVE/.appversion" || { echo "ERROR: CelStudio .appversion mismatch"; exit 1; }
for f in "${SHARED_PY[@]}"; do
  cmp -s "$CEL_DEV/engine/$f" "$CEL_LIVE/engine/$f" || { echo "ERROR: CelStudio live $f mismatch"; exit 1; }
done
echo "    CEL_LIVE_OK ($(cat "$CEL_LIVE/.appversion"))"

step "[3/5] Syncing $CUT_DEV -> $CUT_LIVE"
mkdir -p "$CUT_LIVE"
if [ "$SKIP_LIVE_TESTS" != "1" ] && [ -z "$(git -C "$CUT_DEV" status --porcelain)" ] && [ -x "$CUT_DEV/scripts/sync_live.sh" ]; then
  "$CUT_DEV/scripts/sync_live.sh"
else
  rsync -a --delete --exclude '__pycache__' --exclude '*.pyc' "$CUT_DEV/cutstudio/" "$CUT_LIVE/cutstudio/"
  rsync -a --delete --exclude '__pycache__' --exclude '*.pyc' --exclude '*.png' --exclude '*.mp4' "$CUT_DEV/tests/" "$CUT_LIVE/tests/"
  rsync -a --delete --exclude 'pkg' --exclude '__pycache__' --exclude '*.pyc' "$CUT_DEV/packaging/" "$CUT_LIVE/packaging/"
  rsync -a --delete --exclude '__pycache__' --exclude '*.pyc' "$CUT_DEV/scripts/" "$CUT_LIVE/scripts/"
  rsync -a --delete "$CUT_DEV/static/" "$CUT_LIVE/static/"
  cp -f "$CUT_DEV/server.py" "$CUT_DEV/mcp_server.py" "$CUT_DEV/pyproject.toml" "$CUT_LIVE/"
  chmod +x "$CUT_LIVE/server.py" "$CUT_LIVE/mcp_server.py"
  "$CUT_DEV/.venv/bin/python" -c "import sys; sys.path.insert(0,'$CUT_DEV'); import cutstudio; print(cutstudio.__version__)" > "$CUT_LIVE/.appversion"
fi
for f in "${SHARED_PY[@]}"; do
  cmp -s "$CUT_DEV/cutstudio/$f" "$CUT_LIVE/cutstudio/$f" || { echo "ERROR: CutStudio live $f mismatch"; exit 1; }
done
echo "    CUT_LIVE_OK ($(cat "$CUT_LIVE/.appversion"))"

step "[4/5] Copying physical .agents ($CEL_DEV/.agents -> $FILMPROJKET_AGENTS, zero symlinks)"
if [ -L "$FILMPROJKET_AGENTS" ]; then
  rm -f "$FILMPROJKET_AGENTS"
fi
mkdir -p "$FILMPROJKET_AGENTS"
rsync -aL --delete --exclude '__pycache__' --exclude '*.pyc' "$CEL_DEV/.agents/" "$FILMPROJKET_AGENTS/"
test ! -L "$FILMPROJKET_AGENTS"
FOUND_LINK="$(find "$FILMPROJKET_AGENTS" -type l | head -n 1 || true)"
if [ -n "$FOUND_LINK" ]; then
  echo "ERROR: Symlink found in $FILMPROJKET_AGENTS: $FOUND_LINK"
  exit 1
fi
echo "    PHYSICAL_AGENTS_OK (0 symlinks)"

step "[4b/5] Syncing global kreativ-indsparker skill & agent (zero symlinks)"
if [ -L "$GLOBAL_SKILL_DIR" ]; then
  rm -f "$GLOBAL_SKILL_DIR"
fi
mkdir -p "$GLOBAL_SKILL_DIR" "$(dirname "$GLOBAL_AGENT_FILE")"
rsync -aL --delete --exclude '__pycache__' --exclude '*.pyc' "$CEL_DEV/.agents/skills/kreativ-indsparker/" "$GLOBAL_SKILL_DIR/"
cp -f "$CEL_DEV/.agents/agents/kreativ-indsparker.md" "$GLOBAL_AGENT_FILE"
test ! -L "$GLOBAL_SKILL_DIR"
FOUND_GLOBAL_LINK="$(find "$GLOBAL_SKILL_DIR" -type l | head -n 1 || true)"
if [ -n "$FOUND_GLOBAL_LINK" ]; then
  echo "ERROR: Symlink found in $GLOBAL_SKILL_DIR: $FOUND_GLOBAL_LINK"
  exit 1
fi
echo "    GLOBAL_KREATIV_INDSPARKER_OK (0 symlinks)"

step "[5/5] Sanity-checking validate_direction_hook.py from $FILMPROJKET_AGENTS CWD"
(
  cd "$FILMPROJKET_AGENTS"
  PY_HOOK="python3"
  [ -x "$CEL_LIVE/.venv/bin/python" ] && PY_HOOK="$CEL_LIVE/.venv/bin/python"
  "$PY_HOOK" - <<'PYEOF'
import json, subprocess

hook = "./skills/kreativ-indsparker/scripts/validate_direction_hook.py"
valid_doc = {
    "direction_version": "2.0",
    "film_id": "sync_hook_ok",
    "aspect": "9:16",
    "fps": 30,
    "render_profile": "proxy",
    "pacing_mode": "scene_timed",
    "acts": [{"id": "a1"}],
    "events": {"s01": {"act_id": "a1", "duration_sec": 2.0, "source_type": "photo", "layout": {"type": "full"}}},
    "event_order": ["s01"],
}
bad_doc = {
    **valid_doc,
    "events": {"s01": {"act_id": "a1", "duration_sec": 2.0, "global_materials": [{"op": "hologram_warp"}]}},
}

for doc, expected in ((valid_doc, "allow"), (bad_doc, "deny")):
    payload = {"toolCall": {"name": "write_file", "args": {"Path": "/tmp/test_direction.json", "Content": json.dumps(doc)}}}
    p = subprocess.run(["python3", hook], input=json.dumps(payload), text=True, capture_output=True)
    assert p.returncode == 0, f"Hook exited {p.returncode}: {p.stderr}"
    res = json.loads(p.stdout.strip())
    assert res.get("decision") == expected, f"Expected {expected}, got {res}"
print("    HOOK_SANITY_OK (allow + deny, exit 0)")
PYEOF
)

echo "SYNC_STUDIO_OK"
