"""Nano Banana 3 Anchor-Chain Prompt Studio.

Compiles consistent, production-tested Nano Banana 3 prompts from a character's
blueprint, selected anchor frames, and open Director's Review comments/pins.
"""


def _describe_pin_zone(x_norm: float, y_norm: float) -> str:
    horiz = "left side" if x_norm < 0.36 else ("right side" if x_norm > 0.64 else "center")
    vert = (
        "head/face area"
        if y_norm < 0.24
        else (
            "upper chest/shoulders/arms area"
            if y_norm < 0.50
            else ("waist/hips/coat area" if y_norm < 0.75 else "legs/boots area")
        )
    )
    return f"{vert} ({horiz})"


def _character_lock_block(character: dict, allow_costume_change: bool = False) -> str:
    style = character.get("stylePrompt") or (
        "Classic 1990s Disney and top European 2D feature animation style — clean dark warm-sepia "
        "ink outlines with expressive variable lineweight, flat rich colors with crisp one-step cel shading"
    )
    marks = character.get("signatureMarks") or []
    marks_txt = "; ".join(marks) if marks else character.get("description", "same character")
    palette = character.get("palette") or {}
    pal_txt = ", ".join(f"{k} ({v})" for k, v in palette.items()) if palette else ""
    if allow_costume_change:
        return (
            f"Style: {style}. CRITICAL FACE & IDENTITY LOCK (COSTUME SWAP): exact same person/character "
            f"({character.get('name', 'Character')}) — keep the exact same face, facial structure, eyes, nose, "
            f"hairstyle, body proportions, and sepia ink lineweight as the anchor image, "
            f"BUT wearing the NEW outfit/costume described in the Action/Direction below (ignore old clothing from anchor)."
        )
    out = f"Style: {style}. CRITICAL CHARACTER LOCK: exact same character ({character.get('name', 'Character')}), {marks_txt}."
    if pal_txt:
        out += f" Exact HEX palette: {pal_txt}."
    return out


