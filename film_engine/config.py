"""Configuration loader, Windows-safe UTF-8 helpers, and budget tracker."""

from __future__ import annotations

import copy
import json
import os
import platform
import sys
from pathlib import Path
from typing import Any, Dict, Optional

ENGINE_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = ENGINE_ROOT / "config.default.json"


def ensure_utf8_stdio() -> None:
    """Prevent UnicodeEncodeError on Windows cp1252 consoles."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def safe_print(*args: Any, **kwargs: Any) -> None:
    """Print safely even on non-UTF-8 terminals."""
    text = " ".join(str(a) for a in args)
    try:
        print(text, **kwargs)
    except UnicodeEncodeError:
        cleaned = text.encode("ascii", errors="replace").decode("ascii")
        print(cleaned, **kwargs)


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def _read_config_file(path: Path) -> Dict[str, Any]:
    raw = path.read_text(encoding="utf-8")
    suffix = path.suffix.lower()
    if suffix in (".yaml", ".yml"):
        try:
            import yaml  # type: ignore
        except ImportError as exc:
            raise RuntimeError(
                f"PyYAML is required to load {path}. Install PyYAML or use a .json config."
            ) from exc
        data = yaml.safe_load(raw) or {}
    else:
        data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError(f"Config file {path} must contain a JSON/YAML object.")
    return data


def detect_default_font() -> tuple[str, str]:
    """Return (font_family_name, font_file_path) that exists on Windows or Linux."""
    candidates = []
    if platform.system() == "Windows":
        win_fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        candidates = [
            ("Arial", win_fonts / "arialbd.ttf"),
            ("Segoe UI", win_fonts / "segoeuib.ttf"),
            ("Calibri", win_fonts / "calibrib.ttf"),
            ("DejaVu Sans", win_fonts / "DejaVuSans-Bold.ttf"),
        ]
    else:
        candidates = [
            ("DejaVu Sans", Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")),
            ("Liberation Sans", Path("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf")),
            ("FreeSans", Path("/usr/share/fonts/truetype/freefont/FreeSansBold.ttf")),
        ]
    for name, fpath in candidates:
        if fpath.exists():
            return name, str(fpath)
    return ("Arial" if platform.system() == "Windows" else "DejaVu Sans"), ""


def load_dotenv_file() -> None:
    """Load key=value pairs from .env in engine root or CWD without overriding existing env vars."""
    for env_path in (ENGINE_ROOT / ".env", Path.cwd() / ".env"):
        if not env_path.exists():
            continue
        try:
            for raw in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, _, v = line.partition("=")
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k and k not in os.environ:
                    os.environ[k] = v
        except Exception:
            pass


def load_config(config_path: Optional[str | Path] = None) -> Dict[str, Any]:
    """Load default config merged with optional user config file."""
    load_dotenv_file()
    cfg = _read_config_file(DEFAULT_CONFIG_PATH)
    if config_path:
        p = Path(config_path)
        if p.exists():
            cfg = _deep_merge(cfg, _read_config_file(p))
    # Auto-detect font if blank
    font_name = cfg.get("cut", {}).get("font_name", "")
    font_file = cfg.get("cut", {}).get("font_file", "")
    if not font_name or not font_file:
        det_name, det_file = detect_default_font()
        if not font_name:
            cfg["cut"]["font_name"] = det_name
        if not font_file:
            cfg["cut"]["font_file"] = det_file
    # Resolve relative music_folder against ENGINE_ROOT if it doesn't exist in CWD
    music_dir = Path(cfg["cut"].get("music_folder", "music"))
    if not music_dir.is_absolute() and not music_dir.exists():
        candidate = ENGINE_ROOT / music_dir
        if candidate.exists():
            cfg["cut"]["music_folder"] = str(candidate)
    outro_val = str(cfg["cut"].get("outro_path", "") or "").strip()
    if outro_val:
        outro_p = Path(outro_val)
        if not outro_p.is_absolute() and not outro_p.exists():
            candidate = ENGINE_ROOT / outro_p
            if candidate.exists():
                cfg["cut"]["outro_path"] = str(candidate)
    return cfg


class BudgetExceededError(RuntimeError):
    """Raised before making an API call that would exceed the configured film budget."""


class CostTracker:
    """Tracks estimated USD spend across image, video, and LLM calls with a hard cap."""

    def __init__(self, max_usd: float, spent_usd: float = 0.0, entries: Optional[list] = None):
        self.max_usd = float(max_usd)
        self.spent_usd = float(spent_usd)
        self.entries: list[Dict[str, Any]] = list(entries or [])

    def remaining(self) -> float:
        return max(0.0, round(self.max_usd - self.spent_usd, 4))

    def check_can_spend(self, amount_usd: float, label: str = "") -> None:
        if self.max_usd > 0 and (self.spent_usd + amount_usd) > (self.max_usd + 1e-6):
            raise BudgetExceededError(
                f"Budget cap ${self.max_usd:.2f} would be exceeded by {label or 'call'} "
                f"(${amount_usd:.2f}; already spent ${self.spent_usd:.2f})."
            )

    def record(self, amount_usd: float, kind: str, label: str, mock: bool = False) -> None:
        cost = 0.0 if mock else round(float(amount_usd), 4)
        self.spent_usd = round(self.spent_usd + cost, 4)
        self.entries.append({
            "kind": kind,
            "label": label,
            "usd": cost,
            "estimated_live_usd": round(float(amount_usd), 4),
            "mock": mock,
        })

    def to_dict(self) -> Dict[str, Any]:
        return {
            "max_usd": self.max_usd,
            "spent_usd": round(self.spent_usd, 4),
            "remaining_usd": self.remaining(),
            "estimated_live_total_usd": round(
                sum(float(e.get("estimated_live_usd", e.get("usd", 0.0))) for e in self.entries), 4
            ),
            "entries": self.entries,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any], default_max: float = 25.0) -> "CostTracker":
        return cls(
            max_usd=float(data.get("max_usd", default_max)),
            spent_usd=float(data.get("spent_usd", 0.0)),
            entries=list(data.get("entries", [])),
        )
