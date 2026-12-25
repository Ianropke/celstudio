#!/usr/bin/env python3
"""Local, 100% offline world-grounding MCP server for CelStudio & film-critic.

Provides deterministic physical, astronomical, meteorological (Beaufort),
material optical (PBR), kinematic, and environment-aliveness priors via stdio MCP.
Zero cloud APIs, zero API keys, zero external network calls.
"""

from __future__ import annotations

import datetime as dt
import difflib
import json
import math
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

try:
    from astral import Observer
    from astral.sun import azimuth as astral_azimuth
    from astral.sun import elevation as astral_elevation

    ASTRAL_AVAILABLE = True
except ImportError:
    ASTRAL_AVAILABLE = False

from mcp.server.mcpserver import MCPServer

DATA_DIR = Path(__file__).resolve().parent / "data"


def _load_json(filename: str) -> dict[str, Any]:
    path = DATA_DIR / filename
    return json.loads(path.read_text(encoding="utf-8"))


BEAUFORT_DATA = _load_json("beaufort.json")
MATERIALS_DATA = _load_json("materials_pbr.json")
KINEMATICS_DATA = _load_json("kinematics.json")
ENVIRONMENT_DATA = _load_json("environment_priors.json")
PHYSICS_INVARIANTS_DATA = _load_json("physics_invariants.json")

mcp = MCPServer(
    name="world-grounding",
    instructions=(
        "100% local, offline real-world physics, lighting, Beaufort wind, PBR material, "
        "kinematic, and environment-aliveness priors. Treat outputs as a physical baseline, "
        "not a straitjacket: deliberate 2.5D stylization and intentional Ma stillness are never defects."
    ),
)


def _normalize_text(text: str) -> str:
    return " ".join((text or "").strip().lower().replace("_", " ").replace("-", " ").split())


def _resolve_tz(lat: float, lon: float, when_date: dt.date, tz_name: str | None) -> tuple[dt.tzinfo, str]:
    if tz_name:
        try:
            return ZoneInfo(tz_name), tz_name
        except Exception:
            pass
    # Denmark / southern Scandinavia auto-detection for accurate CET/CEST
    if 54.4 <= lat <= 58.0 and 7.8 <= lon <= 15.5:
        try:
            return ZoneInfo("Europe/Copenhagen"), "Europe/Copenhagen (auto)"
        except Exception:
            pass
    offset_hours = int(round(lon / 15.0))
    tz = dt.timezone(dt.timedelta(hours=offset_hours))
    return tz, f"UTC{offset_hours:+d} (longitude estimate)"


def _solar_position_fallback(lat: float, lon: float, local_dt: dt.datetime) -> tuple[float, float]:
    """Pure-Python NOAA-style solar elevation & azimuth fallback when astral is absent."""
    utc_dt = local_dt.astimezone(dt.timezone.utc)
    day_of_year = utc_dt.timetuple().tm_yday
    hour_utc = utc_dt.hour + utc_dt.minute / 60.0 + utc_dt.second / 3600.0
    gamma = (2.0 * math.pi / 365.0) * (day_of_year - 1 + (hour_utc - 12.0) / 24.0)

    eqtime = 229.18 * (
        0.000075
        + 0.001868 * math.cos(gamma)
        - 0.032077 * math.sin(gamma)
        - 0.014615 * math.cos(2 * gamma)
        - 0.040849 * math.sin(2 * gamma)
    )
    decl = (
        0.006918
        - 0.399912 * math.cos(gamma)
        + 0.070257 * math.sin(gamma)
        - 0.006758 * math.cos(2 * gamma)
        + 0.000907 * math.sin(2 * gamma)
        - 0.002697 * math.cos(3 * gamma)
        + 0.00148 * math.sin(3 * gamma)
    )
    true_solar_min = (hour_utc * 60.0 + eqtime + 4.0 * lon) % 1440.0
    hour_angle_deg = true_solar_min / 4.0 - 180.0
    ha = math.radians(hour_angle_deg)
    lat_r = math.radians(lat)

    cos_zen = max(-1.0, min(1.0, math.sin(lat_r) * math.sin(decl) + math.cos(lat_r) * math.cos(decl) * math.cos(ha)))
    zen = math.acos(cos_zen)
    elev_deg = 90.0 - math.degrees(zen)

    sin_az = -(math.sin(ha) * math.cos(decl)) / max(1e-6, math.sin(zen))
    cos_az = (math.sin(decl) - math.sin(lat_r) * math.cos(zen)) / max(1e-6, math.cos(lat_r) * math.sin(zen))
    az_deg = (math.degrees(math.atan2(sin_az, cos_az)) + 360.0) % 360.0
    return elev_deg, az_deg


