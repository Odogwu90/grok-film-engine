"""xAI REST API client + MockXAIClient for zero-cost local testing.

Endpoints (OpenAI/xAI REST v1, base URL configurable, default https://api.x.ai/v1):
- POST /chat/completions          (story idea -> script markdown)
- POST /images/generations        (character portraits & place refs)
- POST /videos/generations        (grok-imagine-video-1.5 reference-to-video, async)
- GET  /videos/{request_id}       (poll async video job until status == 'done')
- GET  /tts/voices                (list preset voice_ids)
"""

from __future__ import annotations

import base64
import mimetypes
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests
from PIL import Image, ImageDraw, ImageFont

from .config import CostTracker, safe_print


def image_to_data_uri(path: str | Path) -> str:
    """Encode a local PNG/JPG image as a base64 data URI for xAI reference_images."""
    p = Path(path)
    mime, _ = mimetypes.guess_type(str(p))
    if not mime:
        mime = "image/png"
    b64 = base64.b64encode(p.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{b64}"


class XAIError(RuntimeError):
    """Raised on xAI API errors after retries."""


class XAIClient:
    """Minimal REST client for xAI chat, image, video, and voice endpoints."""

    is_mock = False

    def __init__(self, cfg: Dict[str, Any], cost_tracker: Optional[CostTracker] = None):
        self.cfg = cfg
        api_cfg = cfg["api"]
        self.base_url = api_cfg["base_url"].rstrip("/")
        self.api_key_env = api_cfg.get("api_key_env", "XAI_API_KEY")
        self.api_key = os.environ.get(self.api_key_env, "").strip()
        self.timeout = int(api_cfg.get("timeout_seconds", 120))
        self.poll_interval = float(api_cfg.get("poll_interval_seconds", 5))
        self.poll_timeout = float(api_cfg.get("poll_timeout_seconds", 900))
        self.max_retries = int(api_cfg.get("max_retries", 3))
        self.retry_backoff = float(api_cfg.get("retry_backoff_seconds", 3.0))
        self.cost = cost_tracker

    def _require_key(self) -> str:
        if not self.api_key:
            self.api_key = os.environ.get(self.api_key_env, "").strip()
        if not self.api_key:
            raise XAIError(
                f"Environment variable {self.api_key_env} is not set. "
                f"Set {self.api_key_env} or run with --mock."
            )
        return self.api_key

    def _headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self._require_key()}",
            "Content-Type": "application/json",
        }

    def _request_with_retry(self, method: str, url: str, **kwargs: Any) -> requests.Response:
        last_err: Optional[Exception] = None
        for attempt in range(1, self.max_retries + 1):
            try:
                resp = requests.request(
                    method, url, headers=self._headers(), timeout=self.timeout, **kwargs
                )
                if resp.status_code in (429, 500, 502, 503, 504):
                    raise XAIError(f"HTTP {resp.status_code}: {resp.text[:300]}")
                if not resp.ok:
                    raise XAIError(f"HTTP {resp.status_code}: {resp.text[:500]}")
                return resp
            except (requests.RequestException, XAIError) as exc:
                last_err = exc
                # Do not retry 4xx client errors except 429
                if isinstance(exc, XAIError) and "HTTP 4" in str(exc) and "HTTP 429" not in str(exc):
                    raise
                if attempt < self.max_retries:
                    sleep_s = self.retry_backoff * (2 ** (attempt - 1))
                    safe_print(f"  [retry {attempt}/{self.max_retries}] {exc} -> waiting {sleep_s:.1f}s")
                    time.sleep(sleep_s)
        raise XAIError(f"Request failed after {self.max_retries} attempts: {last_err}")

    def list_voices(self) -> List[Dict[str, str]]:
        """List preset voices from GET /v1/tts/voices."""
        resp = self._request_with_retry("GET", f"{self.base_url}/tts/voices")
        data = resp.json()
        return list(data.get("voices", []))

    def chat_complete(
        self,
        system_prompt: str,
        user_prompt: str,
        model: Optional[str] = None,
        temperature: float = 0.7,
    ) -> str:
        mdl = model or self.cfg["models"]["writer"]
        est = float(self.cfg["pricing"].get("writer_per_call_usd", 0.02))
        if self.cost:
            self.cost.check_can_spend(est, f"writer ({mdl})")
        payload = {
            "model": mdl,
            "temperature": temperature,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        resp = self._request_with_retry("POST", f"{self.base_url}/chat/completions", json=payload)
        data = resp.json()
        if self.cost:
            self.cost.record(est, "writer", mdl, mock=False)
        return data["choices"][0]["message"]["content"]

    def generate_image(
        self,
        prompt: str,
        out_path: str | Path,
        aspect_ratio: Optional[str] = None,
        model: Optional[str] = None,
        label: str = "image",
    ) -> Path:
        mdl = model or self.cfg["models"]["image"]
        est = float(self.cfg["pricing"].get("image_per_unit_usd", 0.04))
        if self.cost:
            self.cost.check_can_spend(est, f"image:{label}")
        payload: Dict[str, Any] = {
            "model": mdl,
            "prompt": prompt,
            "n": 1,
            "response_format": "b64_json",
        }
        if aspect_ratio:
            payload["aspect_ratio"] = aspect_ratio
        resp = self._request_with_retry("POST", f"{self.base_url}/images/generations", json=payload)
        data = resp.json()
        item = data["data"][0]
        dest = Path(out_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if item.get("b64_json"):
            dest.write_bytes(base64.b64decode(item["b64_json"]))
        elif item.get("url"):
            dl = requests.get(item["url"], timeout=self.timeout)
            dl.raise_for_status()
            dest.write_bytes(dl.content)
        else:
            raise XAIError(f"Unexpected image response keys: {list(item.keys())}")
        if self.cost:
            self.cost.record(est, "image", label, mock=False)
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
        mdl = model or self.cfg["models"]["video"]
        max_dur = int(self.cfg["generation"].get("max_shot_duration", 15))
        dur = max(1, min(int(duration), max_dur))
        est = round(dur * float(self.cfg["pricing"].get("video_per_second_usd", 0.14)), 4)
        if self.cost:
            self.cost.check_can_spend(est, f"video:{label} ({dur}s)")

        # xAI grok-imagine-video-1.5 accepts up to 14 reference_images and up to 3 reference_audios
        ref_imgs = [{"url": image_to_data_uri(p)} for p in reference_image_paths[:14]]
        ref_auds = [{"voice_id": v.lower()} for v in voice_ids[:3] if v]

        payload: Dict[str, Any] = {
            "model": mdl,
            "prompt": prompt,
            "duration": dur,
            "aspect_ratio": aspect_ratio,
            "resolution": resolution,
        }
        if ref_imgs:
            payload["reference_images"] = ref_imgs
        if ref_auds:
            payload["reference_audios"] = ref_auds

        resp = self._request_with_retry("POST", f"{self.base_url}/videos/generations", json=payload)
        req_data = resp.json()
        request_id = req_data.get("request_id") or req_data.get("id")
        if not request_id:
            raise XAIError(f"Video generation did not return request_id: {req_data}")

        # Poll until done
        deadline = time.monotonic() + self.poll_timeout
        video_url = ""
        while time.monotonic() < deadline:
            time.sleep(self.poll_interval)
            poll = self._request_with_retry("GET", f"{self.base_url}/videos/{request_id}")
            pdata = poll.json()
            status = str(pdata.get("status", "")).lower()
            if status in ("done", "completed", "succeeded"):
                vid_obj = pdata.get("video") or {}
                video_url = vid_obj.get("url") or pdata.get("url", "")
                if not video_url:
                    raise XAIError(f"Video job {request_id} done but no video URL in response: {pdata}")
                break
            if status in ("failed", "error", "expired", "cancelled"):
                raise XAIError(f"Video job {request_id} {status}: {pdata}")
        if not video_url:
            raise XAIError(f"Video job {request_id} timed out after {self.poll_timeout}s")

        dl = requests.get(video_url, timeout=self.timeout * 2)
        dl.raise_for_status()
        dest = Path(out_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(dl.content)
        if self.cost:
            self.cost.record(est, "video", label, mock=False)
        return dest


class MockXAIClient(XAIClient):
    """Offline mock client: uses existing sample clips/refs if provided, else generates synthetic assets."""

    is_mock = True

    def __init__(
        self,
        cfg: Dict[str, Any],
        cost_tracker: Optional[CostTracker] = None,
        mock_clips_dir: Optional[str | Path] = None,
        mock_refs_dir: Optional[str | Path] = None,
    ):
        super().__init__(cfg, cost_tracker=cost_tracker)
        self.mock_clips_dir = Path(mock_clips_dir) if mock_clips_dir else None
        self.mock_refs_dir = Path(mock_refs_dir) if mock_refs_dir else None

    def list_voices(self) -> List[Dict[str, str]]:
        return [
            {"voice_id": "eve", "name": "Eve"},
            {"voice_id": "ara", "name": "Ara"},
            {"voice_id": "una", "name": "Una"},
            {"voice_id": "leo", "name": "Leo"},
            {"voice_id": "rex", "name": "Rex"},
            {"voice_id": "sal", "name": "Sal"},
        ]

    def chat_complete(
        self,
        system_prompt: str,
        user_prompt: str,
        model: Optional[str] = None,
        temperature: float = 0.7,
    ) -> str:
        est = float(self.cfg["pricing"].get("writer_per_call_usd", 0.02))
        if self.cost:
            self.cost.check_can_spend(est, "mock:writer")
            self.cost.record(est, "writer", "mock-writer", mock=True)
        idea = user_prompt.strip().splitlines()[0][:80]
        return f"""# TITLE: {idea} — Part 1

**Series:** Short Drama · 3 parts · 9:16 vertical · target 75–90 s after tight cut
**Hook caption (top box, 0–3 s):** They laughed at her silence. She owns the company.
**End card text (last 1 s):** Part 2
**Logline:** {idea}

**Look for every clip:**
Cinematic Nigerian drama, 35mm lens, shallow depth of field, warm Lagos daylight, natural skin tones, realistic faces, no text, no subtitles, no music in the clip, Nigerian English accents, 9:16 vertical.

---

## CHARACTERS
- **Ada**: a 27-year-old Nigerian woman, dark skin, braided hair, calm eyes, wears a plain blue dress.
- **Chief Kunle**: a 50-year-old Nigerian man, heavy build, grey beard, navy suit, arrogant expression.

## PLACES
- **Office lobby**: a bright modern Lagos office lobby with white marble floors and a glass reception desk.

---

## SCENE 1: Office lobby, morning

### SHOT 1 (HOOK, 8 s): Chief Kunle insults Ada
**Angles:** 0–2 s medium, Chief Kunle walks past Ada in the lobby · 2–5 s close-up, Chief Kunle glares down at her · 5–8 s close-up, Ada stays calm.
**CHIEF KUNLE** *(loudly)*: "Get out of my lobby! You do not belong here!"

### SHOT 2 (CLIFFHANGER, 8 s): Ada reveals the truth
**Angles:** 0–3 s close-up, Ada smiles quietly · 3–6 s medium, she holds up a golden access card · 6–8 s close-up, Chief Kunle freezes in shock.
**ADA** *(calmly)*: "Check the signature on your contract, Chief. I bought this building yesterday."
"""

    def _find_mock_ref(self, label: str) -> Optional[Path]:
        if not self.mock_refs_dir or not self.mock_refs_dir.exists():
            return None
        tokens = [t for t in label.lower().replace("-", "_").split("_") if len(t) >= 3]
        for p in sorted(self.mock_refs_dir.iterdir()):
            if p.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp"):
                continue
            stem = p.stem.lower()
            if stem == label.lower() or any(tok in stem for tok in tokens):
                return p
        return None

    def generate_image(
        self,
        prompt: str,
        out_path: str | Path,
        aspect_ratio: Optional[str] = None,
        model: Optional[str] = None,
        label: str = "image",
    ) -> Path:
        est = float(self.cfg["pricing"].get("image_per_unit_usd", 0.04))
        if self.cost:
            self.cost.check_can_spend(est, f"mock:image:{label}")
        dest = Path(out_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        existing = self._find_mock_ref(label)
        if existing:
            shutil.copy2(existing, dest)
        else:
            img = Image.new("RGB", (720, 1280), (32, 38, 52))
            draw = ImageDraw.Draw(img)
            font_path = self.cfg.get("cut", {}).get("font_file", "")
            try:
                fnt = ImageFont.truetype(font_path, 48) if font_path else ImageFont.load_default()
            except Exception:
                fnt = ImageFont.load_default()
            draw.rectangle([(40, 40), (680, 1240)], outline=(220, 180, 90), width=4)
            draw.text((80, 560), f"MOCK REF: {label}", fill=(255, 255, 255), font=fnt)
            img.save(dest)
        if self.cost:
            self.cost.record(est, "image", label, mock=True)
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
        dur = max(1, min(int(duration), int(self.cfg["generation"].get("max_shot_duration", 15))))
        est = round(dur * float(self.cfg["pricing"].get("video_per_second_usd", 0.14)), 4)
        if self.cost:
            self.cost.check_can_spend(est, f"mock:video:{label}")
        dest = Path(out_path)
        dest.parent.mkdir(parents=True, exist_ok=True)

        copied = False
        if self.mock_clips_dir and self.mock_clips_dir.exists():
            cand = self.mock_clips_dir / f"{label}.mp4"
            if cand.exists():
                shutil.copy2(cand, dest)
                copied = True

        if not copied:
            # Generate a tiny synthetic 720p 9:16 clip with a soft tone so ffmpeg/ffprobe tests work anywhere
            subprocess.run(
                [
                    "ffmpeg", "-v", "error", "-y",
                    "-f", "lavfi", "-i", f"color=c=#1e293b:s=720x1280:r=30:d={dur}",
                    "-f", "lavfi", "-i", f"sine=frequency=440:duration={dur}",
                    "-af", "volume=-25dB",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
                    str(dest),
                ],
                check=True,
            )

        if self.cost:
            self.cost.record(est, "video", label, mock=True)
        return dest
