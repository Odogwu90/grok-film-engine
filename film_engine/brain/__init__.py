"""Offline Directing Brain - pure Python story, cast, and script generator (zero AI, zero network)."""

from .generator import (
    BRAIN_GENRES,
    BRAIN_SETTINGS,
    DirectingBrain,
    generate_brain_script,
    generate_brain_series,
    rate_brain_history,
)

__all__ = [
    "BRAIN_GENRES",
    "BRAIN_SETTINGS",
    "DirectingBrain",
    "generate_brain_script",
    "generate_brain_series",
    "rate_brain_history",
]
