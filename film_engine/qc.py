"""Per-clip Quality Control: ffprobe, Whisper dialogue check, silence check, frames, optional face similarity, and auto-retake."""

from __future__ import annotations

import difflib
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import safe_print
from .models import Script, Shot
from .shooter import shoot_single_shot
from .xai_client import XAIClient


def ffprobe_clip(path: str | Path) -> Dict[str, Any]:
    """Inspect a video clip using ffprobe."""
    p = Path(path)
    if not p.exists():
        return {"exists": False, "error": f"File not found: {p}"}
    cmd = [
        "ffprobe", "-v", "error",
        "-print_format", "json",
        "-show_format", "-show_streams",
        str(p),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if res.returncode != 0:
        return {"exists": True, "error": res.stderr.strip() or "ffprobe failed"}
    data = json.loads(res.stdout or "{}")
    v_stream = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), None)
    a_stream = next((s for s in data.get("streams", []) if s.get("codec_type") == "audio"), None)
    fmt = data.get("format", {})
    duration = float(fmt.get("duration") or (v_stream or {}).get("duration") or 0.0)
    fps = 0.0
    if v_stream and v_stream.get("r_frame_rate"):
        num, _, den = str(v_stream["r_frame_rate"]).partition("/")
        try:
            fps = round(float(num) / float(den or 1), 2)
        except Exception:
            fps = 0.0
    return {
        "exists": True,
        "duration": round(duration, 3),
        "width": int((v_stream or {}).get("width") or 0),
        "height": int((v_stream or {}).get("height") or 0),
        "fps": fps,
        "has_video": v_stream is not None,
        "has_audio": a_stream is not None,
        "size_bytes": p.stat().st_size,
    }


def measure_audio_volume(path: str | Path) -> Dict[str, Optional[float]]:
    """Measure mean_volume and max_volume (dB) with ffmpeg volumedetect."""
    cmd = [
        "ffmpeg", "-v", "info", "-i", str(path),
        "-af", "volumedetect", "-vn", "-sn", "-dn", "-f", "null", "-",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    mean_m = re.search(r"mean_volume:\s*(-?[\d.]+)\s*dB", res.stderr)
    max_m = re.search(r"max_volume:\s*(-?[\d.]+)\s*dB", res.stderr)
    return {
        "mean_volume_db": float(mean_m.group(1)) if mean_m else None,
        "max_volume_db": float(max_m.group(1)) if max_m else None,
    }


def extract_qc_frames(clip_path: Path, out_dir: Path, shot_id: str, duration: float) -> List[str]:
    """Extract 3 representative frames (start, middle, end) for visual QC."""
    out_dir.mkdir(parents=True, exist_ok=True)
    if duration <= 0:
        return []
    times = [
        round(min(0.6, duration * 0.15), 2),
        round(duration * 0.5, 2),
        round(max(0.0, duration - 0.6), 2),
    ]
    paths: List[str] = []
    for idx, t in enumerate(times):
        out_p = out_dir / f"{shot_id}_f{idx}.jpg"
        subprocess.run(
            [
                "ffmpeg", "-v", "error", "-y",
                "-ss", str(t), "-i", str(clip_path),
                "-frames:v", "1", "-q:v", "3", str(out_p),
            ],
            check=False,
        )
        if out_p.exists():
            paths.append(str(out_p))
    return paths


def _normalize_text(text: str) -> str:
    return re.sub(r"[^a-z0-9\s]+", " ", text.lower()).strip()


def dialogue_match_score(scripted: str, heard: str) -> float:
    """Compute fuzzy match score (0.0 - 1.0) combining SequenceMatcher and token overlap."""
    s_norm = _normalize_text(scripted)
    h_norm = _normalize_text(heard)
    if not s_norm:
        return 1.0
    if not h_norm:
        return 0.0
    seq = difflib.SequenceMatcher(None, s_norm, h_norm).ratio()
    s_toks = set(s_norm.split())
    h_toks = set(h_norm.split())
    tok = len(s_toks & h_toks) / max(1, len(s_toks))
    return round(0.5 * seq + 0.5 * tok, 3)


def _transcribe_with_local_import(clip_paths: List[str], model_name: str) -> Optional[Dict[str, List[Dict[str, Any]]]]:
    try:
        import numpy as np  # type: ignore
        from faster_whisper import WhisperModel  # type: ignore
    except ImportError:
        return None
    model = WhisperModel(model_name, device="cpu", compute_type="int8")
    out: Dict[str, List[Dict[str, Any]]] = {}
    for cp in clip_paths:
        raw = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", cp, "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
            capture_output=True,
        ).stdout
        if not raw:
            out[cp] = []
            continue
        audio = np.frombuffer(raw, np.float32)
        segs, _ = model.transcribe(audio, word_timestamps=True, language="en", vad_filter=False)
        rows = []
        for s in segs:
            words = [
                {"word": w.word.strip(), "start": round(float(w.start), 2), "end": round(float(w.end), 2)}
                for w in (s.words or [])
            ]
            rows.append({
                "start": round(float(s.start), 2),
                "end": round(float(s.end), 2),
                "text": s.text.strip(),
                "words": words,
            })
        out[cp] = rows
    return out


