"""Tight-cut FFmpeg editor: trims dead heads/tails using speech timestamps, hard cuts,
1080x1920 30 fps, 0-3s hook box, ASS burned-in subtitles, Part N end card,
optional ducked music bed (-18 dB), loudnorm -14 LUFS, contact sheet + report.json.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont

from .config import safe_print
from .models import Script, Shot
from .qc import ffprobe_clip


def compute_trim_window(
    shot: Shot,
    duration: float,
    transcript_segs: List[Dict[str, Any]],
    cfg: Dict[str, Any],
) -> Tuple[float, float]:
    """Compute gentle tight-cut (in_sec, out_sec) window for one clip.

    - Keeps >= 0.4 s padding around speech.
    - Never cuts a clip below (planned_duration - 1.5 s) (capped at actual clip duration).
    - Never trims silent/no-dialogue shots below 5.0 s (capped at actual clip duration).
    """
    cut_cfg = cfg.get("cut", {})
    head_pad = max(0.4, float(cut_cfg.get("head_pad_seconds", 0.45)))
    tail_pad = max(0.4, float(cut_cfg.get("tail_pad_seconds", 0.45)))
    max_trim = float(cut_cfg.get("max_trim_from_planned_seconds", 1.5))
    min_nd = max(5.0, float(cut_cfg.get("min_non_dialogue_seconds", 5.0)))
    max_nd = max(min_nd, float(cut_cfg.get("max_non_dialogue_seconds", 7.0)))

    if duration <= 0.5:
        return 0.0, max(0.5, duration)

    planned = float(shot.duration or duration)
    min_keep = min(duration, max(1.5, planned - max_trim))

    # Silent / non-dialogue shots: ignore Whisper hallucinations and keep >= 5.0 s
    if shot.silent_intended or not shot.dialogue:
        keep = min(duration, max(min_nd, min(max_nd, min_keep)))
        return 0.0, round(keep, 2)

    # Collect all speech timestamps
    words = []
    for seg in transcript_segs:
        if seg.get("words"):
            words.extend(seg["words"])
        elif seg.get("text"):
            words.append({"start": seg.get("start", 0.0), "end": seg.get("end", duration), "word": seg["text"]})

    is_hook = shot.index == 1 or "HOOK" in [t.upper() for t in shot.tags]

    if words:
        first_t = min(float(w["start"]) for w in words)
        last_t = max(float(w["end"]) for w in words)
        in_t = 0.0 if is_hook else max(0.0, first_t - head_pad)
        out_t = min(duration, last_t + tail_pad)
        # Enforce minimum kept duration (never cut below planned - 1.5 s)
        if (out_t - in_t) < min_keep:
            deficit = min_keep - (out_t - in_t)
            if is_hook:
                out_t = min(duration, in_t + min_keep)
            else:
                # Expand toward head first (up to half deficit), then tail, then remaining head
                add_head = min(in_t, deficit * 0.5)
                in_t -= add_head
                deficit -= add_head
                add_tail = min(duration - out_t, deficit)
                out_t += add_tail
                deficit -= add_tail
                if deficit > 0:
                    in_t = max(0.0, in_t - deficit)
        return round(in_t, 2), round(out_t, 2)

    # Dialogue shot without Whisper transcript: keep at least min_keep
    return 0.0, round(max(min_keep, duration - 0.15), 2)


def _format_ass_time(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = seconds % 60.0
    return f"{h}:{m:02d}:{s:05.2f}"


def _wrap_ass_text(text: str, max_chars: int = 34) -> str:
    r"""Wrap subtitle text cleanly into at most 2 lines using ASS \N line break."""
    words = text.strip().split()
    if not words:
        return ""
    if len(text) <= max_chars:
        return text.strip()
    lines: List[str] = []
    cur = ""
    for w in words:
        cand = f"{cur} {w}".strip()
        if len(cand) <= max_chars or not cur:
            cur = cand
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return "\\N".join(lines[:3])


def build_subtitle_events(
    shot: Shot,
    seg_timeline_start: float,
    trim_in: float,
    trim_out: float,
    transcript_segs: List[Dict[str, Any]],
) -> List[Tuple[float, float, str]]:
    """Build (global_start, global_end, text) subtitle cues from Whisper words or scripted lines."""
    if shot.silent_intended or not shot.dialogue:
        return []
    cues: List[Tuple[float, float, str]] = []
    seg_dur = max(0.1, trim_out - trim_in)

    def to_global(local_t: float) -> float:
        clamped = max(trim_in, min(trim_out, local_t))
        return round(seg_timeline_start + (clamped - trim_in), 2)

    # Flatten words from Whisper
    words = []
    for seg in transcript_segs:
        for w in seg.get("words") or []:
            wt = str(w.get("word", "")).strip()
            if wt:
                words.append((wt, float(w["start"]), float(w["end"])))

    if words:
        # Group words into punchy subtitle chunks (~7 words or pause > 0.45s or sentence end)
        chunk: List[Tuple[str, float, float]] = []
        for idx, (wt, ws, we) in enumerate(words):
            if we <= trim_in or ws >= trim_out:
                continue
            chunk.append((wt, ws, we))
            next_gap = (words[idx + 1][1] - we) if idx + 1 < len(words) else 99.0
            ends_sent = wt.endswith((".", "!", "?", "…"))
            if len(chunk) >= 7 or next_gap > 0.45 or ends_sent:
                txt = " ".join(c[0] for c in chunk)
                g_start = to_global(chunk[0][1])
                g_end = max(g_start + 0.35, to_global(chunk[-1][2]))
                cues.append((g_start, min(seg_timeline_start + seg_dur, g_end), txt))
                chunk = []
        if chunk:
            txt = " ".join(c[0] for c in chunk)
            g_start = to_global(chunk[0][1])
            g_end = max(g_start + 0.35, to_global(chunk[-1][2]))
            cues.append((g_start, min(seg_timeline_start + seg_dur, g_end), txt))
        return cues

    # Fallback when Whisper is not available: distribute scripted dialogue evenly across the trimmed clip
    if shot.dialogue:
        n = len(shot.dialogue)
        slot = seg_dur / max(1, n)
        for i, dl in enumerate(shot.dialogue):
            g_start = round(seg_timeline_start + i * slot + 0.15, 2)
            g_end = round(seg_timeline_start + (i + 1) * slot - 0.1, 2)
            if g_end > g_start:
                cues.append((g_start, g_end, dl.text))
    return cues


def generate_ass_file(
    ass_path: Path,
    hook_caption: str,
    hook_duration: float,
    cues: List[Tuple[float, float, str]],
    font_name: str,
    width: int = 1080,
    height: int = 1920,
) -> Path:
    """Write an ASS subtitle file with top hook box (0-3s) and centred white outlined subtitles."""
    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        f"PlayResX: {width}\n"
        f"PlayResY: {height}\n"
        "WrapStyle: 0\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Sub,{font_name},62,&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,5,2,2,80,80,380,1\n"
        f"Style: Hook,{font_name},64,&H00000000,&H00000000,&H00FFFFFF,&H00FFFFFF,-1,0,0,0,100,100,0,0,3,22,0,8,70,70,170,1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    lines = [header]
    if hook_caption.strip():
        hook_wrapped = _wrap_ass_text(hook_caption.strip(), max_chars=28)
        lines.append(
            f"Dialogue: 1,{_format_ass_time(0.0)},{_format_ass_time(hook_duration)},Hook,,0,0,0,,{hook_wrapped}\n"
        )
    for g_start, g_end, txt in cues:
        clean = txt.replace("{", "").replace("}", "")
        wrapped = _wrap_ass_text(clean, max_chars=34)
        lines.append(
            f"Dialogue: 0,{_format_ass_time(g_start)},{_format_ass_time(g_end)},Sub,,0,0,0,,{wrapped}\n"
        )
    ass_path.write_text("".join(lines), encoding="utf-8")
    return ass_path


def _render_end_card(
    out_mp4: Path,
    text: str,
    duration: float,
    width: int,
    height: int,
    fps: int,
    font_file: str,
    crf: int,
    audio_bitrate: str,
) -> Path:
    """Render a crisp black end card ('Part N') with silent stereo audio."""
    # Keep text ASCII/BMP safe so standard fonts never draw missing-glyph boxes
    clean_text = re.sub(r"[\U00010000-\U0010ffff]", "", text).strip() or "Part 2"
    img = Image.new("RGB", (width, height), (0, 0, 0))
    draw = ImageDraw.Draw(img)
    try:
        fnt = ImageFont.truetype(font_file, 116) if font_file else ImageFont.load_default()
    except Exception:
        fnt = ImageFont.load_default()
    bb = draw.textbbox((0, 0), clean_text, font=fnt)
    tw, th = bb[2] - bb[0], bb[3] - bb[1]
    draw.text(((width - tw) / 2 - bb[0], (height - th) / 2 - bb[1]), clean_text, font=fnt, fill=(255, 255, 255))
    png_path = out_mp4.with_suffix(".png")
    img.save(png_path)
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y",
            "-loop", "1", "-i", str(png_path),
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
            "-t", f"{duration:.2f}",
            "-vf", f"fps={fps},format=yuv420p",
            "-c:v", "libx264", "-crf", str(crf), "-c:a", "aac", "-b:a", audio_bitrate,
            "-shortest", str(out_mp4),
        ],
        check=True,
    )
    return out_mp4


def _find_music_track(music_folder: str) -> Optional[Path]:
    if not music_folder:
        return None
    p = Path(music_folder)
    if not p.exists() or not p.is_dir():
        return None
    for ext in ("*.mp3", "*.wav", "*.m4a", "*.ogg", "*.flac"):
        matches = sorted(p.glob(ext))
        if matches:
            return matches[0]
    return None


def make_final_contact_sheet(video_path: Path, out_jpg: Path, duration: float) -> Optional[Path]:
    """Generate a 4x3 thumbnail contact sheet from the final MP4."""
    if duration <= 0.5:
        return None
    n = 12
    step = max(0.2, duration / (n + 1))
    tmp_dir = out_jpg.parent / "_sheet_frames"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    thumbs: List[Image.Image] = []
    for i in range(n):
        t = round(min(duration - 0.1, (i + 1) * step), 2)
        fp = tmp_dir / f"f{i:02d}.jpg"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-ss", str(t), "-i", str(video_path), "-frames:v", "1", "-q:v", "3", str(fp)],
            check=False,
        )
        if fp.exists():
            with Image.open(fp) as im:
                im_c = im.convert("RGB")
                im_c.thumbnail((270, 480), Image.Resampling.LANCZOS)
                thumbs.append(im_c)
    if not thumbs:
        return None
    cols, rows = 4, (len(thumbs) + 3) // 4
    tw, th = thumbs[0].size
    sheet = Image.new("RGB", (cols * tw, rows * th), (12, 12, 16))
    for idx, im in enumerate(thumbs):
        r, c = divmod(idx, cols)
        sheet.paste(im, (c * tw, r * th))
    sheet.save(out_jpg, quality=88)
    return out_jpg


def build_final_cut(
    script: Script,
    clips_dir: Path,
    work_dir: Path,
    out_mp4: Path,
    qc_summary: Optional[Dict[str, Any]],
    cost_dict: Dict[str, Any],
    cfg: Dict[str, Any],
) -> Dict[str, Any]:
    """Assemble the tight cut, burn hook + subtitles, optionally mix ducked music, loudnorm -14 LUFS."""
    work_dir.mkdir(parents=True, exist_ok=True)
    out_mp4.parent.mkdir(parents=True, exist_ok=True)

    cut_cfg = cfg["cut"]
    width = int(cut_cfg.get("width", 1080))
    height = int(cut_cfg.get("height", 1920))
    fps = int(cut_cfg.get("fps", 30))
    crf = int(cut_cfg.get("crf", 18))
    preset = str(cut_cfg.get("preset", "medium"))
    abitrate = str(cut_cfg.get("audio_bitrate", "192k"))
    hook_dur = float(cut_cfg.get("hook_duration_seconds", 3.0))
    end_dur = float(cut_cfg.get("end_card_duration_seconds", 1.2))
    lufs = float(cut_cfg.get("target_lufs", -14.0))
    duck_db = float(cut_cfg.get("music_duck_db", -18.0))
    font_name = cut_cfg.get("font_name") or "DejaVu Sans"
    font_file = cut_cfg.get("font_file") or ""

    qc_shots = (qc_summary or {}).get("shots", {})

    seg_files: List[Path] = []
    timeline_t = 0.0
    all_cues: List[Tuple[float, float, str]] = []
    cut_plan: List[Dict[str, Any]] = []

    for i, shot in enumerate(script.shots):
        clip_p = clips_dir / f"{shot.id}.mp4"
        if not clip_p.exists():
            safe_print(f"[cut] Warning: missing {clip_p}, skipping.")
            continue
        probe = ffprobe_clip(clip_p)
        dur = float(probe.get("duration") or 0.0)
        if dur <= 0.2:
            continue
        tr_segs = qc_shots.get(shot.id, {}).get("transcript", [])
        in_t, out_t = compute_trim_window(shot, dur, tr_segs, cfg)
        seg_dur = round(max(0.3, out_t - in_t), 3)
        fo = max(0.0, round(seg_dur - 0.05, 3))
        seg_out = work_dir / f"seg_{i:02d}_{shot.id}.mp4"

        vf = (
            f"scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},fps={fps},setsar=1,format=yuv420p"
        )
        if probe.get("has_audio"):
            cmd = [
                "ffmpeg", "-v", "error", "-y",
                "-ss", f"{in_t:.2f}", "-to", f"{out_t:.2f}", "-i", str(clip_p),
                "-vf", vf,
                "-af", f"aresample=48000,aformat=channel_layouts=stereo,afade=t=in:st=0:d=0.02,afade=t=out:st={fo}:d=0.05",
                "-c:v", "libx264", "-crf", str(crf), "-preset", preset,
                "-c:a", "aac", "-b:a", abitrate,
                str(seg_out),
            ]
        else:
            cmd = [
                "ffmpeg", "-v", "error", "-y",
                "-ss", f"{in_t:.2f}", "-to", f"{out_t:.2f}", "-i", str(clip_p),
                "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
                "-vf", vf,
                "-c:v", "libx264", "-crf", str(crf), "-preset", preset,
                "-c:a", "aac", "-b:a", abitrate, "-shortest",
                str(seg_out),
            ]
        subprocess.run(cmd, check=True)
        seg_files.append(seg_out)

        cues = build_subtitle_events(shot, timeline_t, in_t, out_t, tr_segs)
        all_cues.extend(cues)
        cut_plan.append({
            "shot_id": shot.id,
            "source_duration": dur,
            "trim_in": in_t,
            "trim_out": out_t,
            "kept_duration": seg_dur,
            "timeline_start": round(timeline_t, 2),
            "subtitle_count": len(cues),
        })
        timeline_t += seg_dur

    if not seg_files:
        raise RuntimeError("No valid video clips found to assemble final cut.")

    story_end = round(timeline_t, 2)

    # End card ("Part N")
    end_card_mp4 = work_dir / "seg_endcard.mp4"
    _render_end_card(
        end_card_mp4,
        script.end_card_text or f"Part {script.part_number + 1}",
        end_dur, width, height, fps, font_file, crf, abitrate,
    )
    seg_files.append(end_card_mp4)

    # Optional channel outro (e.g. branding/untold_lives_outro.mp4) appended after Part N end card
    outro_used: Optional[Path] = None
    outro_raw = str(cut_cfg.get("outro_path", "") or "").strip()
    if outro_raw:
        outro_cand = Path(outro_raw)
        if outro_cand.exists() and outro_cand.is_file():
            outro_seg = work_dir / "seg_outro.mp4"
            outro_vf = (
                f"scale={width}:{height}:force_original_aspect_ratio=increase,"
                f"crop={width}:{height},fps={fps},setsar=1,format=yuv420p"
            )
            subprocess.run(
                [
                    "ffmpeg", "-v", "error", "-y",
                    "-i", str(outro_cand.resolve()),
                    "-vf", outro_vf,
                    "-af", "aresample=48000,aformat=channel_layouts=stereo",
                    "-c:v", "libx264", "-crf", str(crf), "-preset", preset,
                    "-c:a", "aac", "-b:a", abitrate,
                    str(outro_seg),
                ],
                check=True,
            )
            seg_files.append(outro_seg)
            outro_used = outro_cand.resolve()

    # Concat with hard cuts (relative filenames inside work_dir for Windows safety)
    concat_txt = work_dir / "concat.txt"
    concat_txt.write_text(
        "".join(f"file '{p.name}'\n" for p in seg_files),
        encoding="utf-8",
    )
    joined_mp4 = work_dir / "joined.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", "concat.txt", "-c", "copy", "joined.mp4"],
        cwd=str(work_dir),
        check=True,
    )

    # ASS subtitles + hook box
    ass_path = work_dir / "subs.ass"
    generate_ass_file(ass_path, script.hook_caption, hook_dur, all_cues, font_name, width=width, height=height)

    # Burn subtitles + optional ducked music bed + loudnorm -14 LUFS
    music_track = _find_music_track(cut_cfg.get("music_folder", ""))
    final_abs = out_mp4.resolve()
    if music_track:
        safe_print(f"[cut] Mixing music bed: {music_track.name} (ducked {duck_db} dB)")
        fade_start = max(0.0, story_end - 0.8)
        af_complex = (
            f"[0:a]aresample=48000,aformat=channel_layouts=stereo[voice];"
            f"[1:a]aresample=48000,aformat=channel_layouts=stereo,volume={duck_db}dB,"
            f"afade=t=out:st={fade_start:.2f}:d=0.8[bgm];"
            f"[voice][bgm]amix=inputs=2:duration=first:dropout_transition=2,"
            f"loudnorm=I={lufs}:TP=-1.5:LRA=11[aout]"
        )
        subprocess.run(
            [
                "ffmpeg", "-v", "error", "-y",
                "-i", "joined.mp4",
                "-stream_loop", "-1", "-i", str(music_track.resolve()),
                "-vf", "ass=subs.ass",
                "-filter_complex", af_complex,
                "-map", "0:v", "-map", "[aout]",
                "-c:v", "libx264", "-crf", str(crf), "-preset", preset, "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", abitrate, "-movflags", "+faststart",
                str(final_abs),
            ],
            cwd=str(work_dir),
            check=True,
        )
    else:
        subprocess.run(
            [
                "ffmpeg", "-v", "error", "-y",
                "-i", "joined.mp4",
                "-vf", "ass=subs.ass",
                "-af", f"loudnorm=I={lufs}:TP=-1.5:LRA=11",
                "-c:v", "libx264", "-crf", str(crf), "-preset", preset, "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", abitrate, "-movflags", "+faststart",
                str(final_abs),
            ],
            cwd=str(work_dir),
            check=True,
        )

    final_probe = ffprobe_clip(final_abs)
    sheet_path = final_abs.parent / "contact_sheet.jpg"
    make_final_contact_sheet(final_abs, sheet_path, float(final_probe.get("duration") or 0.0))

    report = {
        "title": script.title,
        "hook_caption": script.hook_caption,
        "end_card_text": script.end_card_text,
        "final_mp4": str(final_abs),
        "contact_sheet": str(sheet_path) if sheet_path.exists() else "",
        "music_used": str(music_track) if music_track else None,
        "outro_used": str(outro_used) if outro_used else None,
        "story_duration_seconds": story_end,
        "final_probe": final_probe,
        "subtitle_cues_count": len(all_cues),
        "cut_plan": cut_plan,
        "cost": cost_dict,
        "qc_summary": {
            "total_shots": (qc_summary or {}).get("total_shots", len(script.shots)),
            "passed_shots": (qc_summary or {}).get("passed_shots", 0),
            "failed_shots": (qc_summary or {}).get("failed_shots", []),
            "retakes_performed": (qc_summary or {}).get("retakes_performed", []),
            "whisper_available": (qc_summary or {}).get("whisper_available", False),
        },
    }
    report_path = final_abs.parent / "report.json"
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    safe_print(f"[cut] Done: {final_abs} ({final_probe.get('duration')}s, {len(all_cues)} subtitle cues)")
    return report
