#!/usr/bin/env python3
"""Unit & live stdio MCP verification for the local world-grounding MCP server."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

SERVER_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SERVER_DIR))

import server  # noqa: E402
from mcp import ClientSession, StdioServerParameters  # noqa: E402
from mcp.client.stdio import stdio_client  # noqa: E402


def run_unit_tests() -> dict[str, object]:
    results: dict[str, object] = {}

    # 1. Copenhagen summer vs winter solar angle & lighting
    cph_summer = server.get_lighting_and_sky(55.6761, 12.5683, "2026-06-21", "12:00", "clear")
    cph_winter = server.get_lighting_and_sky(55.6761, 12.5683, "2026-12-21", "12:00", "overcast")
    cph_golden = server.get_lighting_and_sky(55.6761, 12.5683, "2026-09-21", "18:45", "clear")
    assert cph_summer["solar_elevation_deg"] > 50.0, cph_summer
    assert 5.0 < cph_winter["solar_elevation_deg"] < 15.0, cph_winter
    assert cph_winter["shadow_length_factor"] > cph_summer["shadow_length_factor"], (cph_winter, cph_summer)
    assert cph_winter["color_temp_kelvin"] >= 6000, cph_winter
    # Also verify pure-Python fallback agrees closely with astral
    import datetime as dt
    tz = dt.timezone(dt.timedelta(hours=2))
    fb_elev, fb_az = server._solar_position_fallback(55.6761, 12.5683, dt.datetime(2026, 6, 21, 12, 0, tzinfo=tz))
    assert abs(fb_elev - cph_summer["solar_elevation_deg"]) < 1.5, (fb_elev, cph_summer)
    assert abs(fb_az - cph_summer["solar_azimuth_deg"]) < 3.0, (fb_az, cph_summer)
    results["cph_summer"] = cph_summer
    results["cph_winter"] = cph_winter
    results["cph_golden"] = cph_golden
    results["fallback_delta_elev_deg"] = round(abs(fb_elev - cph_summer["solar_elevation_deg"]), 3)

    # 2. Beaufort 4 wind cues
    wind4 = server.get_wind_and_motion_cues(4, "urban_transit")
    assert wind4["beaufort_level"] == 4 and wind4["name_da"] == "Jævn vind", wind4
    assert "white" in wind4["cues"]["water"].lower() or "waves" in wind4["cues"]["water"].lower(), wind4
    wind_indoor = server.get_wind_and_motion_cues(6, "indoor_work_home")
    assert "indoor" in wind_indoor["consistency_rule"].lower(), wind_indoor
    results["wind_bft4"] = wind4

    # 3. Materials PBR fuzzy/alias matching (DK + EN)
    wet_da = server.get_material_optical_priors("våd asfalt")
    wet_en = server.get_material_optical_priors("wet asphalt")
    fuzzy_gl = server.get_material_optical_priors("vinduesglas")
    assert wet_da["matched"] and wet_da["material_id"] == "wet_asphalt", wet_da
    assert wet_en["matched"] and wet_en["material_id"] == "wet_asphalt", wet_en
    assert abs(wet_da["ior"] - 1.33) < 0.01, wet_da
    assert fuzzy_gl["matched"], fuzzy_gl
    results["wet_asphalt_da"] = wet_da
    results["wet_asphalt_en"] = wet_en

    # 4. Kinematics bounds (walking 1.2-1.4 m/s + camera pan judder)
    walk = server.get_kinematic_bounds("ganghastighed")
    walk_en = server.get_kinematic_bounds("human walking")
    pan = server.get_kinematic_bounds("kamerapan")
    assert walk_en["matched"] and walk_en["speed_ms"] == [1.2, 1.4], walk_en
    # Ensure DK query resolves too
    walk_fb = server.get_kinematic_bounds("menneskegang")
    assert walk_fb["matched"] and walk_fb["id"] == "human_walk", walk_fb
    assert pan["matched"] and pan["max_deg_per_sec_24fps"] == 12.8, pan
    results["human_walk_en"] = walk_en
    results["walk_fuzzy_dk"] = walk
    results["camera_pan"] = pan

    # 5. Environment checklist + invariants
    env_ok = server.get_environment_checklist("urban_transit", "winter", "blue_hour")
    assert env_ok["matched"] is True, env_ok
    assert len(env_ok["expected_aliveness_signals"]) >= 6, env_ok
    assert len(env_ok["physics_invariants"]) >= 3, env_ok
    assert "straitjacket" in env_ok["baseline_disclaimer"].lower() or "not defects" in env_ok["baseline_disclaimer"].lower()
    results["env_urban_winter_blue"] = {
        "signals_count": len(env_ok["expected_aliveness_signals"]),
        "errors_count": len(env_ok["typical_synthetic_errors"]),
        "invariant_ids": [c["id"] for c in env_ok["physics_invariants"]],
    }
    return results


async def run_stdio_mcp_smoke() -> dict[str, object]:
    params = StdioServerParameters(
        command=sys.executable,
        args=[str(SERVER_DIR / "server.py")],
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            listed = await session.list_tools()
            tool_names = sorted(t.name for t in listed.tools)
            expected = sorted([
                "get_lighting_and_sky",
                "get_wind_and_motion_cues",
                "get_material_optical_priors",
                "get_kinematic_bounds",
                "get_environment_checklist",
            ])
            assert tool_names == expected, (tool_names, expected)

            call_res = await session.call_tool(
                "get_lighting_and_sky",
                {
                    "lat": 55.6761,
                    "lon": 12.5683,
                    "date_iso": "2026-06-21",
                    "time_local": "12:00",
                    "weather": "clear",
                },
            )
            payload_txt = call_res.content[0].text
            payload = json.loads(payload_txt)
            assert payload["calculation_backend"] == "astral", payload
            assert payload["solar_elevation_deg"] > 50.0, payload

            call_wet = await session.call_tool("get_material_optical_priors", {"material": "våd asfalt"})
            wet_payload = json.loads(call_wet.content[0].text)
            assert wet_payload["material_id"] == "wet_asphalt", wet_payload

            return {
                "server_name": init.server_info.name if hasattr(init, "server_info") else "world-grounding",
                "tools": tool_names,
                "stdio_cph_summer_elev_deg": payload["solar_elevation_deg"],
                "stdio_wet_asphalt_ior": wet_payload["ior"],
            }


def main() -> int:
    unit = run_unit_tests()
    stdio = asyncio.run(run_stdio_mcp_smoke())
    print(json.dumps({"ok": True, "unit_summary": {
        "cph_summer_elev": unit["cph_summer"]["solar_elevation_deg"],
        "cph_summer_shadow_factor": unit["cph_summer"]["shadow_length_factor"],
        "cph_winter_elev": unit["cph_winter"]["solar_elevation_deg"],
        "cph_winter_shadow_factor": unit["cph_winter"]["shadow_length_factor"],
        "cph_winter_kelvin": unit["cph_winter"]["color_temp_kelvin"],
        "cph_golden_kelvin": unit["cph_golden"]["color_temp_kelvin"],
        "fallback_delta_elev_deg": unit["fallback_delta_elev_deg"],
        "wind_bft4_da": unit["wind_bft4"]["name_da"],
        "wet_asphalt_da_id": unit["wet_asphalt_da"]["material_id"],
        "walk_en_speed_ms": unit["human_walk_en"]["speed_ms"],
        "walk_dk_matched": unit["walk_fuzzy_dk"]["matched"],
        "env_check": unit["env_urban_winter_blue"],
    }, "stdio_mcp": stdio}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
