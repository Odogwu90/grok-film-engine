"""Markdown script parser -> structured Script JSON.

Supports the exact format used in The_Gateman_Part1.md as well as minor formatting variations.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import List, Tuple

from .models import Angle, Character, DialogueLine, Place, Script, Shot


def slugify(text: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "_", text.strip().lower()).strip("_")
    return s or "item"


def infer_gender(name: str, description: str) -> str:
    """Heuristic gender detection for default preset voice assignment."""
    blob = f"{name} {description}".lower()
    female_hits = [
        "woman", "female", "girl", "lady", "mama", "mother", "wife", "bride",
        "sister", "aunt", "madam", "receptionist", "girlfriend", "she ", "her ",
        "dress", "wig", "headscarf", "earrings", "mrs.", "miss ",
    ]
    male_hits = [
        "man", "male", "boy", "mr.", "chief", "father", "papa", "husband",
        "brother", "uncle", "son", "chairman", "gateman", "he ", "his ",
        "moustache", "beard", "bald", "agbada", "tie", "clean-shaven",
    ]
    f_score = sum(1 for w in female_hits if w in blob)
    m_score = sum(1 for w in male_hits if w in blob)
    # Check explicit "woman" vs "man" carefully ("woman" contains "man")
    if re.search(r"\bwoman\b|\bgirl\b|\bfemale\b|\bmama\b|\bmrs\b", blob):
        f_score += 3
    if re.search(r"\bman\b|\bboy\b|\bmale\b|\bmr\.|\bchief\b|\bpapa\b", blob):
        m_score += 3
    if f_score > m_score:
        return "female"
    if m_score > f_score:
        return "male"
    return "unknown"


def _parse_angles(line: str) -> List[Angle]:
    """Parse timed angles like: 0-2 s low angle, ... · 2-4 s medium ..."""
    body = re.sub(r"^\*\*Angles:?\*\*\s*", "", line.strip(), flags=re.I)
    body = re.sub(r"^Angles:?\s*", "", body, flags=re.I)
    parts = re.split(r"\s*[·•|]\s*", body)
    angles: List[Angle] = []
    time_re = re.compile(r"^(\d+(?:\.\d+)?)\s*[–—-]\s*(\d+(?:\.\d+)?)\s*s\b\s*[,:-]?\s*(.+)$", re.I)
    for part in parts:
        part = part.strip()
        if not part:
            continue
        m = time_re.match(part)
        if m:
            angles.append(Angle(start=float(m.group(1)), end=float(m.group(2)), description=m.group(3).strip()))
        elif angles:
            angles[-1].description += " " + part
        else:
            angles.append(Angle(start=0.0, end=2.0, description=part))
    return angles


def _match_characters_in_text(text: str, characters: List[Character]) -> List[str]:
    found: List[str] = []
    low = text.lower()
    for c in characters:
        # Match full name or significant last token (e.g. "Bayo" in "Mr. Bayo", "Nkechi" in "Mama Nkechi")
        tokens = [t for t in re.split(r"[\s.]+", c.name.lower()) if len(t) >= 3 and t not in ("mr", "mrs", "miss", "chief", "mama", "dr")]
        matched = c.name.lower() in low or any(re.search(rf"\b{re.escape(tok)}\b", low) for tok in tokens)
        if matched and c.name not in found:
            found.append(c.name)
    return found


def _match_place(scene_title: str, places: List[Place]) -> str:
    low = scene_title.lower()
    best_name = ""
    best_score = 0
    for p in places:
        pname = p.name.lower()
        if pname in low:
            if len(pname) > best_score:
                best_score = len(pname)
                best_name = p.name
            continue
        words = [w for w in re.split(r"\W+", pname) if len(w) >= 3 and w not in ("the", "at")]
        hits = sum(1 for w in words if w in low)
        if hits > best_score:
            best_score = hits
            best_name = p.name
    return best_name


def _extract_part_number(title: str) -> int:
    m = re.search(r"part\s*(\d+)", title, re.I)
    return int(m.group(1)) if m else 1


def _strip_emoji_for_default(text: str) -> str:
    return text.strip()


def parse_script_markdown(markdown_text: str) -> Script:
    """Parse a markdown film script into a structured Script object."""
    lines = markdown_text.splitlines()
    title = "Untitled Film"
    series = ""
    hook_caption = ""
    end_card_text = ""
    logline = ""
    look_lines: List[str] = []
    characters: List[Character] = []
    places: List[Place] = []
    shots: List[Shot] = []
    sound_notes: List[str] = []
    edit_notes: List[str] = []
    continuity_checklist: List[str] = []
    posting_lines: List[str] = []

    section = "header"
    current_scene = ""
    current_shot: Shot | None = None
    reading_look = False

    def flush_shot() -> None:
        nonlocal current_shot
        if current_shot is not None:
            shots.append(current_shot)
            current_shot = None

    for raw_line in lines:
        line = raw_line.strip()

        # Top-level title
        if line.startswith("# ") and section == "header":
            t = line[2:].strip()
            t = re.sub(r"^TITLE:\s*", "", t, flags=re.I)
            title = t.strip()
            reading_look = False
            continue

        # Horizontal rule ends look block
        if line.startswith("---"):
            reading_look = False
            continue

        # Level-2 section headers
        if line.startswith("## "):
            flush_shot()
            reading_look = False
            hdr = line[3:].strip()
            hdr_low = hdr.lower()
            if hdr_low.startswith("character"):
                section = "characters"
            elif hdr_low.startswith("place") or hdr_low.startswith("location"):
                section = "places"
            elif hdr_low.startswith("scene"):
                section = "scene"
                current_scene = re.sub(r"^scene\s*\d*\s*[:\-–—]?\s*", "", hdr, flags=re.I).strip()
            elif "sound" in hdr_low or "music" in hdr_low:
                section = "sound"
            elif "edit" in hdr_low:
                section = "edit"
            elif "continuity" in hdr_low or "checklist" in hdr_low:
                section = "continuity"
            elif "caption" in hdr_low or "posting" in hdr_low:
                section = "posting"
            else:
                section = "other"
            continue

        # Header metadata
        if section == "header":
            if not line:
                if reading_look and look_lines:
                    reading_look = False
                continue
            m_series = re.match(r"^\*\*Series:?\*\*\s*(.+)$", line, re.I)
            if m_series:
                series = m_series.group(1).strip()
                reading_look = False
                continue
            m_hook = re.match(r"^\*\*Hook(?:\s+caption)?[^:]*:\*\*\s*(.+)$", line, re.I)
            if m_hook:
                hook_caption = m_hook.group(1).strip().strip('"')
                reading_look = False
                continue
            m_end = re.match(r"^\*\*End\s+card[^:]*:\*\*\s*(.+)$", line, re.I)
            if m_end:
                end_card_text = m_end.group(1).strip().strip('"')
                reading_look = False
                continue
            m_log = re.match(r"^\*\*Logline:?\*\*\s*(.+)$", line, re.I)
            if m_log:
                logline = m_log.group(1).strip()
                reading_look = False
                continue
            m_look = re.match(r"^\*\*Look[^:]*:\*\*\s*(.*)$", line, re.I)
            if m_look:
                reading_look = True
                rest = m_look.group(1).strip()
                if rest:
                    look_lines.append(rest)
                continue
            if reading_look:
                look_lines.append(line)
                continue

        elif section == "characters":
            m_char = re.match(r"^[-*]\s*\*\*([^*:]+)\*\*\s*:?\s*(.+)$", line)
            if m_char:
                cname = m_char.group(1).strip()
                cdesc = m_char.group(2).strip()
                characters.append(
                    Character(
                        name=cname,
                        slug=slugify(cname),
                        description=cdesc,
                        gender=infer_gender(cname, cdesc),
                    )
                )

        elif section == "places":
            m_place = re.match(r"^[-*]\s*\*\*([^*:]+)\*\*\s*:?\s*(.+)$", line)
            if m_place:
                pname = m_place.group(1).strip()
                pdesc = m_place.group(2).strip()
                places.append(Place(name=pname, slug=slugify(pname), description=pdesc))

        elif section == "scene":
            if line.startswith("### "):
                flush_shot()
                shdr = line[4:].strip()
                # e.g. SHOT 1 (HOOK, 8 s): Mr. Bayo throws coffee on Chidi
                m_shot = re.match(
                    r"^SHOT\s*(\d+)\s*(?:\(([^)]*)\))?\s*[:\-–—]?\s*(.*)$",
                    shdr,
                    re.I,
                )
                if m_shot:
                    idx = int(m_shot.group(1))
                    meta = m_shot.group(2) or ""
                    stitle = m_shot.group(3).strip()
                    dur = 8
                    m_dur = re.search(r"(\d+)\s*s\b", meta, re.I)
                    if m_dur:
                        dur = int(m_dur.group(1))
                    tags = [
                        t.strip().upper()
                        for t in re.split(r"[,/]", meta)
                        if t.strip() and not re.match(r"^\d+\s*s$", t.strip(), re.I)
                    ]
                else:
                    idx = len(shots) + 1
                    stitle = shdr
                    dur = 8
                    tags = []
                current_shot = Shot(
                    index=idx,
                    id=f"shot{idx:02d}",
                    title=stitle,
                    scene_title=current_scene,
                    duration=dur,
                    tags=tags,
                )
                continue

            if current_shot is None or not line:
                continue

            if re.match(r"^\*\*Angles:?\*\*", line, re.I) or re.match(r"^Angles:", line, re.I):
                current_shot.angles = _parse_angles(line)
                continue

            if re.search(r"no\s+dialogue|hold\s+the\s+silence|silent", line, re.I) and line.startswith("*("):
                current_shot.silent_intended = True
                continue

            # Dialogue line: **SPEAKER** *(direction)*: "text"
            m_dlg = re.match(
                r'^\*\*([^*]+?)\*\*\s*(?:\*\(([^)]+)\)\*\s*)?:\s*(.+)$',
                line,
            )
            if m_dlg:
                speaker_raw = m_dlg.group(1).strip()
                direction = (m_dlg.group(2) or "").strip()
                spoken_raw = m_dlg.group(3).strip()
                # Extract quoted segments if multiple quotes like: "Pick it." … "Good boy."
                quotes = re.findall(r'"([^"]+)"', spoken_raw)
                spoken = " ".join(q.strip() for q in quotes) if quotes else spoken_raw.strip('"')
                current_shot.dialogue.append(
                    DialogueLine(speaker=speaker_raw, direction=direction, text=spoken)
                )

        elif section == "sound":
            if line.startswith("-") or line.startswith("*"):
                sound_notes.append(line.lstrip("-* ").strip())
        elif section == "edit":
            if line.startswith("-") or line.startswith("*"):
                edit_notes.append(line.lstrip("-* ").strip())
        elif section == "continuity":
            if line.startswith("-") or line.startswith("*"):
                continuity_checklist.append(line.lstrip("-* ").strip())
        elif section == "posting":
            if line:
                posting_lines.append(line)

    flush_shot()

    # Populate characters, places, and per-shot continuity notes
    part_num = _extract_part_number(title)
    if not end_card_text:
        end_card_text = f"Part {part_num + 1}"

    # Match canonical character names in dialogue speakers and angle descriptions
    char_by_upper = {c.name.upper(): c.name for c in characters}
    for s in shots:
        s.place = _match_place(s.scene_title, places)
        blob = " ".join(
            [s.title, s.scene_title]
            + [a.description for a in s.angles]
            + [d.speaker + " " + d.text for d in s.dialogue]
        )
        matched_chars = _match_characters_in_text(blob, characters)
        # Ensure speakers are always in shot.characters and normalized to canonical names
        for d in s.dialogue:
            canon = char_by_upper.get(d.speaker.upper())
            if canon:
                d.speaker = canon
                if canon not in matched_chars:
                    matched_chars.insert(0, canon)
        s.characters = matched_chars
        if not s.dialogue:
            s.silent_intended = True

        # Attach relevant continuity notes mentioning this shot number or its characters
        for note in continuity_checklist:
            note_low = note.lower()
            shot_range = re.findall(r"shots?\s*(\d+)(?:\s*[–—-]\s*(\d+))?", note_low)
            applies = False
            if shot_range:
                for a_str, b_str in shot_range:
                    a_i = int(a_str)
                    b_i = int(b_str) if b_str else a_i
                    if a_i <= s.index <= b_i:
                        applies = True
            elif any(c.lower() in note_low for c in s.characters):
                applies = True
            if applies and note not in s.continuity_notes:
                s.continuity_notes.append(note)

    return Script(
        title=title,
        series=series,
        part_number=part_num,
        hook_caption=hook_caption,
        end_card_text=_strip_emoji_for_default(end_card_text),
        logline=logline,
        look=" ".join(look_lines).strip(),
        characters=characters,
        places=places,
        shots=shots,
        sound_notes=sound_notes,
        edit_notes=edit_notes,
        continuity_checklist=continuity_checklist,
        posting_caption="\n".join(posting_lines).strip(),
    )


def parse_script_file(path: str | Path) -> Script:
    p = Path(path)
    return parse_script_markdown(p.read_text(encoding="utf-8"))
