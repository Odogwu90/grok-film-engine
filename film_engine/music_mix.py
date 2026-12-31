"""Untold Lives signature-music mix (v2 law, approved 31 Dec 2026).

mix_music(dialogue_wav, music_path, out_wav, story_end, card_end, swells)
  dialogue_wav : dialogue/ambience of the film INCLUDING the Part card (silence), 48 kHz stereo
  music_path   : signature theme
  story_end    : time where the story ends and the Part card begins (s)
  card_end     : time where the Part card ends and the outro begins (s)
  swells       : list of (start, end) windows where the music rises (reveal moments)

Rule: in gaps with no dialogue the music fills the scene moderately loud, about
gap_below_speech_db (default 4 dB) under the speech level. While people speak, sidechain
compression (attack 150 ms, release 400 ms) ducks it to about 18 dB under the dialogue.
Swells: +5 dB in the first 3 s hook, +4 dB on reveal windows, +6 dB over the last 6 s
before the Part card through the card. Fade in 0.5 s, fade out over the last 1.2 s
before the outro. The outro is NOT mixed here (it keeps its own sound).
Standard library only (no numpy).
"""
from __future__ import annotations

import array
import json
import math
import re
import subprocess
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

SR = 16000


def lufs(path) -> float:
    p = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-af", "ebur128=peak=true", "-f", "null", "-"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace").stderr
    vals = re.findall(r"I:\s+(-?[\d.]+) LUFS", p)
    return float(vals[-1])


def loudness_stats(path) -> Dict[str, float]:
    p = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-af", "ebur128=peak=true", "-f", "null", "-"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace").stderr
    tail = p[p.rfind("Summary:"):] if "Summary:" in p else p
    i = re.findall(r"I:\s+(-?[\d.inf]+) LUFS", tail)
    pk = re.findall(r"Peak:\s+(-?[\d.inf]+) dBFS", tail)
    return {"lufs": float(i[-1]) if i else float("nan"), "true_peak": float(pk[-1]) if pk else float("nan")}


def _pcm(path, extra_in: Optional[List[str]] = None, af: Optional[str] = None) -> array.array:
    cmd = ["ffmpeg", "-v", "error"] + (extra_in or []) + ["-i", str(path)]
    if af:
        cmd += ["-af", af]
    cmd += ["-ac", "1", "-ar", str(SR), "-f", "f32le", "-"]
    raw = subprocess.run(cmd, capture_output=True).stdout
    a = array.array("f")
    a.frombytes(raw[: len(raw) - (len(raw) % 4)])
    if sys.byteorder != "little":
        a.byteswap()
    return a