def _classify_lighting_from_sun(elev_deg: float, weather: str) -> dict[str, Any]:
    w = _normalize_text(weather)
    is_overcast = any(k in w for k in ("overcast", "overskyet", "rain", "regn", "storm", "fog", "tåge", "snow", "sne"))
    is_partly = any(k in w for k in ("partly", "delvist", "cloud", "skyet", "haze", "dis"))

    if elev_deg < -12.0:
        phase = "night"
        base_k, range_k = 4200, [3200, 6500]
        base_hardness = "ambient_only (artificial practicals dominate)"
    elif elev_deg < -6.0:
        phase = "nautical_twilight"
        base_k, range_k = 9500, [8000, 12000]
        base_hardness = "very_soft_ambient"
    elif elev_deg < 0.0:
        phase = "blue_hour"
        base_k, range_k = 8800, [7500, 11000]
        base_hardness = "soft_diffuse_sky"
    elif elev_deg < 8.0:
        phase = "golden_hour"
        base_k, range_k = 3400, [2800, 4200]
        base_hardness = "long_directional_soft_edge"
    elif elev_deg < 22.0:
        phase = "low_day"
        base_k, range_k = 4800, [4300, 5300]
        base_hardness = "medium_crisp_directional"
    elif elev_deg < 45.0:
        phase = "daylight"
        base_k, range_k = 5500, [5200, 5900]
        base_hardness = "crisp_directional"
    else:
        phase = "high_noon"
        base_k, range_k = 5800, [5500, 6300]
        base_hardness = "very_crisp_overhead"

    if elev_deg >= 0.0:
        if is_overcast:
            base_k = int(round(max(6200, min(7400, 6600 + (elev_deg * 8.0)))))
            range_k = [6000, 7500]
            hardness = "diffuse_soft (no hard cast shadow edges)"
        elif is_partly:
            base_k = int(round(base_k * 0.65 + 6200 * 0.35))
            range_k = [min(range_k[0], base_k - 300), max(range_k[1], base_k + 400)]
            hardness = f"semi_soft ({base_hardness} softened by clouds)"
        else:
            hardness = base_hardness
    else:
        hardness = base_hardness
        if is_overcast:
            hardness += " + skyglow dome fill"

    return {
        "lighting_phase": phase,
        "shadow_hardness": hardness,
        "color_temp_kelvin": base_k,
        "color_temp_range_k": range_k,
        "weather_modifier": "overcast" if is_overcast else ("partly_cloudy" if is_partly else "clear"),
    }


