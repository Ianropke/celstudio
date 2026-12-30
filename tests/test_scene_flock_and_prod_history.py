"""Red-green tests for Point 6: CelStudio cross-process fcntl.flock & scene_history in production profile."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import mcp_server
from engine.scene_store import save_scene, scene_json_path


_WORKER_CODE = """
import json, sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
root = Path(sys.argv[2])
sid = sys.argv[3]
wid = sys.argv[4]
n = int(sys.argv[5])
from engine import scene_store
for i in range(n):
    if hasattr(scene_store, "mutate_scene"):
        def _upd(sc, idx=i):
            sc.setdefault("layers", []).append({"id": f"{wid}_{idx}"})
            time.sleep(0.004)
            return sc
        scene_store.mutate_scene(root, sid, _upd, reason=f"{wid}_{i}", record_history=False)
    else:
        _, sc = scene_store.load_scene(root, sid)
        time.sleep(0.004)
        sc.setdefault("layers", []).append({"id": f"{wid}_{i}"})
        scene_store.save_scene(root, sid, sc, reason=f"{wid}_{i}", record_history=False)
"""


def test_cross_process_flock_preserves_all_60_mutations() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        sid = "flock_scene"
        sjson = scene_json_path(root, sid)
        sjson.parent.mkdir(parents=True, exist_ok=True)
        save_scene(
            root,
            sid,
            {"id": sid, "durationMs": 2000, "layers": [], "camera": {}, "fx": {}, "styleMode": "spiderverse"},
            record_history=False,
        )

        p1 = subprocess.Popen([sys.executable, "-c", _WORKER_CODE, str(ROOT), str(root), sid, "p1", "30"])
        p2 = subprocess.Popen([sys.executable, "-c", _WORKER_CODE, str(ROOT), str(root), sid, "p2", "30"])
        rc1 = p1.wait(timeout=30)
        rc2 = p2.wait(timeout=30)
        assert rc1 == 0 and rc2 == 0, f"Workers failed: rc1={rc1}, rc2={rc2}"

        final = json.loads(sjson.read_text(encoding="utf-8"))
        layer_ids = [l["id"] for l in final.get("layers") or []]
        assert len(layer_ids) == 60, f"Lost updates! Expected 60 layers, got {len(layer_ids)} (rev={final.get('revision')})"
        assert len(set(layer_ids)) == 60
        assert final.get("revision") == 61, f"Expected revision 61 (1 init + 60 edits), got {final.get('revision')}"
    print("[PASS] test_cross_process_flock_preserves_all_60_mutations")


def test_production_mcp_profile_exposes_scene_history_and_rollback() -> None:
    old = os.environ.get("STUDIO_MCP_PROFILE")
    os.environ["STUDIO_MCP_PROFILE"] = "production"
    try:
        resp = mcp_server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        tools = resp["result"]["tools"]
        names = [t["name"] for t in tools]
        assert "scene_history" in names, f"scene_history missing from production profile: {names}"
        sh = next(t for t in tools if t["name"] == "scene_history")
        actions = sh["inputSchema"]["properties"]["action"]["enum"]
        assert "list" in actions and "rollback" in actions
    finally:
        if old is None:
            os.environ.pop("STUDIO_MCP_PROFILE", None)
        else:
            os.environ["STUDIO_MCP_PROFILE"] = old
    print("[PASS] test_production_mcp_profile_exposes_scene_history_and_rollback")


if __name__ == "__main__":
    test_cross_process_flock_preserves_all_60_mutations()
    test_production_mcp_profile_exposes_scene_history_and_rollback()
    print("ALL FLOCK & PROD HISTORY TESTS PASSED")