def _windows_db(x: array.array, win: float = 0.5) -> List[float]:
    w = int(SR * win)
    out = []
    for i in range(len(x) // w):
        seg = x[i * w:(i + 1) * w]
        ms = sum(v * v for v in seg) / w
        out.append(20 * math.log10(math.sqrt(ms) + 1e-9))
    return out


def _median(v: List[float]) -> float:
    s = sorted(v)
    n = len(s)
    if n == 0:
        return float("nan")
    return s[n // 2] if n % 2 else 0.5 * (s[n // 2 - 1] + s[n // 2])


def speech_level_db(dialogue_wav, thresh: float = -25.0) -> float:
    lv = _windows_db(_pcm(dialogue_wav))
    sp = [v for v in lv if v > thresh]
    return _median(sp) if sp else _median(lv)


def music_level_db(music_path, dur: float) -> float:
    lv = _windows_db(_pcm(music_path, ["-stream_loop", "-1"], f"atrim=0:{dur}"))
    act = [v for v in lv if v > -60]
    return _median(act) if act else -20.0


def detect_reveals(dialogue_wav, story_end: float, min_gap: float = 2.5) -> List[Tuple[float, float]]:
    """Reveal swells: silent stretches (>= min_gap s) inside the story, away from the hook and the cliffhanger."""
    lv = _windows_db(_pcm(dialogue_wav))
    out: List[Tuple[float, float]] = []
    run_start = None
    for i, v in enumerate(lv + [0.0]):
        t = i * 0.5
        silent = v < -38.0 and t < story_end
        if silent and run_start is None:
            run_start = t
        elif not silent and run_start is not None:
            if t - run_start >= min_gap and run_start >= 6.0 and t <= story_end - 8.0:
                mid = (run_start + t) / 2
                out.append((round(max(run_start, mid - 3.0), 2), round(min(t, mid + 3.0), 2)))
            run_start = None
    return out[:3]


def env_expr(points: List[Tuple[float, float]]) -> str:
    expr = f"{points[-1][1]}"
    for (t0, g0), (t1, g1) in reversed(list(zip(points, points[1:]))):
        seg = f"{g1}" if t1 == t0 else f"({g0}+({g1}-{g0})*(t-{t0})/{t1 - t0})"
        expr = f"if(lt(t,{t0}),{g0},if(lt(t,{t1}),{seg},{expr}))"
    return f"if(lt(t,{points[0][0]}),{points[0][1]},{expr})"


def mix_music(dialogue_wav, music_path, out_wav, story_end: float, card_end: float,
              swells: Sequence[Tuple[float, float]] = (), *,
              gap_below_speech_db: float = 4.0, duck_threshold: float = 0.02, duck_ratio: float = 4.0,
              duck_attack_ms: float = 150.0, duck_release_ms: float = 400.0,
              hook_swell_db: float = 5.0, reveal_swell_db: float = 4.0, cliffhanger_swell_db: float = 6.0,
              fade_in_s: float = 0.5, fade_out_s: float = 1.2,
              music_stem_out=None) -> Dict[str, Any]:
    sp = speech_level_db(dialogue_wav)
    mu = music_level_db(music_path, card_end)
    if math.isnan(sp):
        sp = -16.0
    gain = (sp - gap_below_speech_db) - mu
    pts: List[Tuple[float, float]] = [(0.0, hook_swell_db), (3.0, hook_swell_db), (4.0, 0.0)]
    for a, b in swells:
        pts += [(a - 1.0, 0.0), (a, reveal_swell_db), (b, reveal_swell_db), (b + 1.0, 0.0)]
    c0 = story_end - 6.0
    pts += [(c0 - 1.5, 0.0), (c0, cliffhanger_swell_db), (card_end, cliffhanger_swell_db)]
    pts.sort()
    env = env_expr(pts)
    fade_out_start = max(0.0, card_end - fade_out_s)
    chain = (
        f"[1:a]aresample=48000,aformat=channel_layouts=stereo,atrim=0:{card_end},asetpts=PTS-STARTPTS,"
        f"volume={gain:.2f}dB,volume='pow(10,({env})/20)':eval=frame,"
        f"afade=t=in:st=0:d={fade_in_s},afade=t=out:st={fade_out_start:.3f}:d={fade_out_s}[mus];"
        f"[mus][key]sidechaincompress=threshold={duck_threshold}:ratio={duck_ratio}:attack={duck_attack_ms}:"
        f"release={duck_release_ms}:makeup=1:knee=4[ducked];"
    )
    fc = (f"[0:a]aresample=48000,aformat=channel_layouts=stereo,apad=whole_dur={card_end},atrim=0:{card_end},asplit=2[dlg][key];"
          + chain + "[dlg][ducked]amix=inputs=2:duration=first:normalize=0[mix]")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(dialogue_wav), "-stream_loop", "-1", "-i", str(music_path),
                    "-filter_complex", fc, "-map", "[mix]", "-c:a", "pcm_s24le", str(out_wav)], check=True)
    if music_stem_out:
        fc2 = f"[0:a]aresample=48000,aformat=channel_layouts=stereo,apad=whole_dur={card_end},atrim=0:{card_end}[key];" + chain
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(dialogue_wav), "-stream_loop", "-1", "-i", str(music_path),
                        "-filter_complex", fc2, "-map", "[ducked]", "-c:a", "pcm_s24le", str(music_stem_out)], check=True)
    return {"speech_level_db": round(sp, 2), "music_level_db": round(mu, 2), "music_gain_db": round(gain, 2),
            "swells": [list(s) for s in swells], "envelope": pts}


def normalize_loudness(in_wav, out_wav, target_lufs: float = -14.0, tp: float = -1.5) -> Dict[str, Any]:
    """Linear gain to target LUFS, then a peak limiter at tp. Keeps the music/dialogue balance."""
    st = loudness_stats(in_wav)
    g = target_lufs - st["lufs"] if not math.isnan(st["lufs"]) else 0.0
    limit = 10 ** ((tp - 1.5) / 20)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(in_wav), "-af",
                    f"volume={g:.2f}dB,aresample=192000,alimiter=limit={limit:.4f}:attack=5:release=50:level=disabled,aresample=48000",
                    "-c:a", "pcm_s24le", str(out_wav)], check=True)
    res = loudness_stats(out_wav)
    res["gain_db"] = round(g, 2)
    return res


if __name__ == "__main__":
    cfg = json.loads(sys.argv[1])
    print(json.dumps(mix_music(**cfg), indent=1))