def _fuzzy_match_item(query: str, items: list[dict[str, Any]], label_key: str = "name_en") -> dict[str, Any]:
    q = _normalize_text(query)
    if not q:
        return {"matched": False, "query": query, "available": [it["id"] for it in items]}

    # 1. Exact id / name_en / name_da / alias match
    for it in items:
        candidates = [_normalize_text(it["id"]), _normalize_text(it.get(label_key, "")), _normalize_text(it.get("name_da", ""))]
        candidates.extend(_normalize_text(a) for a in it.get("aliases", []))
        if q in candidates:
            return {"matched": True, "match_type": "exact", "match_confidence": 1.0, "query": query, "item": it}

    # 2. Substring / token overlap match
    best_it = None
    best_score = 0.0
    q_tokens = set(q.split())
    lookup_map: dict[str, dict[str, Any]] = {}
    for it in items:
        terms = [it["id"], it.get(label_key, ""), it.get("name_da", ""), *it.get("aliases", [])]
        for raw_term in terms:
            t = _normalize_text(raw_term)
            if not t:
                continue
            lookup_map[t] = it
            if q in t or t in q:
                sc = 0.85 * (min(len(q), len(t)) / max(1, max(len(q), len(t))))
                if sc > best_score:
                    best_score, best_it = sc, it
            t_tokens = set(t.split())
            if q_tokens and t_tokens:
                overlap = len(q_tokens & t_tokens) / len(q_tokens | t_tokens)
                if overlap > best_score:
                    best_score, best_it = overlap, it

    if best_it is not None and best_score >= 0.45:
        return {
            "matched": True,
            "match_type": "token_partial",
            "match_confidence": round(min(0.95, max(0.5, best_score)), 2),
            "query": query,
            "item": best_it,
        }

    # 3. difflib fuzzy match
    close = difflib.get_close_matches(q, list(lookup_map.keys()), n=3, cutoff=0.52)
    if close:
        top = close[0]
        ratio = difflib.SequenceMatcher(None, q, top).ratio()
        return {
            "matched": True,
            "match_type": "fuzzy",
            "match_confidence": round(ratio, 2),
            "matched_alias": top,
            "query": query,
            "item": lookup_map[top],
        }

    return {
        "matched": False,
        "query": query,
        "available": [{"id": it["id"], "name_en": it.get(label_key), "name_da": it.get("name_da")} for it in items],
    }


@mcp.tool()
def get_lighting_and_sky(
    lat: float,
    lon: float,
    date_iso: str,
    time_local: str,
    weather: str = "clear",
    tz_name: str | None = None,
) -> dict[str, Any]:
    """Calculate solar elevation, azimuth, shadow length factor (1/tan(elev)), shadow hardness, and Kelvin color temp.

    Args:
        lat: Latitude in decimal degrees (e.g. 55.6761 for Copenhagen).
        lon: Longitude in decimal degrees (e.g. 12.5683 for Copenhagen).
        date_iso: Date string YYYY-MM-DD (e.g. "2026-06-21").
        time_local: Local time HH:MM or HH:MM:SS (e.g. "17:30").
        weather: Weather descriptor ("clear", "partly cloudy", "overcast", "rain", "fog", "snow", etc.).
        tz_name: Optional IANA timezone name (auto-detected as Europe/Copenhagen for Denmark bounds).
    """
    when_date = dt.date.fromisoformat(date_iso.strip())
    parts = [int(p) for p in time_local.strip().split(":")]
    t_obj = dt.time(parts[0], parts[1] if len(parts) > 1 else 0, parts[2] if len(parts) > 2 else 0)
    tz, tz_label = _resolve_tz(float(lat), float(lon), when_date, tz_name)
    local_dt = dt.datetime.combine(when_date, t_obj, tzinfo=tz)

    if ASTRAL_AVAILABLE:
        obs = Observer(latitude=float(lat), longitude=float(lon))
        elev = float(astral_elevation(obs, local_dt))
        az = float(astral_azimuth(obs, local_dt))
        backend = "astral"
    else:
        elev, az = _solar_position_fallback(float(lat), float(lon), local_dt)
        backend = "solar_formula_fallback"

    shadow_len_factor: float | None = None
    if elev > 0.5:
        shadow_len_factor = round(min(50.0, 1.0 / math.tan(math.radians(elev))), 2)
    shadow_dir_deg = round((az + 180.0) % 360.0, 1)
    sky = _classify_lighting_from_sun(elev, weather)

    return {
        "lat": round(float(lat), 5),
        "lon": round(float(lon), 5),
        "date_iso": when_date.isoformat(),
        "time_local": t_obj.strftime("%H:%M:%S"),
        "timezone_used": tz_label,
        "weather_input": weather,
        "calculation_backend": backend,
        "solar_elevation_deg": round(elev, 2),
        "solar_azimuth_deg": round(az, 2),
        "sun_above_horizon": elev > 0.0,
        "shadow_length_factor": shadow_len_factor,
        "shadow_points_toward_deg": shadow_dir_deg if elev > 0.0 else None,
        **sky,
        "direction_note": (
            f"Cast shadows point toward {shadow_dir_deg:.0f} deg (0=N, 90=E, 180=S, 270=W) "
            f"with length ≈ {shadow_len_factor}x object height."
            if elev > 0.5 and shadow_len_factor is not None
            else "Sun below or kissing horizon — rely on sky gradient and motivated practical lights."
        ),
    }


