"""Local NVIDIA RTX backend talking to ComfyUI (http://127.0.0.1:8188) + optional Kokoro TTS + LatentSync.

Designed for zero paid API spend:
- Images: FLUX.1-schnell (or SDXL) via ComfyUI /prompt, /history, /view
- Video:  Wan 2.2 (5B for 8-12 GB VRAM, 14B FP8 for 16-24 GB VRAM) via ComfyUI I2V
- Voice:  Local Kokoro TTS (fixed voice per character, degrades gracefully if not installed)
- Lip-sync: Optional LatentSync / MuseTalk ComfyUI workflow (degrades gracefully to ffmpeg audio mux)
"""

from __future__ import annotations

import copy
import json
import random
import re
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests
from PIL import Image

from .config import CostTracker, safe_print
from .xai_client import XAIError

WORKFLOWS_DIR = Path(__file__).resolve().parent / "workflows"

# Preset VRAM tier defaults (8gb / 12gb / 16gb / 24gb)
VRAM_PRESETS: Dict[str, Dict[str, Any]] = {
    "8gb": {
        "image_model": "flux1-schnell-fp8.safetensors",
        "image_width": 576,
        "image_height": 1024,
        "image_steps": 4,
        "video_model": "wan2.2_ti2v_5B_fp16.safetensors",
        "vae_model": "wan2.2_vae.safetensors",
        "weight_dtype": "fp8_e4m3fn",
        "video_width": 480,
        "video_height": 832,
        "video_steps": 16,
        "fps": 24,
    },
    "12gb": {
        "image_model": "flux1-schnell-fp8.safetensors",
        "image_width": 720,
        "image_height": 1280,
        "image_steps": 4,
        "video_model": "wan2.2_ti2v_5B_fp16.safetensors",
        "vae_model": "wan2.2_vae.safetensors",
        "weight_dtype": "fp8_e4m3fn",
        "video_width": 544,
        "video_height": 960,
        "video_steps": 20,
        "fps": 24,
    },
    "16gb": {
        "image_model": "flux1-schnell-fp8.safetensors",
        "image_width": 768,
        "image_height": 1344,
        "image_steps": 4,
        "video_model": "wan2.2_i2v_high_noise_14B_fp8_scaled.safetensors",
        "vae_model": "wan_2.1_vae.safetensors",
        "weight_dtype": "fp8_e4m3fn",
        "video_width": 720,
        "video_height": 1280,
        "video_steps": 20,
        "fps": 24,
    },
    "24gb": {
        "image_model": "flux1-schnell.safetensors",
        "image_width": 768,
        "image_height": 1344,
        "image_steps": 4,
        "video_model": "wan2.2_i2v_high_noise_14B_fp8_scaled.safetensors",
        "vae_model": "wan_2.1_vae.safetensors",
        "weight_dtype": "default",
        "video_width": 720,
        "video_height": 1280,
        "video_steps": 25,
        "fps": 24,
    },
}

# Map Grok/preset voice_ids to Kokoro TTS voices so each character stays locked
KOKORO_VOICE_MAP: Dict[str, str] = {
    "eve": "af_heart",
    "ara": "af_bella",
    "una": "af_nicole",
    "leo": "am_michael",
    "rex": "am_adam",
    "sal": "am_fenrir",
}


def _substitute_placeholders(obj: Any, values: Dict[str, Any]) -> Any:
    if isinstance(obj, dict):
        return {k: _substitute_placeholders(v, values) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_substitute_placeholders(v, values) for v in obj]
    if isinstance(obj, str) and obj.startswith("{{") and obj.endswith("}}"):
        key = obj[2:-2]
        if key in values:
            return values[key]
    if isinstance(obj, str):
        out = obj
        for k, v in values.items():
            out = out.replace("{{" + k + "}}", str(v))
        return out
    return obj


def _extract_quoted_dialogue(prompt: str) -> str:
    quotes = re.findall(r'"([^"]+)"', prompt)
    return " ".join(q.strip() for q in quotes).strip()


def _try_kokoro_tts(text: str, voice_id: str, out_wav: Path) -> bool:
    """Synthesise speech locally using Kokoro TTS if installed; returns False to degrade gracefully."""
    if not text.strip():
        return False
    kokoro_voice = KOKORO_VOICE_MAP.get(voice_id.lower(), "am_michael")
    try:
        import numpy as np  # type: ignore
        import soundfile as sf  # type: ignore
        from kokoro import KPipeline  # type: ignore

        pipe = KPipeline(lang_code="a")
        chunks = []
        for _, _, audio in pipe(text, voice=kokoro_voice, speed=1.0):
            chunks.append(audio)
        if not chunks:
            return False
        full = np.concatenate(chunks)
        out_wav.parent.mkdir(parents=True, exist_ok=True)
        sf.write(str(out_wav), full, 24000)
        return out_wav.exists()
    except Exception:
        return False


