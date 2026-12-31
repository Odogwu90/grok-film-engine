"""Preset voice assignment for xAI reference-to-video (grok-imagine-video-1.5).

xAI's reference_audios supports up to 3 preset voices per shot via {"voice_id": "..."}.
Voice IDs come from xAI's Text-to-Speech roster (GET /v1/tts/voices).
We keep a built-in default roster and optionally refresh from the live API.
"""

from __future__ import annotations

from typing import Dict, List, Optional

from .models import Character, Script

# Built-in xAI preset voice roster (documented TTS voices).
# Unknown voice_ids return 400 with the live roster; GET /v1/tts/voices lists all current voices.
DEFAULT_VOICES: Dict[str, List[str]] = {
    "female": ["eve", "ara", "una"],
    "male": ["leo", "rex", "sal"],
    "unknown": ["eve", "leo", "ara", "rex", "una", "sal"],
}


def assign_voices(
    script: Script,
    existing_map: Optional[Dict[str, str]] = None,
    available_voices: Optional[List[Dict[str, str]]] = None,
) -> Dict[str, str]:
    """Assign a fixed preset voice_id to every character in the script.

    Preserves any previously saved character -> voice_id mapping so voices never
    drift across shots or episodes/parts.
    """
    roster = {
        "female": list(DEFAULT_VOICES["female"]),
        "male": list(DEFAULT_VOICES["male"]),
        "unknown": list(DEFAULT_VOICES["unknown"]),
    }

    if available_voices:
        live_ids = [v["voice_id"].lower() for v in available_voices if v.get("voice_id")]
        if live_ids:
            # Keep known gendered voices that are present in live_ids first, then append extras
            for g in ("female", "male"):
                kept = [v for v in roster[g] if v in live_ids]
                roster[g] = kept or live_ids
            roster["unknown"] = live_ids

    assigned: Dict[str, str] = dict(existing_map or {})
    used_by_gender: Dict[str, int] = {"female": 0, "male": 0, "unknown": 0}

    for char in script.characters:
        key = char.name
        if char.voice_id:
            assigned[key] = char.voice_id.lower()
            continue
        if key in assigned and assigned[key]:
            char.voice_id = assigned[key].lower()
            continue
        g = char.gender if char.gender in roster else "unknown"
        pool = roster[g]
        idx = used_by_gender[g] % len(pool)
        used_by_gender[g] += 1
        vid = pool[idx]
        char.voice_id = vid
        assigned[key] = vid

    return assigned
