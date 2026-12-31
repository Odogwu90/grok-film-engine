"""Prompt builder and parallel reference-to-video shooter for grok-imagine-video-1.5."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .config import BudgetExceededError, safe_print
from .models import Character, Place, Script, Shot
from .xai_client import XAIClient


def build_shot_request(
    shot: Shot,
    script: Script,
    retake_note: str = "",
) -> Tuple[str, List[str], List[str], List[Dict[str, str]]]:
    """Build (prompt, ref_image_paths, voice_ids, voice_meta) for one shot.

    Tags reference images as <IMAGE_0>, <IMAGE_1>, ... and preset voices as
    <AUDIO_0>, <AUDIO_1>, <AUDIO_2> (max 3 voices per xAI API spec).
    """
    char_by_name: Dict[str, Character] = {c.name: c for c in script.characters}
    place_by_name: Dict[str, Place] = {p.name: p for p in script.places}

    ref_paths: List[str] = []
    img_tags: Dict[str, str] = {}

    # 1. Attach character portraits first
    for cname in shot.characters:
        c = char_by_name.get(cname)
        if c and c.ref_image and Path(c.ref_image).exists() and len(ref_paths) < 14:
            tag = f"<IMAGE_{len(ref_paths)}>"
            ref_paths.append(c.ref_image)
            img_tags[cname] = tag

    # 2. Attach scene location image
    place_tag = ""
    if shot.place and shot.place in place_by_name:
        pl = place_by_name[shot.place]
        if pl.ref_image and Path(pl.ref_image).exists() and len(ref_paths) < 14:
            place_tag = f"<IMAGE_{len(ref_paths)}>"
            ref_paths.append(pl.ref_image)

    # 3. Attach up to 3 speaker voices (<AUDIO_0> .. <AUDIO_2>)
    voice_ids: List[str] = []
    voice_meta: List[Dict[str, str]] = []
    audio_tags: Dict[str, str] = {}
    for dl in shot.dialogue:
        c = char_by_name.get(dl.speaker)
        vid = (c.voice_id if c and c.voice_id else "").lower()
        if dl.speaker not in audio_tags and vid and len(voice_ids) < 3:
            atag = f"<AUDIO_{len(voice_ids)}>"
            voice_ids.append(vid)
            audio_tags[dl.speaker] = atag
            voice_meta.append({"speaker": dl.speaker, "voice_id": vid, "tag": atag})

    # 4. Assemble structured director's prompt
    parts: List[str] = []
    if place_tag:
        parts.append(f"Setting: {shot.scene_title} matching the location in {place_tag}.")
    elif shot.scene_title:
        parts.append(f"Setting: {shot.scene_title}.")

    if img_tags:
        cast_desc = ", ".join(f"{name} from {tag}" for name, tag in img_tags.items())
        parts.append(
            f"Characters in this shot (keep faces, hair, and clothing strictly faithful to their reference images): {cast_desc}."
        )

    if shot.continuity_notes:
        parts.append("Continuity: " + " ".join(shot.continuity_notes))

    if shot.angles:
        angle_lines = [
            f"{a.start:g}-{a.end:g}s: {a.description}" for a in shot.angles
        ]
        parts.append("Timed camera angles (hard cuts between angles): " + " | ".join(angle_lines) + ".")
    elif shot.title:
        parts.append(f"Action: {shot.title}.")

    if shot.dialogue:
        dlg_bits = []
        for dl in shot.dialogue:
            vref = f" using voice {audio_tags[dl.speaker]}" if dl.speaker in audio_tags else ""
            dir_txt = f" ({dl.direction})" if dl.direction else ""
            dlg_bits.append(f'{dl.speaker}{vref}{dir_txt} says clearly with natural lip-sync: "{dl.text}"')
        parts.append("Dialogue (spoken clearly in Nigerian English accent, exact words): " + " ".join(dlg_bits))
    else:
        parts.append("No spoken dialogue; natural ambient room sound only.")

    parts.append("Keep physical gestures simple and natural; avoid distorted hands or morphing props.")

    if retake_note:
        parts.append(f"Retake correction: {retake_note}")

    if script.look:
        parts.append(script.look)

    prompt = " ".join(parts)
    return prompt, ref_paths, voice_ids, voice_meta


def shoot_single_shot(
    shot: Shot,
    script: Script,
    clips_dir: Path,
    client: XAIClient,
    cfg: Dict[str, Any],
    retake_note: str = "",
) -> Dict[str, Any]:
    """Shoot one shot and return metadata dict."""
    clips_dir.mkdir(parents=True, exist_ok=True)
    prompt, ref_paths, voice_ids, voice_meta = build_shot_request(shot, script, retake_note=retake_note)
    gen_cfg = cfg["generation"]
    dur = shot.duration or int(gen_cfg.get("default_shot_duration", 8))
    dur = min(dur, int(gen_cfg.get("max_shot_duration", 15)))
    out_path = clips_dir / f"{shot.id}.mp4"

    safe_print(f"[shoot] {shot.id} ({dur}s, {len(ref_paths)} refs, {len(voice_ids)} voices): {shot.title}")
    client.generate_video(
        prompt=prompt,
        reference_image_paths=ref_paths,
        voice_ids=voice_ids,
        duration=dur,
        out_path=out_path,
        aspect_ratio=gen_cfg.get("aspect_ratio", "9:16"),
        resolution=gen_cfg.get("video_resolution", "720p"),
        label=shot.id,
    )
    return {
        "shot_id": shot.id,
        "clip_path": str(out_path),
        "duration": dur,
        "prompt": prompt,
        "reference_images": ref_paths,
        "reference_voices": voice_meta,
    }


def shoot_all_shots(
    script: Script,
    clips_dir: Path,
    client: XAIClient,
    cfg: Dict[str, Any],
    only_shot_ids: Optional[List[str]] = None,
    overwrite: bool = False,
    on_shot_done: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Dict[str, Dict[str, Any]]:
    """Shoot all (or selected) shots in parallel with concurrency limit and budget protection."""
    clips_dir.mkdir(parents=True, exist_ok=True)
    shots_to_run = [
        s for s in script.shots
        if (only_shot_ids is None or s.id in only_shot_ids)
        and (overwrite or not (clips_dir / f"{s.id}.mp4").exists())
    ]

    results: Dict[str, Dict[str, Any]] = {}
    # Record already-existing clips if skipped
    for s in script.shots:
        p = clips_dir / f"{s.id}.mp4"
        if p.exists() and s not in shots_to_run:
            prompt, ref_paths, _, voice_meta = build_shot_request(s, script)
            results[s.id] = {
                "shot_id": s.id,
                "clip_path": str(p),
                "duration": s.duration,
                "prompt": prompt,
                "reference_images": ref_paths,
                "reference_voices": voice_meta,
                "skipped_existing": True,
            }

    if not shots_to_run:
        return results

    # Pre-check budget before launching parallel workers so we fail cleanly before overspending
    if client.cost and not client.is_mock:
        price_per_s = float(cfg["pricing"].get("video_per_second_usd", 0.14))
        total_est = sum(min(s.duration, int(cfg["generation"].get("max_shot_duration", 15))) * price_per_s for s in shots_to_run)
        if client.cost.max_usd > 0 and (client.cost.spent_usd + total_est) > client.cost.max_usd:
            safe_print(
                f"[shoot] Warning: {len(shots_to_run)} shots estimated at ${total_est:.2f} "
                f"exceeds remaining budget ${client.cost.remaining():.2f}. Running sequentially until cap."
            )
            max_workers = 1
        else:
            max_workers = max(1, int(cfg["generation"].get("concurrency", 3)))
    else:
        max_workers = max(1, int(cfg["generation"].get("concurrency", 3)))

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = {
            pool.submit(shoot_single_shot, s, script, clips_dir, client, cfg): s
            for s in shots_to_run
        }
        for fut in as_completed(futs):
            shot = futs[fut]
            try:
                meta = fut.result()
                results[shot.id] = meta
                if on_shot_done:
                    on_shot_done(meta)
            except BudgetExceededError:
                # Cancel remaining unstarted futures cleanly
                for f in futs:
                    f.cancel()
                raise
            except Exception as exc:
                safe_print(f"[shoot] ERROR on {shot.id}: {exc}")
                results[shot.id] = {"shot_id": shot.id, "error": str(exc)}
                if on_shot_done:
                    on_shot_done(results[shot.id])

    return results