@mcp.tool()
def get_wind_and_motion_cues(beaufort_level: int, environment: str = "outdoor") -> dict[str, Any]:
    """Return concrete secondary-motion cues for WMO Beaufort 0-12 tailored to an environment."""
    lvl = max(0, min(12, int(beaufort_level)))
    entry = next(item for item in BEAUFORT_DATA["levels"] if item["level"] == lvl)
    env_norm = _normalize_text(environment)

    if any(k in env_norm for k in ("indoor", "office", "home", "cafe", "indendørs", "kontor", "hjem")):
        env_note = (
            "Indoor setting: outdoor Beaufort wind only affects exterior trees/rain seen through windows, "
            "or curtains/papers near open windows; interior steam/dust follow gentle HVAC/convection drafts."
        )
    elif any(k in env_norm for k in ("diagram", "3d", "graphic", "skema")):
        env_note = (
            "3D/diagram hybrid: apply Beaufort cues only to photographic/live background elements; "
            "keep overlaid diagrams geometrically locked unless depicting wind/data flow."
        )
    else:
        env_note = (
            "Ensure ALL visible wind-responsive elements (hair, clothing, foliage, water, smoke/steam, "
            "dust/rain) drift in ONE consistent downwind direction matching this Beaufort force."
        )

    return {
        "beaufort_level": lvl,
        "name_en": entry["name_en"],
        "name_da": entry["name_da"],
        "wind_speed_ms": entry["wind_ms"],
        "environment": environment,
        "cues": {
            "foliage_trees": entry["foliage_trees"],
            "water": entry["water"],
            "clothing": entry["clothing"],
            "hair": entry["hair"],
            "smoke_steam": entry["smoke_steam"],
            "dust_particles": entry["dust_particles"],
        },
        "consistency_rule": env_note,
    }


@mcp.tool()
def get_material_optical_priors(material: str) -> dict[str, Any]:
    """Look up PhysicallyBased PBR optical priors (albedo, roughness, IOR, reflection) with DK/EN fuzzy matching."""
    res = _fuzzy_match_item(material, MATERIALS_DATA["materials"], label_key="name_en")
    if not res["matched"]:
        return res
    item = res["item"]
    return {
        "matched": True,
        "match_type": res["match_type"],
        "match_confidence": res["match_confidence"],
        "query": material,
        "material_id": item["id"],
        "name_en": item["name_en"],
        "name_da": item["name_da"],
        "albedo_linear": item["albedo_linear"],
        "roughness": item["roughness"],
        "ior": item["ior"],
        "metallic": item["metallic"],
        "specular_behavior": item["specular_behavior"],
        "common_ai_errors": item["common_ai_errors"],
    }


