"""Structured data models for scripts, shots, QC results, and project state."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class Character:
    name: str
    slug: str
    description: str
    gender: str = "unknown"  # "male" | "female" | "unknown"
    voice_id: str = ""
    ref_image: str = ""


@dataclass
class Place:
    name: str
    slug: str
    description: str
    ref_image: str = ""


@dataclass
class Angle:
    start: float
    end: float
    description: str


@dataclass
class DialogueLine:
    speaker: str
    direction: str
    text: str


@dataclass
class Shot:
    index: int
    id: str
    title: str
    scene_title: str
    duration: int = 8
    tags: List[str] = field(default_factory=list)  # e.g. ["HOOK"], ["CLIFFHANGER"]
    angles: List[Angle] = field(default_factory=list)
    dialogue: List[DialogueLine] = field(default_factory=list)
    characters: List[str] = field(default_factory=list)
    place: str = ""
    continuity_notes: List[str] = field(default_factory=list)
    silent_intended: bool = False


@dataclass
class Script:
    title: str
    series: str = ""
    part_number: int = 1
    hook_caption: str = ""
    end_card_text: str = "Part 2"
    logline: str = ""
    look: str = ""
    characters: List[Character] = field(default_factory=list)
    places: List[Place] = field(default_factory=list)
    shots: List[Shot] = field(default_factory=list)
    sound_notes: List[str] = field(default_factory=list)
    edit_notes: List[str] = field(default_factory=list)
    continuity_checklist: List[str] = field(default_factory=list)
    posting_caption: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Script":
        chars = [Character(**c) for c in data.get("characters", [])]
        places = [Place(**p) for p in data.get("places", [])]
        shots = []
        for s in data.get("shots", []):
            shots.append(
                Shot(
                    index=int(s["index"]),
                    id=s["id"],
                    title=s.get("title", ""),
                    scene_title=s.get("scene_title", ""),
                    duration=int(s.get("duration", 8)),
                    tags=list(s.get("tags", [])),
                    angles=[Angle(**a) for a in s.get("angles", [])],
                    dialogue=[DialogueLine(**d) for d in s.get("dialogue", [])],
                    characters=list(s.get("characters", [])),
                    place=s.get("place", ""),
                    continuity_notes=list(s.get("continuity_notes", [])),
                    silent_intended=bool(s.get("silent_intended", False)),
                )
            )
        return cls(
            title=data.get("title", "Untitled Film"),
            series=data.get("series", ""),
            part_number=int(data.get("part_number", 1)),
            hook_caption=data.get("hook_caption", ""),
            end_card_text=data.get("end_card_text", "Part 2"),
            logline=data.get("logline", ""),
            look=data.get("look", ""),
            characters=chars,
            places=places,
            shots=shots,
            sound_notes=list(data.get("sound_notes", [])),
            edit_notes=list(data.get("edit_notes", [])),
            continuity_checklist=list(data.get("continuity_checklist", [])),
            posting_caption=data.get("posting_caption", ""),
        )


@dataclass
class ShotStatus:
    shot_id: str
    status: str = "pending"  # pending | shooting | done | failed | retaking
    clip_path: str = ""
    attempts: int = 0
    prompt: str = ""
    reference_images: List[str] = field(default_factory=list)
    reference_voices: List[Dict[str, str]] = field(default_factory=list)
    error: str = ""
    qc: Optional[Dict[str, Any]] = None