def _make_composite_start_frame(ref_paths: List[str | Path], out_path: Path, width: int, height: int) -> Path:
    """Create a clean start-frame image from available character/place refs for I2V."""
    valid = [Path(p) for p in ref_paths if Path(p).exists()]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if not valid:
        Image.new("RGB", (width, height), (20, 24, 32)).save(out_path)
        return out_path
    # Prefer the first character portrait (resized cleanly to target 9:16) as I2V anchor
    with Image.open(valid[0]) as im:
        rgb = im.convert("RGB")
        rgb = rgb.resize((width, height), Image.Resampling.LANCZOS)
        rgb.save(out_path)
    return out_path


class LocalRTXClient:
    """Local ComfyUI + Kokoro + LatentSync client (zero paid API cost)."""

    is_mock = False

    def __init__(self, cfg: Dict[str, Any], cost_tracker: Optional[CostTracker] = None):
        self.cfg = cfg
        self.cost = cost_tracker
        rtx = cfg.get("local_rtx", {})
        self.comfyui_url = str(rtx.get("comfyui_url", "http://127.0.0.1:8188")).rstrip("/")
        tier = str(rtx.get("vram_tier", "16gb")).lower()
        self.preset = copy.deepcopy(VRAM_PRESETS.get(tier, VRAM_PRESETS["16gb"]))
        # Allow explicit overrides in config.local_rtx
        for k in ("image_model", "video_model", "vae_model", "weight_dtype", "video_width", "video_height", "image_width", "image_height"):
            if rtx.get(k):
                self.preset[k] = rtx[k]
        self.poll_interval = float(rtx.get("poll_interval_seconds", 2.0))
        self.poll_timeout = float(rtx.get("poll_timeout_seconds", 900.0))
        self.enable_tts = bool(rtx.get("enable_local_tts", True))
        self.enable_lipsync = bool(rtx.get("enable_lipsync", True))
        self.client_id = f"gfe-{uuid.uuid4().hex[:8]}"

    def list_voices(self) -> List[Dict[str, str]]:
        return [{"voice_id": k, "name": f"{k.title()} (Kokoro:{v})"} for k, v in KOKORO_VOICE_MAP.items()]

    def chat_complete(self, system_prompt: str, user_prompt: str, model: Optional[str] = None, temperature: float = 0.7) -> str:
        raise XAIError("LocalRTXClient does not run cloud chat completions; use writer.provider='brain' for offline script writing.")

    def _upload_file(self, path: Path) -> str:
        with path.open("rb") as fh:
            resp = requests.post(
                f"{self.comfyui_url}/upload/image",
                files={"image": (path.name, fh, "application/octet-stream")},
                data={"overwrite": "true"},
                timeout=60,
            )
        resp.raise_for_status()
        data = resp.json()
        return str(data.get("name") or path.name)

    def _queue_and_wait(self, workflow: Dict[str, Any]) -> Dict[str, Any]:
        resp = requests.post(
            f"{self.comfyui_url}/prompt",
            json={"prompt": workflow, "client_id": self.client_id},
            timeout=60,
        )
        if not resp.ok:
            raise XAIError(f"ComfyUI /prompt failed ({resp.status_code}): {resp.text[:300]}")
        prompt_id = resp.json().get("prompt_id")
        if not prompt_id:
            raise XAIError(f"ComfyUI /prompt returned no prompt_id: {resp.text[:200]}")

        deadline = time.monotonic() + self.poll_timeout
        while time.monotonic() < deadline:
            hresp = requests.get(f"{self.comfyui_url}/history/{prompt_id}", timeout=30)
            if hresp.ok:
                hist = hresp.json()
                if prompt_id in hist:
                    entry = hist[prompt_id]
                    outputs = entry.get("outputs") or {}
                    if outputs:
                        return outputs
                    status = entry.get("status") or {}
                    if status.get("status_str") == "error":
                        raise XAIError(f"ComfyUI job {prompt_id} failed: {status}")
            time.sleep(self.poll_interval)
        raise XAIError(f"ComfyUI job {prompt_id} timed out after {self.poll_timeout}s")

    def _download_first_output(self, outputs: Dict[str, Any], out_path: Path, keys: tuple[str, ...]) -> Path:
        for node_out in outputs.values():
            if not isinstance(node_out, dict):
                continue
            for key in keys:
                items = node_out.get(key) or []
                if items:
                    item = items[0]
                    params = {
                        "filename": item["filename"],
                        "subfolder": item.get("subfolder", ""),
                        "type": item.get("type", "output"),
                    }
                    dl = requests.get(f"{self.comfyui_url}/view", params=params, timeout=120)
                    dl.raise_for_status()
                    out_path.parent.mkdir(parents=True, exist_ok=True)
                    out_path.write_bytes(dl.content)
                    return out_path
        raise XAIError(f"ComfyUI outputs contained no {keys} artifacts: {list(outputs.keys())}")

    def generate_image(
        self,
        prompt: str,
        out_path: str | Path,
        aspect_ratio: Optional[str] = None,
        model: Optional[str] = None,
        label: str = "image",
    ) -> Path:
        tpl = json.loads((WORKFLOWS_DIR / "image_flux_schnell.json").read_text(encoding="utf-8"))
        wf = _substitute_placeholders(tpl, {
            "IMAGE_MODEL": model or self.preset["image_model"],
            "PROMPT": prompt,
            "WIDTH": int(self.preset["image_width"]),
            "HEIGHT": int(self.preset["image_height"]),
            "STEPS": int(self.preset["image_steps"]),
            "SEED": random.randint(1, 2**31 - 1),
        })
        outputs = self._queue_and_wait(wf)
        dest = self._download_first_output(outputs, Path(out_path), ("images",))
        if self.cost:
            self.cost.record(0.0, "image", f"local_rtx:{label}", mock=False)
        return dest

    def generate_video(
        self,
        prompt: str,
        reference_image_paths: List[str | Path],
        voice_ids: List[str],
        duration: int,
        out_path: str | Path,
        aspect_ratio: str = "9:16",
        resolution: str = "720p",
        model: Optional[str] = None,
        label: str = "shot",
    ) -> Path:
        dest = Path(out_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        fps = int(self.preset.get("fps", 24))
        # Wan expects frame count of the form 4k+1
        raw_frames = max(17, int(duration * fps))
        frames = ((raw_frames - 1) // 4) * 4 + 1

        start_img = dest.parent / f".{label}_start.png"
        _make_composite_start_frame(
            reference_image_paths, start_img, int(self.preset["video_width"]), int(self.preset["video_height"])
        )
        uploaded_img = self._upload_file(start_img)

        tpl = json.loads((WORKFLOWS_DIR / "video_wan22_i2v.json").read_text(encoding="utf-8"))
        wf = _substitute_placeholders(tpl, {
            "REF_IMAGE": uploaded_img,
            "VIDEO_MODEL": model or self.preset["video_model"],
            "VAE_MODEL": self.preset["vae_model"],
            "WEIGHT_DTYPE": self.preset["weight_dtype"],
            "PROMPT": prompt,
            "WIDTH": int(self.preset["video_width"]),
            "HEIGHT": int(self.preset["video_height"]),
            "FRAMES": frames,
            "STEPS": int(self.preset["video_steps"]),
            "SEED": random.randint(1, 2**31 - 1),
        })
        outputs = self._queue_and_wait(wf)
        raw_clip = self._download_first_output(outputs, dest, ("gifs", "videos", "images"))

        # Optional local Kokoro TTS + LatentSync lip-sync for dialogue shots (graceful degradation)
        spoken = _extract_quoted_dialogue(prompt)
        if spoken and self.enable_tts:
            wav_path = dest.parent / f".{label}_tts.wav"
            vid_voice = voice_ids[0] if voice_ids else "leo"
            if _try_kokoro_tts(spoken, vid_voice, wav_path):
                synced = False
                if self.enable_lipsync:
                    try:
                        up_v = self._upload_file(raw_clip)
                        up_a = self._upload_file(wav_path)
                        ls_tpl = json.loads((WORKFLOWS_DIR / "lipsync_latentsync.json").read_text(encoding="utf-8"))
                        ls_wf = _substitute_placeholders(ls_tpl, {
                            "VIDEO_FILE": up_v,
                            "AUDIO_FILE": up_a,
                            "SEED": random.randint(1, 2**31 - 1),
                        })
                        ls_out = self._queue_and_wait(ls_wf)
                        self._download_first_output(ls_out, dest, ("gifs", "videos"))
                        synced = True
                    except Exception as exc:
                        safe_print(f"[local_rtx] Lip-sync node unavailable for {label} ({exc}); muxing TTS audio directly.")
                if not synced:
                    muxed = dest.parent / f".{label}_muxed.mp4"
                    subprocess.run(
                        [
                            "ffmpeg", "-v", "error", "-y",
                            "-i", str(raw_clip), "-i", str(wav_path),
                            "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest",
                            str(muxed),
                        ],
                        check=False,
                    )
                    if muxed.exists():
                        muxed.replace(dest)

        if self.cost:
            self.cost.record(0.0, "video", f"local_rtx:{label}", mock=False)
        return dest