def _transcribe_with_external_python(
    python_exe: str,
    clip_paths: List[str],
    model_name: str,
    out_json: Path,
) -> Optional[Dict[str, List[Dict[str, Any]]]]:
    helper = "\n".join([
        "import sys, json, subprocess, numpy as np",
        "from faster_whisper import WhisperModel",
        "m = WhisperModel(sys.argv[1], device='cpu', compute_type='int8')",
        "out_path = sys.argv[2]",
        "out = {}",
        "for cp in sys.argv[3:]:",
        "    raw = subprocess.run(['ffmpeg','-v','error','-i',cp,'-ac','1','-ar','16000','-f','f32le','-'], capture_output=True).stdout",
        "    if not raw:",
        "        out[cp] = []",
        "        continue",
        "    audio = np.frombuffer(raw, np.float32)",
        "    segs, _ = m.transcribe(audio, word_timestamps=True, language='en', vad_filter=False)",
        "    out[cp] = [{'start': round(float(s.start),2), 'end': round(float(s.end),2), 'text': s.text.strip(), 'words': [{'word': w.word.strip(), 'start': round(float(w.start),2), 'end': round(float(w.end),2)} for w in (s.words or [])]} for s in segs]",
        "open(out_path, 'w', encoding='utf-8').write(json.dumps(out, indent=1))",
    ])
    res = subprocess.run(
        [python_exe, "-c", helper, model_name, str(out_json), *clip_paths],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if res.returncode != 0 or not out_json.exists():
        safe_print(f"[qc] External whisper failed ({python_exe}): {res.stderr.strip()[:200]}")
        return None
    return json.loads(out_json.read_text(encoding="utf-8"))


def transcribe_clips(
    clip_paths: List[str],
    cfg: Dict[str, Any],
    work_dir: Path,
) -> Dict[str, List[Dict[str, Any]]]:
    """Transcribe clips with faster-whisper (direct import or configured venv python)."""
    if not clip_paths:
        return {}
    qc_cfg = cfg.get("qc", {})
    model_name = qc_cfg.get("whisper_model", "small.en")
    out_json = work_dir / "whisper_transcripts.json"
    work_dir.mkdir(parents=True, exist_ok=True)

    # 1. Try direct import in current Python
    direct = _transcribe_with_local_import(clip_paths, model_name)
    if direct is not None:
        out_json.write_text(json.dumps(direct, indent=2), encoding="utf-8")
        return direct

    # 2. Try configured whisper_python (or auto-discovered venv)
    wpy = qc_cfg.get("whisper_python", "").strip()
    if not wpy:
        for cand in [
            Path("/workspace/films/gateman_p1/.venv-whisper/bin/python"),
            Path(".venv-whisper/Scripts/python.exe"),
            Path(".venv-whisper/bin/python"),
        ]:
            if cand.exists():
                wpy = str(cand)
                break
    if wpy and Path(wpy).exists():
        ext = _transcribe_with_external_python(wpy, clip_paths, model_name, out_json)
        if ext is not None:
            return ext

    safe_print("[qc] faster-whisper not available; skipping audio transcription (will fall back to scripted timings).")
    return {cp: [] for cp in clip_paths}


def check_face_similarity_optional(
    frame_paths: List[str],
    ref_paths: List[str],
) -> Dict[str, Any]:
    """Optional lightweight face similarity check using face_recognition if installed."""
    if not frame_paths or not ref_paths:
        return {"status": "skipped", "reason": "no frames or refs"}
    try:
        import face_recognition  # type: ignore
        import numpy as np  # type: ignore
    except ImportError:
        return {"status": "skipped", "reason": "face_recognition library not installed"}

    ref_encs = []
    for rp in ref_paths:
        try:
            img = face_recognition.load_image_file(rp)
            encs = face_recognition.face_encodings(img)
            if encs:
                ref_encs.append(encs[0])
        except Exception:
            continue
    if not ref_encs:
        return {"status": "skipped", "reason": "no faces encoded in references"}

    best_sim = 0.0
    checked = 0
    for fp in frame_paths:
        try:
            img = face_recognition.load_image_file(fp)
            encs = face_recognition.face_encodings(img)
            for enc in encs:
                dists = face_recognition.face_distance(ref_encs, enc)
                sim = float(1.0 - np.min(dists))
                best_sim = max(best_sim, sim)
                checked += 1
        except Exception:
            continue
    if checked == 0:
        return {"status": "no_face_detected", "best_similarity": 0.0}
    return {"status": "checked", "best_similarity": round(best_sim, 3), "faces_checked": checked}


def evaluate_shot_qc(
    shot: Shot,
    clip_path: Path,
    transcript_segs: List[Dict[str, Any]],
    frames_dir: Path,
    script: Script,
    cfg: Dict[str, Any],
    whisper_available: bool,
) -> Dict[str, Any]:
    """Run all QC checks on a single clip and return a structured report."""
    qc_cfg = cfg.get("qc", {})
    min_match = float(qc_cfg.get("min_dialogue_match", 0.55))
    sil_db = float(qc_cfg.get("silence_threshold_db", -50.0))

    probe = ffprobe_clip(clip_path)
    vol = measure_audio_volume(clip_path) if probe.get("has_audio") else {"mean_volume_db": None, "max_volume_db": None}
    frames = extract_qc_frames(clip_path, frames_dir, shot.id, float(probe.get("duration") or 0.0))

    scripted_text = " ".join(d.text for d in shot.dialogue).strip()
    heard_text = " ".join(seg.get("text", "") for seg in transcript_segs).strip()

    issues: List[str] = []
    if not probe.get("exists") or probe.get("error"):
        issues.append(f"probe_error: {probe.get('error', 'missing file')}")
    if not probe.get("has_video") or float(probe.get("duration") or 0.0) < 1.0:
        issues.append("invalid_or_short_video")

    is_silent = False
    if scripted_text:
        mean_db = vol.get("mean_volume_db")
        if not probe.get("has_audio") or (mean_db is not None and mean_db < sil_db):
            is_silent = True
            issues.append(f"dialogue_clip_silent (mean_db={mean_db})")

    match_score = dialogue_match_score(scripted_text, heard_text) if scripted_text else 1.0
    if scripted_text and whisper_available and match_score < min_match:
        issues.append(f"dialogue_mismatch (score={match_score} < {min_match})")

    face_info: Dict[str, Any] = {"status": "skipped", "reason": "disabled"}
    if qc_cfg.get("check_face_similarity", True):
        char_by_name = {c.name: c for c in script.characters}
        char_refs = [
            char_by_name[cn].ref_image
            for cn in shot.characters
            if cn in char_by_name and char_by_name[cn].ref_image and Path(char_by_name[cn].ref_image).exists()
        ]
        face_info = check_face_similarity_optional(frames, char_refs)
        if face_info.get("status") == "checked":
            min_face = float(qc_cfg.get("min_face_similarity", 0.45))
            if float(face_info.get("best_similarity", 1.0)) < min_face:
                issues.append(f"low_face_similarity ({face_info['best_similarity']} < {min_face})")

    passed = len(issues) == 0
    return {
        "shot_id": shot.id,
        "clip_path": str(clip_path),
        "passed": passed,
        "issues": issues,
        "probe": probe,
        "volume": vol,
        "is_silent": is_silent,
        "scripted_dialogue": scripted_text,
        "heard_dialogue": heard_text,
        "dialogue_match_score": match_score,
        "transcript": transcript_segs,
        "frames": frames,
        "face_check": face_info,
    }


def run_qc_with_retakes(
    script: Script,
    clips_dir: Path,
    qc_dir: Path,
    client: Optional[XAIClient],
    cfg: Dict[str, Any],
    allow_retakes: bool = True,
) -> Dict[str, Any]:
    """Run QC on all shots, optionally auto-retaking failed dialogue/silent shots up to max_retakes_per_shot."""
    qc_dir.mkdir(parents=True, exist_ok=True)
    frames_dir = qc_dir / "frames"
    max_retakes = int(cfg.get("qc", {}).get("max_retakes_per_shot", 1)) if allow_retakes and client else 0

    existing_paths = [str(clips_dir / f"{s.id}.mp4") for s in script.shots if (clips_dir / f"{s.id}.mp4").exists()]
    transcripts = transcribe_clips(existing_paths, cfg, qc_dir)
    whisper_available = any(len(v) > 0 for v in transcripts.values())

    shot_reports: Dict[str, Dict[str, Any]] = {}
    retakes_performed: List[str] = []

    for shot in script.shots:
        clip_p = clips_dir / f"{shot.id}.mp4"
        segs = transcripts.get(str(clip_p), [])
        rep = evaluate_shot_qc(shot, clip_p, segs, frames_dir, script, cfg, whisper_available)

        attempts = 0
        while not rep["passed"] and attempts < max_retakes and client is not None:
            attempts += 1
            reason = "; ".join(rep["issues"])
            safe_print(f"[qc] Auto-retake {attempts}/{max_retakes} for {shot.id}: {reason}")
            note = (
                f"Previous take failed QC ({reason}). Speak the exact dialogue loudly, clearly, "
                f"and cleanly with visible lip-sync."
            )
            shoot_single_shot(shot, script, clips_dir, client, cfg, retake_note=note)
            retakes_performed.append(shot.id)
            new_tr = transcribe_clips([str(clip_p)], cfg, qc_dir)
            segs = new_tr.get(str(clip_p), [])
            rep = evaluate_shot_qc(shot, clip_p, segs, frames_dir, script, cfg, whisper_available)
            rep["retakes"] = attempts

        shot_reports[shot.id] = rep

    summary = {
        "total_shots": len(script.shots),
        "passed_shots": sum(1 for r in shot_reports.values() if r["passed"]),
        "failed_shots": [sid for sid, r in shot_reports.items() if not r["passed"]],
        "whisper_available": whisper_available,
        "retakes_performed": retakes_performed,
        "shots": shot_reports,
    }
    (qc_dir / "qc_report.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary
