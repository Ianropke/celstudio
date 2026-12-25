# world-grounding MCP Server (Local / Offline)

100 % lokal, offline Python MCP-server (stdio-transport) der leverer fysiske, astronomiske, meteorologiske, optiske (PBR) og kinematiske *world-grounding* priors til `kreativ-indsparker`, `film-critic` og `film-review`.

- **Ingen cloud-API'er**
- **Ingen API-keys**
- **Ingen netværkskald**

## Tools
1. `get_lighting_and_sky(lat, lon, date_iso, time_local, weather="clear", tz_name=None)`
   Beregner via `astral` (med ren astronomisk formel-fallback) solhøjde, azimut, skyggelængdefaktor (`1 / tan(elevation)`), skyggehårdhed og forventet farvetemperatur (Kelvin).
2. `get_wind_and_motion_cues(beaufort_level, environment="outdoor")`
   WMO Beaufort 0–12 mappet til konkrete effekter på løv/træer, vand, tøj, hår, røg/damp og støv/partikler.
3. `get_material_optical_priors(material)`
   PBR-priors (albedo, roughness, IOR, refleksionsadfærd) med dansk/engelsk fuzzy/alias-match.
4. `get_kinematic_bounds(subject)`
   Realistiske hastigheds-/frekvensintervaller, blink-/åndedrætsrytme og sikre kamerapan-hastigheder (anti-judder ved 24/25/30 fps).
5. `get_environment_checklist(scene_type, season="autumn", time_of_day="day")`
   Forventede livagtighedssignaler, typiske syntetiske fejl og relevante invariants fra VideoPhy/PhyGenBench/IntPhys.

## Antigravity MCP-konfiguration (`~/.gemini/config/mcp_config.json`)

```json
"world-grounding": {
  "command": "/Users/ianropke/CelStudio/.venv/bin/python",
  "args": [
    "/Users/ianropke/dev/celstudio/mcp/world_grounding/server.py"
  ]
}
```

## Lokal test

```bash
/Users/ianropke/CelStudio/.venv/bin/python /Users/ianropke/dev/celstudio/mcp/world_grounding/test_server.py
```

> **Princip:** Alle fysiske priors er en **baseline**, ikke en tvangstrøje. Bevidst 2.5D-stilisering og *Ma*-stilhed straffes aldrig.