@mcp.tool()
def get_kinematic_bounds(subject: str) -> dict[str, Any]:
    """Return realistic speed, cadence, frequency bounds, and judder limits for human/urban/camera subjects."""
    res = _fuzzy_match_item(subject, KINEMATICS_DATA["subjects"], label_key="name_en")
    if not res["matched"]:
        return res
    item = dict(res["item"])
    item.pop("aliases", None)
    return {
        "matched": True,
        "match_type": res["match_type"],
        "match_confidence": res["match_confidence"],
        "query": subject,
        **item,
    }


def _resolve_scene_type_key(scene_type: str) -> str | None:
    st_norm = _normalize_text(scene_type)
    scene_types = ENVIRONMENT_DATA["scene_types"]
    if st_norm.replace(" ", "_") in scene_types:
        return st_norm.replace(" ", "_")
    for key, val in scene_types.items():
        if st_norm == _normalize_text(key):
            return key
        if any(st_norm == _normalize_text(a) for a in val.get("aliases", [])):
            return key
    for key, val in scene_types.items():
        terms = [key, val.get("label_da", ""), *val.get("aliases", [])]
        if any(st_norm in _normalize_text(t) or _normalize_text(t) in st_norm for t in terms if t):
            return key
    return None


def _normalize_season(season: str) -> str:
    s = _normalize_text(season)
    if any(k in s for k in ("winter", "vinter", "jan", "feb", "dec")):
        return "winter"
    if any(k in s for k in ("autumn", "fall", "efterår", "sep", "oct", "okt", "nov")):
        return "autumn"
    return "spring_summer"


def _normalize_time_of_day(tod: str) -> str:
    t = _normalize_text(tod)
    if any(k in t for k in ("golden", "gylden", "sunset", "sunrise", "solnedgang", "solopgang", "dusk", "dawn")):
        return "golden_hour"
    if any(k in t for k in ("blue", "blå", "twilight", "skumring")):
        return "blue_hour"
    if any(k in t for k in ("night", "nat", "midnight", "late")):
        return "night"
    return "day"


@mcp.tool()
def get_environment_checklist(
    scene_type: str,
    season: str = "autumn",
    time_of_day: str = "day",
) -> dict[str, Any]:
    """Return expected real-world aliveness signals, synthetic anti-patterns, and relevant VideoPhy/PhyGenBench/IntPhys invariants."""
    key = _resolve_scene_type_key(scene_type)
    if key is None:
        return {
            "matched": False,
            "query_scene_type": scene_type,
            "available_scene_types": list(ENVIRONMENT_DATA["scene_types"].keys()),
        }

    spec = ENVIRONMENT_DATA["scene_types"][key]
    s_key = _normalize_season(season)
    t_key = _normalize_time_of_day(time_of_day)
    exp = spec["expected_signals"]

    combined_signals = list(exp.get("base", []))
    combined_signals.extend(exp.get(t_key, []))
    combined_signals.extend(exp.get(s_key, []))

    # Select relevant invariant categories based on scene type
    cat_map = {
        "urban_transit": ["rigid_bodies", "optics_reflection", "object_permanence", "gravity_anchoring"],
        "nature_travel": ["fluids_smoke", "optics_reflection", "object_permanence", "gravity_anchoring"],
        "indoor_work_home": ["fluids_smoke", "optics_reflection", "gravity_anchoring"],
        "stage_music_live": ["fluids_smoke", "optics_reflection", "rigid_bodies", "object_permanence"],
        "3d_diagram_hybrid": ["optics_reflection", "object_permanence", "gravity_anchoring"],
    }
    wanted = set(cat_map.get(key, []))
    invariants = [c for c in PHYSICS_INVARIANTS_DATA["categories"] if c["id"] in wanted]

    return {
        "matched": True,
        "scene_type": key,
        "label_da": spec["label_da"],
        "season_normalized": s_key,
        "time_of_day_normalized": t_key,
        "expected_aliveness_signals": combined_signals,
        "typical_synthetic_errors": spec["typical_synthetic_errors"],
        "physics_invariants": invariants,
        "baseline_disclaimer": PHYSICS_INVARIANTS_DATA["note"],
    }


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