def build_prompt_pack(
    character: dict,
    action: dict,
    mode: str,
    frame_a_idx: int = 0,
    frame_b_idx: int | None = None,
    count: int = 4,
    user_direction: str = "",
    transparent_native: bool = False,
    allow_costume_change: bool = False,
) -> dict:
    """Return a structured Nano Banana 3 prompt pack with anchor guidance and copyable prompt."""
    frames = action.get("frames", [])
    bg_rule = (
        "on a NATIVE TRANSPARENT RGBA background with zero floor shadows"
        if transparent_native
        else "on a pure flat solid white (#FFFFFF) background with ZERO gradients and ZERO floor shadows"
    )
    spacing_rule = (
        "Strict layout rules: all figures MUST be the exact same standing scale and camera distance, "
        "generously spaced apart with wide empty gaps so silhouettes NEVER touch or overlap, "
        "NO text, NO numbers, NO grid lines, NO borders."
    )
    lock = _character_lock_block(character, allow_costume_change=allow_costume_change)

    if mode == "character_sheet":
        prompt = (
            f"2D traditional hand-drawn animation character turnaround model sheet {bg_rule}. "
            f"{lock} Three full-body standing views side-by-side (left: 3/4 view facing right, "
            f"center: front view, right: 3/4 view facing left). {spacing_rule}"
        )
        return {
            "mode": mode,
            "title": f"Nyt karakter-modelark: {character.get('name', '')}",
            "aspectRatio": "16:9",
            "anchors": [],
            "instructionsDa": (
                "Indsæt prompten i Nano Banana 3 (16:9). Når du har dit godkendte modelark, "
                "trækker du det direkte ind i CelStudio — så gemmer appen figuren i dit faste bibliotek."
            ),
            "prompt": prompt,
        }

    if mode == "inbetweens":
        fa = frames[frame_a_idx] if 0 <= frame_a_idx < len(frames) else None
        fb_idx = frame_b_idx if (frame_b_idx is not None and 0 <= frame_b_idx < len(frames)) else min(len(frames) - 1, frame_a_idx + 1)
        fb = frames[fb_idx] if 0 <= fb_idx < len(frames) else None
        fa_label = fa["label"] if fa else "start pose"
        fb_label = fb["label"] if fb else "end pose"
        n = max(2, min(4, int(count)))
        extra = f" Additional director notes: {user_direction.strip()}." if user_direction.strip() else ""
        prompt = (
            f"2D traditional hand-drawn animation inbetween sprite strip of {n} sequential full-body "
            f"breakdown poses bridging smoothly from Reference Image 1 ({fa_label}) to Reference Image 2 ({fb_label}), "
            f"arranged evenly in a single horizontal row from left to right {bg_rule}. "
            f"{lock} {spacing_rule} "
            f"Animate with genuine classic Disney principles: smooth organic arcs, volume-preserving squash & stretch, "
            f"natural weight shift, and delayed cloth/hair follow-through between the two anchor poses.{extra}"
        )
        anchors = []
        if fa:
            anchors.append({"id": fa["id"], "label": f"Anker A (Før): {fa['label']}", "file": fa["file"]})
        if fb and fb != fa:
            anchors.append({"id": fb["id"], "label": f"Anker B (Efter): {fb['label']}", "file": fb["file"]})
        return {
            "mode": mode,
            "title": f"{n} mellemframes mellem '{fa_label}' og '{fb_label}'",
            "aspectRatio": "16:9",
            "anchors": anchors,
            "insertAfterIdx": frame_a_idx,
            "instructionsDa": (
                f"1) Hent ankerbillederne herunder og vedhæft dem i Nano Banana 3 (16:9). "
                f"2) Kopiér prompten og generér billedet. "
                f"3) Træk resultatet direkte ind i Drop-zonen i CelStudio — så indsætter appen automatisk de {n} nye fritlagte frames mellem '{fa_label}' og '{fb_label}'!"
            ),
            "prompt": prompt,
        }

    if mode == "revision":
        fa = frames[frame_a_idx] if 0 <= frame_a_idx < len(frames) else None
        comments = action.get("comments", [])
        # Filter open comments for this frame (or all open comments if none on selected frame)
        frame_comments = [c for c in comments if not c.get("resolved") and fa and c.get("frameId") == fa["id"]]
        if not frame_comments:
            frame_comments = [c for c in comments if not c.get("resolved")]
        bullet_notes = []
        for idx, c in enumerate(frame_comments, 1):
            pin_txt = ""
            if c.get("pin"):
                pin_txt = f" [specifically at {_describe_pin_zone(c['pin']['x'], c['pin']['y'])}]"
            bullet_notes.append(f"({idx}) {c.get('text', '').strip()}{pin_txt}")
        if user_direction.strip():
            bullet_notes.append(f"({len(bullet_notes)+1}) {user_direction.strip()}")
        changes_str = " ".join(bullet_notes) if bullet_notes else "Refine silhouette, expression warmth, and clean ink linework."
        fa_label = fa["label"] if fa else "selected pose"
        prompt = (
            f"Precise non-destructive edit of the exact character pose in the reference image ({fa_label}) {bg_rule}. "
            f"{lock} Keep the exact standing height, camera distance, proportions, clothing, and overall composition locked, "
            f"and apply ONLY these requested animation director revisions: {changes_str} "
            f"Single clean full-body figure centered, NO text, NO borders, NO floor shadows."
        )
        anchors = [{"id": fa["id"], "label": f"Reference (Skal rettes): {fa['label']}", "file": fa["file"]}] if fa else []
        return {
            "mode": mode,
            "title": f"Rettelse af '{fa_label}' ({len(frame_comments)} åbne noter)",
            "aspectRatio": "3:4",
            "anchors": anchors,
            "replaceFrameIdx": frame_a_idx,
            "instructionsDa": (
                "1) Hent referencebilledet herunder og vedhæft det i Nano Banana 3 (3:4). "
                "2) Kopiér prompten — dine nåle-kommentarer er automatisk oversat til præcis redigering. "
                "3) Træk det rettede billede ind i CelStudio med 'Erstat valgt frame' valgt."
            ),
            "prompt": prompt,
        }

    # Default: action_strip (new 4-frame sequence chained from anchor)
    fa = frames[frame_a_idx] if 0 <= frame_a_idx < len(frames) else None
    n = max(2, min(4, int(count)))
    desc = user_direction.strip() or "character waves warmly with anticipation, natural arm arc, joyful smile, and cloth follow-through"
    prompt = (
        f"2D traditional hand-drawn animation sprite strip of {n} sequential full-body poses continuing directly "
        f"from the character in the reference image, arranged evenly in a single horizontal row from left to right {bg_rule}. "
        f"{lock} {spacing_rule} "
        f"Action to animate across the {n} poses left-to-right: {desc}. "
        f"Apply genuine Disney animation principles: clear anticipation, organic arcs, expressive eyes/brows, and delayed scarf/coat follow-through."
    )
    anchors = [{"id": fa["id"], "label": f"Ankerframe: {fa['label']}", "file": fa["file"]}] if fa else []
    return {
        "mode": "action_strip",
        "title": f"Ny {n}-frame handlings-strip",
        "aspectRatio": "16:9",
        "anchors": anchors,
        "instructionsDa": (
            "1) Vedhæft ankerbilledet i Nano Banana 3 (16:9) for 100 % karakterlås. "
            "2) Kopiér prompten og generér din nye 4-frame strip. "
            "3) Træk billedet direkte ind i CelStudio — så slices, fritlægges og registreres alle 4 frames automatisk!"
        ),
        "prompt": prompt,
    }
