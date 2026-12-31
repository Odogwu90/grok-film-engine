"""Cast portrait and location reference image generation + approval contact sheets."""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional

from PIL import Image, ImageDraw, ImageFont

from .config import safe_print
from .models import Character, Place, Script
from .xai_client import XAIClient


def build_character_prompt(char: Character, look: str) -> str:
    base_look = look or "Cinematic film still, 35mm lens, natural skin tones, soft daylight, realistic face."
    return (
        f"Portrait photograph of {char.name}: {char.description}. "
        f"Medium close-up from chest up, looking naturally toward the camera, clear well-lit face, "
        f"neutral uncluttered background, sharp focus on eyes and facial features, exact outfit visible. "
        f"{base_look} No text, no watermark."
    )


def build_place_prompt(place: Place, look: str) -> str:
    base_look = look or "Cinematic film still, 35mm lens, warm daylight, realistic architecture."
    return (
        f"Establishing location photograph of {place.name}: {place.description}. "
        f"Empty set with no people in the foreground, clean architectural framing, vertical 9:16 composition. "
        f"{base_look} No text, no watermark."
    )


def make_contact_sheet(
    items: List[tuple[str, Path]],
    out_path: Path,
    font_file: str = "",
    thumb_w: int = 360,
    thumb_h: int = 640,
) -> Optional[Path]:
    """Create a labelled grid image of generated portraits or locations."""
    valid = [(name, p) for name, p in items if p.exists()]
    if not valid:
        return None
    cols = min(3, len(valid))
    rows = (len(valid) + cols - 1) // cols
    pad = 20
    label_h = 46
    sheet_w = cols * thumb_w + (cols + 1) * pad
    sheet_h = rows * (thumb_h + label_h) + (rows + 1) * pad
    sheet = Image.new("RGB", (sheet_w, sheet_h), (18, 20, 26))
    draw = ImageDraw.Draw(sheet)
    try:
        font = ImageFont.truetype(font_file, 26) if font_file else ImageFont.load_default()
    except Exception:
        font = ImageFont.load_default()

    for idx, (label, img_path) in enumerate(valid):
        r, c = divmod(idx, cols)
        x = pad + c * (thumb_w + pad)
        y = pad + r * (thumb_h + label_h + pad)
        with Image.open(img_path) as im:
            im_rgb = im.convert("RGB")
            im_rgb.thumbnail((thumb_w, thumb_h), Image.Resampling.LANCZOS)
            ox = x + (thumb_w - im_rgb.width) // 2
            oy = y + (thumb_h - im_rgb.height) // 2
            sheet.paste(im_rgb, (ox, oy))
        draw.text((x + 8, y + thumb_h + 8), label, fill=(245, 245, 245), font=font)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path, quality=90)
    return out_path


def generate_cast_and_places(
    script: Script,
    refs_dir: Path,
    client: XAIClient,
    cfg: Dict,
    overwrite: bool = False,
) -> Dict[str, str]:
    """Generate one portrait per character and one reference image per place."""
    refs_dir.mkdir(parents=True, exist_ok=True)
    ar = cfg.get("generation", {}).get("image_aspect_ratio", "9:16")
    font_file = cfg.get("cut", {}).get("font_file", "")
    created: Dict[str, str] = {}

    char_items: List[tuple[str, Path]] = []
    for char in script.characters:
        out_p = refs_dir / f"char_{char.slug}.png"
        if overwrite or not out_p.exists():
            safe_print(f"[cast] Generating portrait: {char.name} -> {out_p.name}")
            prompt = build_character_prompt(char, script.look)
            client.generate_image(prompt, out_p, aspect_ratio=ar, label=char.slug)
        char.ref_image = str(out_p)
        created[f"char:{char.name}"] = str(out_p)
        char_items.append((char.name, out_p))

    place_items: List[tuple[str, Path]] = []
    for place in script.places:
        out_p = refs_dir / f"place_{place.slug}.png"
        if overwrite or not out_p.exists():
            safe_print(f"[cast] Generating location: {place.name} -> {out_p.name}")
            prompt = build_place_prompt(place, script.look)
            client.generate_image(prompt, out_p, aspect_ratio=ar, label=place.slug)
        place.ref_image = str(out_p)
        created[f"place:{place.name}"] = str(out_p)
        place_items.append((place.name, out_p))

    make_contact_sheet(char_items, refs_dir / "cast_sheet.jpg", font_file=font_file)
    make_contact_sheet(place_items, refs_dir / "places_sheet.jpg", font_file=font_file)
    return created


def regenerate_single_ref(
    script: Script,
    refs_dir: Path,
    client: XAIClient,
    cfg: Dict,
    target_name: str,
    extra_note: str = "",
) -> Path:
    """Regenerate one character portrait or place image by name or slug."""
    target_low = target_name.strip().lower()
    ar = cfg.get("generation", {}).get("image_aspect_ratio", "9:16")
    font_file = cfg.get("cut", {}).get("font_file", "")

    for char in script.characters:
        if char.name.lower() == target_low or char.slug.lower() == target_low:
            out_p = refs_dir / f"char_{char.slug}.png"
            prompt = build_character_prompt(char, script.look)
            if extra_note:
                prompt += f" Extra direction: {extra_note.strip()}."
            safe_print(f"[cast] Regenerating portrait: {char.name}")
            client.generate_image(prompt, out_p, aspect_ratio=ar, label=char.slug)
            char.ref_image = str(out_p)
            make_contact_sheet(
                [(c.name, Path(c.ref_image)) for c in script.characters if c.ref_image],
                refs_dir / "cast_sheet.jpg",
                font_file=font_file,
            )
            return out_p

    for place in script.places:
        if place.name.lower() == target_low or place.slug.lower() == target_low:
            out_p = refs_dir / f"place_{place.slug}.png"
            prompt = build_place_prompt(place, script.look)
            if extra_note:
                prompt += f" Extra direction: {extra_note.strip()}."
            safe_print(f"[cast] Regenerating location: {place.name}")
            client.generate_image(prompt, out_p, aspect_ratio=ar, label=place.slug)
            place.ref_image = str(out_p)
            make_contact_sheet(
                [(p.name, Path(p.ref_image)) for p in script.places if p.ref_image],
                refs_dir / "places_sheet.jpg",
                font_file=font_file,
            )
            return out_p

    raise ValueError(f"No character or place matching '{target_name}' found in script.")
