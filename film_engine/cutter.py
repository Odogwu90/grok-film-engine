"""Tight-cut FFmpeg editor: trims dead heads/tails using speech timestamps, hard cuts,
1080x1920 30 fps, no on-screen hook caption, ASS burned-in subtitles, Part N end card,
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
    show_hook: bool = False,
) -> Path:
    """Write an ASS subtitle file with centred white outlined dialogue subtitles.

    The on-screen opening hook caption is OFF by default (owner, 1 Jan 2027: it spoiled the story).
    It is only written when show_hook=True (config cut.hook_caption)."""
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
    if show_hook and hook_caption.strip():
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


DEFAULT_GRADE_FILTER = (
    "eq=contrast=1.06:saturation=1.07:gamma=0.98,"
    "colorbalance=rs=0.02:bs=-0.02:rh=0.02:bh=-0.02,"
    "vignette=angle=PI/5"
)


def _frame_count(path: Path) -> int:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets", "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True,
    ).stdout.strip()
    try:
        return int(out.split(",")[0])
    except ValueError:
        return 0


def resolve_music_track(music_cfg: Dict[str, Any], cut_cfg: Dict[str, Any]) -> Optional[Path]:
    """Signature theme by default; a track dropped in music/ overrides it; music.enabled=false disables."""
    if not music_cfg.get("enabled", True):
        return None
    folder_track = _find_music_track(cut_cfg.get("music_folder", ""))
    if folder_track:
        return folder_track
    default = str(music_cfg.get("default", "") or "").strip()
    if default:
        p = Path(default)
        if not p.is_absolute() and not p.exists():
            from .config import ENGINE_ROOT
            p = ENGINE_ROOT / default
        if p.exists():
            return p.resolve()
    return None


DEFAULT_WATERMARK: Dict[str, Any] = {
    "enabled": True,
    "text": "The Untold Lives",
    "opacity": 0.58,
    "font_size": 38,
    "margin_top": 170,
    "margin_right": 48,
    "shadow": True,
}


def _watermark_font(wm_cfg: Dict[str, Any]) -> Optional[Path]:
    """Bold font for the page watermark: Windows Arial Bold first, then Linux fallbacks."""
    import os
    import platform
    cands: List[Path] = []
    if wm_cfg.get("font_file"):
        cands.append(Path(str(wm_cfg["font_file"])))
    if platform.system() == "Windows":
        win = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        cands += [win / "arialbd.ttf", win / "segoeuib.ttf", win / "calibrib.ttf"]
    cands += [
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        Path("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
        Path("/usr/share/fonts/truetype/freefont/FreeSansBold.ttf"),
    ]
    for c in cands:
        if c.is_file():
            return c
    return None


def watermark_filter(wm_cfg: Optional[Dict[str, Any]], work_dir: Path, story_end: float,
                     width: int = 1080, height: int = 1920) -> str:
    """ffmpeg drawtext filter for the page watermark "The Untold Lives" (owner rule, 1 Jan 2027).

    Small white bold text, ~58% opacity, soft shadow, top-right with safe margins, shown only on the
    story shots (t < story_end): never on the teaser/THE END card or the Untold Lives outro.
    Applied once, in the final finish (finish_joined), so joined episodes never get it twice.
    Returns "" when disabled or when no font is found."""
    import shutil
    cfg = dict(DEFAULT_WATERMARK)
    cfg.update(wm_cfg or {})
    if not cfg.get("enabled", True) or not str(cfg.get("text", "")).strip():
        return ""
    font = _watermark_font(cfg)
    if font is None:
        safe_print("[cut] Watermark skipped: no bold font found")
        return ""
    local_font = Path(work_dir) / ("wm_font" + font.suffix)
    if not local_font.exists():
        shutil.copyfile(font, local_font)
    text_file = Path(work_dir) / "wm_text.txt"
    text_file.write_text(str(cfg["text"]).strip(), encoding="utf-8")
    scale = float(height) / 1920.0
    size = max(12, int(round(float(cfg.get("font_size", 38)) * scale)))
    top = int(round(float(cfg.get("margin_top", 170)) * scale))
    right = int(round(float(cfg.get("margin_right", 48)) * float(width) / 1080.0))
    op = min(1.0, max(0.0, float(cfg.get("opacity", 0.58))))
    shadow = f":shadowcolor=black@0.45:shadowx=2:shadowy=2" if cfg.get("shadow", True) else ""
    return (
        f"drawtext=fontfile={local_font.name}:textfile={text_file.name}:fontsize={size}:"
        f"fontcolor=white@{op:.2f}{shadow}:x=w-tw-{right}:y={top}:"
        f"enable='lt(t,{float(story_end):.4f})'"
    )


def finish_joined(
    joined_mp4: Path,
    ass_path: Path,
    work_dir: Path,
    final_abs: Path,
    story_end: float,
    card_end: float,
    has_outro: bool,
    music_track: Optional[Path],
    music_cfg: Dict[str, Any],
    fps: int = 30,
    crf: int = 18,
    preset: str = "medium",
    abitrate: str = "192k",
    lufs: float = -14.0,
    swells: Optional[List[Tuple[float, float]]] = None,
    watermark_cfg: Optional[Dict[str, Any]] = None,
    width: int = 1080,
    height: int = 1920,
) -> Dict[str, Any]:
    """Burn ASS onto joined (story + card [+ outro]), mix the signature theme under story + card only,
    normalise that part to -14 LUFS / -1.5 dBTP, then keep the outro with its own sound."""
    from .music_mix import mix_music, normalize_loudness, detect_reveals

    info: Dict[str, Any] = {"story_end": round(story_end, 3), "card_end": round(card_end, 3), "has_outro": has_outro}
    burned = work_dir / "burned.mov"
    # Page watermark "The Untold Lives" on the story shots only (not on the teaser/THE END card or outro).
    wm = watermark_filter(watermark_cfg if watermark_cfg is not None else DEFAULT_WATERMARK, work_dir, story_end, width, height)
    info["watermark"] = (watermark_cfg or DEFAULT_WATERMARK).get("text", DEFAULT_WATERMARK["text"]) if wm else None
    vf_burn = f"ass={ass_path.name}" + ("," + wm if wm else "")
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", joined_mp4.name, "-vf", vf_burn,
         "-c:v", "libx264", "-crf", str(crf), "-preset", preset, "-pix_fmt", "yuv420p", "-r", str(fps),
         "-c:a", "pcm_s24le", "-ar", "48000", "-ac", "2", burned.name],
        cwd=str(work_dir), check=True,
    )
    pre_v = work_dir / "pre_v.mov"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", burned.name, "-t", f"{card_end:.4f}", "-an", "-c:v", "copy", pre_v.name],
        cwd=str(work_dir), check=True,
    )
    dlg = work_dir / "dialogue_card.wav"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", burned.name, "-t", f"{card_end:.4f}", "-vn",
         "-af", f"aresample=48000,apad=whole_dur={card_end:.4f}", "-c:a", "pcm_s24le", dlg.name],
        cwd=str(work_dir), check=True,
    )
    if music_track:
        if swells is None:
            swells = detect_reveals(dlg, story_end) if music_cfg.get("auto_reveal_swells", True) else []
        safe_print(f"[cut] Signature music bed: {Path(music_track).name} (v2 mix, swells {swells})")
        mixed = work_dir / "mix_premixed.wav"
        info["music"] = mix_music(
            dlg, music_track, mixed, story_end, card_end, swells,
            gap_below_speech_db=float(music_cfg.get("gap_below_speech_db", 4.0)),
            duck_threshold=float(music_cfg.get("duck_threshold", 0.02)),
            duck_ratio=float(music_cfg.get("duck_ratio", 4.0)),
            duck_attack_ms=float(music_cfg.get("duck_attack_ms", 150.0)),
            duck_release_ms=float(music_cfg.get("duck_release_ms", 400.0)),
            hook_swell_db=float(music_cfg.get("hook_swell_db", 5.0)),
            reveal_swell_db=float(music_cfg.get("reveal_swell_db", 4.0)),
            cliffhanger_swell_db=float(music_cfg.get("cliffhanger_swell_db", 6.0)),
            fade_in_s=float(music_cfg.get("fade_in_s", 0.5)),
            fade_out_s=float(music_cfg.get("fade_out_s", 1.2)),
        )
    else:
        mixed = dlg
    ln = work_dir / "mix_ln.wav"
    info["loudness"] = normalize_loudness(mixed, ln, target_lufs=lufs, tp=-1.5)
    pre = work_dir / "pre_final.mov"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", pre_v.name, "-i", ln.name, "-map", "0:v", "-map", "1:a",
         "-c:v", "copy", "-c:a", "pcm_s24le", "-shortest", pre.name],
        cwd=str(work_dir), check=True,
    )
    if has_outro:
        outro_seg = work_dir / "seg_outro.mp4"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-i", pre.name, "-i", outro_seg.name,
             "-filter_complex",
             "[0:v]setsar=1[v0];[1:v]setsar=1,fps=" + str(fps) + "[v1];[v0][v1]concat=n=2:v=1:a=0[v];"
             "[0:a]aformat=channel_layouts=stereo:sample_rates=48000[a0];"
             "[1:a]aformat=channel_layouts=stereo:sample_rates=48000[a1];[a0][a1]concat=n=2:v=0:a=1[a]",
             "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-crf", str(crf), "-preset", preset, "-pix_fmt", "yuv420p",
             "-c:a", "aac", "-b:a", abitrate, "-ar", "48000", "-movflags", "+faststart", str(final_abs)],
            cwd=str(work_dir), check=True,
        )
    else:
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-i", pre.name, "-c:v", "copy", "-c:a", "aac", "-b:a", abitrate,
             "-movflags", "+faststart", str(final_abs)],
            cwd=str(work_dir), check=True,
        )
    # Keep the whole file (outro included) at or below -1.5 dBTP; only acts on peaks above the ceiling.
    from .music_mix import loudness_stats
    st = loudness_stats(final_abs)
    if st["true_peak"] > -1.5:
        tmp = work_dir / "peak_safe.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(final_abs), "-c:v", "copy",
                        "-af", "aresample=192000,alimiter=limit=0.822:attack=5:release=50:level=disabled,aresample=48000",
                        "-c:a", "aac", "-b:a", abitrate, "-movflags", "+faststart", str(tmp)], check=True)
        tmp.replace(final_abs)
        info["peak_limited"] = True
    info["final_loudness"] = loudness_stats(final_abs)
    return info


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
    grade_cfg = cfg.get("grade", {}) or {}
    grade_filter = str(grade_cfg.get("filter", DEFAULT_GRADE_FILTER)) if grade_cfg.get("enabled", True) else ""
    music_cfg = cfg.get("music", {}) or {}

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
            f"crop={width}:{height},fps={fps},setsar=1"
        )
        if grade_filter:
            vf += "," + grade_filter
        vf += ",format=yuv420p"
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

    # ASS subtitles (no on-screen hook caption unless cut.hook_caption is true)
    ass_path = work_dir / "subs.ass"
    generate_ass_file(ass_path, script.hook_caption, hook_dur, all_cues, font_name, width=width, height=height,
                      show_hook=bool(cut_cfg.get("hook_caption", False)))

    # Untold Lives finishing law (v2): burn subtitles (no hook caption), signature theme bed (v2 mix),
    # -14 LUFS / -1.5 dBTP, outro keeps its own sound. See docs/UNTOLD_LIVES_LAW.md.
    final_abs = out_mp4.resolve()
    music_track = resolve_music_track(music_cfg, cut_cfg)
    story_frames = sum(_frame_count(p) for p in seg_files[:len(seg_files) - (2 if outro_used else 1)])
    story_end_exact = story_frames / float(fps)
    card_frames = _frame_count(end_card_mp4)
    card_end_exact = story_end_exact + card_frames / float(fps)
    finish_info = finish_joined(
        joined_mp4=joined_mp4,
        ass_path=ass_path,
        work_dir=work_dir,
        final_abs=final_abs,
        story_end=story_end_exact,
        card_end=card_end_exact,
        has_outro=bool(outro_used),
        music_track=music_track,
        music_cfg=music_cfg,
        fps=fps, crf=crf, preset=preset, abitrate=abitrate, lufs=lufs,
        watermark_cfg=cfg.get("watermark"),
        width=width, height=height,
    )

    # Sidecar for the episode join (clean story segments + cues, no card/outro/burned text)
    story_segs = seg_files[:len(seg_files) - (2 if outro_used else 1)]
    sidecar = {
        "title": script.title,
        "part_number": script.part_number,
        "hook_caption": script.hook_caption,
        "end_card_text": script.end_card_text or f"Part {script.part_number + 1}",
        "fps": fps,
        "story_segments": [p.name for p in story_segs],
        "story_frames": story_frames,
        "cues": [[round(a, 3), round(b, 3), t] for a, b, t in all_cues],
    }
    (work_dir / "part_timeline.json").write_text(json.dumps(sidecar, indent=2), encoding="utf-8")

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
        "finish": finish_info,
        "grade": grade_filter or None,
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
    # "A story of" Facebook caption + cover (Untold Lives law)
    try:
        from .episode import story_caption, make_cover
        summ = (getattr(script, "posting_caption", "") or "").strip()
        if summ.lower().startswith("a story of"):
            summ = summ[len("a story of"):].lstrip("…. ")
        cap = story_caption(script.title.split("—")[0].strip(), summ, f"Part {script.part_number}")
        (final_abs.parent / "facebook_caption.txt").write_text(cap, encoding="utf-8")
        frame = work_dir / "cover_frame.png"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", "1.0", "-i", str(story_segs[0]), "-frames:v", "1", str(frame)], check=False)
        cov = make_cover(frame, final_abs.parent / "cover.jpg", script.title.split("—")[0].strip(), script.hook_caption, f"Part {script.part_number}")
        report["facebook_caption"] = str(final_abs.parent / "facebook_caption.txt")
        report["cover"] = str(cov) if cov else None
    except Exception as exc:  # never fail the film because of caption/cover
        safe_print(f"[cut] caption/cover skipped: {exc}")

    report_path = final_abs.parent / "report.json"
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    safe_print(f"[cut] Done: {final_abs} ({final_probe.get('duration')}s, {len(all_cues)} subtitle cues)")
    return report
