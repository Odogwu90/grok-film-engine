"""Turn a plain story idea into a structured ReelShort-style markdown script via xAI chat API."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from .brain import generate_brain_script, generate_brain_series
from .xai_client import XAIClient

WRITER_SYSTEM_PROMPT = """You are a senior short-drama film director writing 9:16 vertical episodes (like ReelShort / The Untold Lives).

RULES:
1. Hook in the first 3 seconds: open straight on conflict, insult, or shock — NO calm establishing shots.
2. Dramatic irony: the audience learns a secret the villains do not know.
3. End on a sharp cliffhanger that makes viewers wait for the next part.
4. Structure: 8 to 12 shots, each 8 seconds long, each broken into 3-4 timed camera angles (~2 seconds per angle).
5. Dialogue: short, punchy, emotional, natural Nigerian English (or whatever setting the idea specifies). Max 1-2 speakers per shot so lip-sync stays clean.
6. Physical actions MUST be simple and AI-friendly: talking, staring, turning, walking, sitting, holding a phone, nodding, smiling. AVOID complex hand/prop interactions (no pouring liquids, juggling keys, fighting, complex handshakes, passing small objects hand-to-hand) because AI video breaks on hands and props.
7. Keep cast small (3-5 named characters) with distinct, fixed clothing and visual traits so faces and outfits stay consistent.

OUTPUT FORMAT (follow this exact Markdown structure):
# TITLE: <Story Title> — Part <N>

**Series:** <Series Name> · <Total Parts> parts · 9:16 vertical · target 80–95 s after tight cut
**Hook caption (top box, 0–3 s):** <One punchy 2-sentence hook line under 12 words>
**End card text (last 1 s):** Part <N+1>
**Logline:** <1-2 sentence premise>

**Look for every clip:**
<One paragraph describing camera, lens, lighting, skin tones, accents, no text/subtitles/music in clip, 9:16 vertical>

---

## CHARACTERS
- **Name**: <age, appearance, distinct face detail, exact fixed clothing>

## PLACES
- **Place Name**: <concise visual description of the location>

---

## SCENE 1: <Place Name>, <time of day>

### SHOT 1 (HOOK, 8 s): <Short beat title>
**Angles:** 0–2 s <angle and simple action> · 2–4 s <angle> · 4–6 s <angle> · 6–8 s <angle>.
**SPEAKER** *(emotion/delivery)*: "Exact spoken line."

(Repeat for 8-12 shots; mark the last shot as CLIFFHANGER.)

---

## FACE AND CONTINUITY CHECKLIST
- <Bullet per key costume/prop continuity rule>

## CAPTION FOR POSTING
<Short social caption + hashtags>
"""


def write_script_from_idea(
    idea: str,
    client: XAIClient,
    series: str = "The Untold Lives",
    part_number: int = 1,
    setting: str = "Lagos, Nigeria",
    out_path: Optional[str | Path] = None,
) -> str:
    """Generate a markdown script from a plain story idea."""
    user_prompt = (
        f"Story idea: {idea.strip()}\n"
        f"Series: {series}\n"
        f"Part number: {part_number}\n"
        f"Setting: {setting}\n\n"
        "Write the full director's script in the exact Markdown format required."
    )
    md = client.chat_complete(WRITER_SYSTEM_PROMPT, user_prompt)
    # Strip accidental markdown code fences if the LLM wrapped the whole output
    md = md.strip()
    if md.startswith("```"):
        lines = md.splitlines()
        if lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        md = "\n".join(lines).strip()
    if out_path:
        p = Path(out_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(md + "\n", encoding="utf-8")
    return md


def write_script_with_brain(
    genre: Optional[str] = None,
    setting: Optional[str] = None,
    parts: int = 1,
    seed: Optional[int] = None,
    idea_hint: str = "",
    series: Optional[str] = None,
    project_slug: str = "",
    out_dir: Optional[str | Path] = None,
) -> dict:
    """Generate 1..N markdown scripts offline using the pure-Python Directing Brain."""
    res = generate_brain_series(
        genre=genre or None,
        setting=setting or None,
        parts=parts,
        seed=seed,
        idea_hint=idea_hint,
        series_name=series or None,
        project_slug=project_slug,
    )
    if out_dir:
        d = Path(out_dir)
        d.mkdir(parents=True, exist_ok=True)
        (d / "script.md").write_text(res["scripts"][0], encoding="utf-8")
        for idx, md in enumerate(res["scripts"], start=1):
            (d / f"part_{idx:02d}.md").write_text(md, encoding="utf-8")
    return res
