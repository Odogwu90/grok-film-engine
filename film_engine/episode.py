"""Episode join: join finished parts of one series into one episode (Untold Lives law).

join_episode([part_dir1, part_dir2, ...], out_dir, cfg)
  - uses each part's clean story segments (work/part_timeline.json + work/seg_*.mp4), so the
    middle "Part N" cards and outros are left out automatically
  - hard cuts between parts (no dissolves, no ghosting)
  - no on-screen hook caption (owner rule, 1 Jan 2027); dialogue subtitles only
  - subtitles of every part merged with timeline offsets
  - the last part's next-part teaser card, then the Untold Lives outro once at the end
  - signature theme with the v2 mix, light grade (already on the story segments), -14 LUFS
  - writes an "A story of" Facebook caption and a cover
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import ENGINE_ROOT, safe_print
from .cutter import _frame_count, _render_end_card, finish_joined, generate_ass_file, resolve_music_track


def _load_part(part_dir: Path) -> Dict[str, Any]:
    work = part_dir / "work"
    tl_path = work / "part_timeline.json"
    if not tl_path.exists():
        raise RuntimeError(f"{part_dir} has no work/part_timeline.json. Re-run the cut with this engine version first.")
    tl = json.loads(tl_path.read_text(encoding="utf-8"))
    tl["_dir"] = part_dir
    tl["_segments"] = [work / n for n in tl["story_segments"]]
    for s in tl["_segments"]:
        if not s.exists():
            raise RuntimeError(f"Missing story segment {s}")
    return tl


def _conform(src: Path, dst: Path, width: int, height: int, fps: int, crf: int) -> None:
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", str(src),
         "-vf", f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},fps={fps},setsar=1,format=yuv420p",
         "-af", "aresample=48000,aformat=channel_layouts=stereo",
         "-c:v", "libx264", "-crf", str(crf), "-preset", "fast", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", str(dst)],
        check=True,
    )


def story_caption(title: str, summary: str = "", episode_label: str = "Episode 1", hashtags: Optional[List[str]] = None) -> str:
    body = " ".join(w for w in summary.split() if not w.startswith("#")).strip()
    body = "".join(ch for ch in body if ord(ch) < 0x2190).strip() or f"{title}, a story from The Untold Lives."
    tags = hashtags or ["#" + "".join(ch for ch in title.title() if ch.isalnum()), "#TheUntoldLives", "#Nollywood",
                        "#NigerianDrama", "#ShortDrama", "#" + episode_label.replace(" ", "")]
    return f"A story of\u2026\u2026 {body}\n\n" + " ".join(tags)


def make_cover(frame_src: Path, out_jpg: Path, title: str, hook: str, label: str) -> Optional[Path]:
    from PIL import Image, ImageDraw, ImageFont, ImageFilter
    try:
        im = Image.open(frame_src).convert("RGB").resize((1080, 1920))
    except Exception:
        return None
    d = ImageDraw.Draw(im, "RGBA")
    # darken top and bottom for text
    grad = Image.new("RGBA", (1080, 1920), (0, 0, 0, 0))
    gd = ImageDraw.Draw(grad)
    for y in range(420):
        gd.line([(0, y), (1080, y)], fill=(0, 0, 0, int(210 * (1 - y / 420))))
    for y in range(1400, 1920):
        gd.line([(0, y), (1080, y)], fill=(0, 0, 0, int(220 * (y - 1400) / 520)))
    im = Image.alpha_composite(im.convert("RGBA"), grad).convert("RGB")
    d = ImageDraw.Draw(im)

    def font(sz: int):
        for f in ("/usr/share/fonts/truetype/sand-box/google/Oswald/Oswald-VariableFont_wght.ttf",
                  "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "C:/Windows/Fonts/arialbd.ttf"):
            try:
                return ImageFont.truetype(f, sz)
            except Exception:
                continue
        return ImageFont.load_default()

    def centered(txt: str, cy: float, f, fill, stroke=0):
        bb = d.textbbox((0, 0), txt, font=f)
        x = (1080 - (bb[2] - bb[0])) / 2 - bb[0]
        y = cy - (bb[3] + bb[1]) / 2
        d.text((x, y), txt, font=f, fill=fill, stroke_width=stroke, stroke_fill=(0, 0, 0))
        return bb

    centered("THE UNTOLD LIVES", 90, font(64), (214, 170, 70))
    def fitted(txt, size):
        f = font(size)
        while size > 40 and d.textbbox((0, 0), txt, font=f)[2] > 980:
            size -= 6
            f = font(size)
        return f

    words = title.upper().split()
    if len(words) >= 3:
        mid = len(words) // 2
        l1, l2 = " ".join(words[:mid]), " ".join(words[mid:])
        centered(l1, 200, fitted(l1, 150), (230, 184, 80))
        centered(l2, 350, fitted(l2, 150), (255, 255, 255))
    else:
        centered(title.upper(), 260, fitted(title.upper(), 150), (230, 184, 80))
    # hook box
    hf = font(60)
    hook_clean = hook.replace("\\N", "\n").strip()
    if "\n" in hook_clean:
        lines = [l for l in hook_clean.split("\n") if l.strip()]
    else:
        ws = hook_clean.split()
        best = min(range(1, len(ws)), key=lambda i: abs(len(" ".join(ws[:i])) - len(" ".join(ws[i:])))) if len(ws) > 3 else len(ws)
        lines = [" ".join(ws[:best]), " ".join(ws[best:])] if best < len(ws) else [hook_clean]
    lines = [l for l in lines if l.strip()]
    y = 1600
    for ln in lines[:2]:
        bb = d.textbbox((0, 0), ln, font=hf)
        tw, th = bb[2] - bb[0], bb[3] - bb[1]
        d.rectangle(((1080 - tw) / 2 - 28, y - th / 2 - 14, (1080 + tw) / 2 + 28, y + th / 2 + 18), fill=(255, 255, 255))
        hfi = hf
        sz = 60
        while tw > 960 and sz > 30:
            sz -= 4
            hfi = font(sz)
            bb = d.textbbox((0, 0), ln, font=hfi)
            tw, th = bb[2] - bb[0], bb[3] - bb[1]
        d.rectangle(((1080 - tw) / 2 - 28, y - th / 2 - 14, (1080 + tw) / 2 + 28, y + th / 2 + 18), fill=(255, 255, 255))
        d.text(((1080 - tw) / 2 - bb[0], y - (bb[3] + bb[1]) / 2), ln, font=hfi, fill=(8, 8, 8))
        y += 86
    centered(label.upper(), 1815, font(104), (255, 255, 255), stroke=3)
    im.save(out_jpg, quality=93)
    return out_jpg


def join_episode(
    part_dirs: List[Path],
    out_dir: Path,
    cfg: Dict[str, Any],
    title: str = "",
    episode_label: str = "Episode 1",
    summary: str = "",
    swells: Optional[List] = None,
) -> Dict[str, Any]:
    part_dirs = [Path(p) for p in part_dirs]
    out_dir = Path(out_dir)
    work = out_dir / "work"
    work.mkdir(parents=True, exist_ok=True)
    cut_cfg = cfg["cut"]
    width, height, fps = int(cut_cfg.get("width", 1080)), int(cut_cfg.get("height", 1920)), int(cut_cfg.get("fps", 30))
    crf, preset = int(cut_cfg.get("crf", 18)), str(cut_cfg.get("preset", "medium"))
    abitrate = str(cut_cfg.get("audio_bitrate", "192k"))
    font_name = cut_cfg.get("font_name") or "DejaVu Sans"
    parts = [_load_part(p) for p in part_dirs]
    title = title or parts[0]["title"].split("\u2014")[0].split(" - Part")[0].strip()

    # 1. story segments of all parts, hard cuts, re-based timestamps
    names: List[str] = []
    cues: List = []
    offset_frames = 0
    joins: List[float] = []
    for pi, part in enumerate(parts):
        if pi > 0:
            joins.append(round(offset_frames / fps, 3))
        for si, seg in enumerate(part["_segments"]):
            name = f"p{pi + 1:02d}_s{si:02d}.mp4"
            _conform(seg, work / name, width, height, fps, 14)
            names.append(name)
        off = offset_frames / fps
        for a, b, t in part["cues"]:
            cues.append((round(a + off, 2), round(b + off, 2), t))
        offset_frames += sum(_frame_count(work / n) for n in names if n.startswith(f"p{pi + 1:02d}_"))
    story_frames = offset_frames
    story_end = story_frames / fps

    # 2. last part's teaser card
    last = parts[-1]
    card = work / "seg_endcard.mp4"
    _render_end_card(card, last.get("end_card_text") or f"Part {int(last.get('part_number', len(parts))) + 1}",
                     float(cut_cfg.get("end_card_duration_seconds", 1.2)), width, height, fps,
                     cut_cfg.get("font_file") or "", crf, abitrate)
    names.append(card.name)
    card_end = story_end + _frame_count(card) / fps

    # 3. outro once
    outro_used = None
    outro_raw = str(cut_cfg.get("outro_path", "") or "").strip()
    if outro_raw and Path(outro_raw).exists():
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-i", str(Path(outro_raw).resolve()),
             "-vf", f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},fps={fps},setsar=1,format=yuv420p",
             "-af", "aresample=48000,aformat=channel_layouts=stereo",
             "-c:v", "libx264", "-crf", str(crf), "-preset", preset, "-c:a", "aac", "-b:a", abitrate, str(work / "seg_outro.mp4")],
            check=True,
        )
        names.append("seg_outro.mp4")
        outro_used = outro_raw

    (work / "concat.txt").write_text("".join(f"file '{n}'\n" for n in names), encoding="utf-8")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", "concat.txt", "-c", "copy", "joined.mp4"],
                   cwd=str(work), check=True)

    # 4. merged subtitles (no on-screen hook caption unless cut.hook_caption is true)
    ass = work / "subs.ass"
    generate_ass_file(ass, parts[0].get("hook_caption", ""), float(cut_cfg.get("hook_duration_seconds", 3.0)), cues,
                      font_name, width=width, height=height, show_hook=bool(cut_cfg.get("hook_caption", False)))

    final = out_dir / "episode.mp4"
    music_cfg = cfg.get("music", {}) or {}
    music_track = resolve_music_track(music_cfg, cut_cfg)
    info = finish_joined(work / "joined.mp4", ass, work, final.resolve(), story_end, card_end, bool(outro_used),
                         music_track, music_cfg, fps=fps, crf=crf, preset=preset, abitrate=abitrate,
                         lufs=float(cut_cfg.get("target_lufs", -14.0)), swells=swells,
                         watermark_cfg=cfg.get("watermark"), width=width, height=height)

    # 5. caption + cover
    caption = story_caption(title, summary, episode_label)
    (out_dir / "facebook_caption.txt").write_text(caption, encoding="utf-8")
    frame = work / "cover_frame.png"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", "1.0", "-i", str(parts[0]["_segments"][0]), "-frames:v", "1", str(frame)], check=True)
    cover = make_cover(frame, out_dir / "cover.jpg", title, parts[0].get("hook_caption", ""), episode_label)

    report = {
        "title": title, "episode_label": episode_label, "parts": [str(p) for p in part_dirs],
        "joins_at_seconds": joins, "story_end": round(story_end, 3), "card_end": round(card_end, 3),
        "final_mp4": str(final.resolve()), "music_used": str(music_track) if music_track else None,
        "outro_used": outro_used, "finish": info, "subtitle_cues_count": len(cues),
        "facebook_caption": str(out_dir / "facebook_caption.txt"), "cover": str(cover) if cover else None,
    }
    (out_dir / "episode_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    safe_print(f"[episode] Done: {final} (joins at {joins})")
    return report
