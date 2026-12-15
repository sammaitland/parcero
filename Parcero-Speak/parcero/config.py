"""Settings, read once from the environment (.env).

Every session stores a snapshot of these in its meta.json, so any later
analysis can condition on the dials that were in force (pause allowance,
turn mode, speed, models).
"""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
PROMPTS_DIR = ROOT / "prompts"

TURN_MODES = ("smart", "timeout")


def load_settings_files() -> None:
    # Reuse the existing credentials. Local settings can override this profile.
    load_dotenv(ROOT.parent / "parcero-v0.2" / ".env", override=True)
    load_dotenv(ROOT / "easy.env", override=True)
    load_dotenv(ROOT / ".env", override=True)


def data_dir() -> Path:
    """Where recordings, transcripts, reviews and the error log live."""
    path = Path(os.getenv("PARCERO_DATA_DIR") or ROOT / "data").expanduser()
    return path if path.is_absolute() else ROOT / path


def _text(name: str, default: str) -> str:
    value = os.getenv(name, "").strip()
    return value or default


def _number(name: str, default: float | None) -> float | None:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number, got {raw!r}") from exc


def _flag(name: str, default: bool) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Settings:
    partner_name: str = "Mateo"
    voice_id: str = ""

    # Difficulty dials
    pause_allowance: float = 3.0
    turn_mode: str = "timeout"
    tts_speed: float | None = None

    # Session shape
    session_minutes: float = 50.0
    auto_coach: bool = True

    # Models
    live_model: str = "claude-haiku-5-5"
    coach_model: str = "claude-opus-5-5"
    tts_model: str = "eleven_flash_v2_5"
    stt_model: str = "scribe_v2_realtime"
    stt_secondary_languages: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.turn_mode not in TURN_MODES:
            raise ValueError(f"TURN_MODE must be one of {TURN_MODES}, got {self.turn_mode!r}")
        if not 0.3 <= self.pause_allowance <= 20:
            raise ValueError("PAUSE_ALLOWANCE must be between 0.3 and 20 seconds")
        if self.tts_speed is not None and not 0.7 <= self.tts_speed <= 1.2:
            raise ValueError("TTS_SPEED must be between 0.7 and 1.2 (or blank)")
        if self.session_minutes < 0:
            raise ValueError("SESSION_MINUTES cannot be negative")

    @classmethod
    def from_env(cls) -> Settings:
        langs = tuple(
            part.strip()
            for part in os.getenv("STT_SECONDARY_LANGUAGES", "").split(",")
            if part.strip()
        )
        return cls(
            partner_name=_text("PARTNER_NAME", cls.partner_name),
            voice_id=_text("ELEVENLABS_VOICE_ID", ""),
            pause_allowance=_number("PAUSE_ALLOWANCE", cls.pause_allowance),
            turn_mode=_text("TURN_MODE", cls.turn_mode).lower(),
            tts_speed=_number("TTS_SPEED", None),
            session_minutes=_number("SESSION_MINUTES", cls.session_minutes),
            auto_coach=_flag("AUTO_COACH", cls.auto_coach),
            live_model=_text("LIVE_MODEL", cls.live_model),
            coach_model=_text("COACH_MODEL", cls.coach_model),
            tts_model=_text("TTS_MODEL", cls.tts_model),
            stt_model=_text("STT_MODEL", cls.stt_model),
            stt_secondary_languages=langs,
        )

    def snapshot(self) -> dict:
        """Plain dict for meta.json."""
        out = asdict(self)
        out["stt_secondary_languages"] = list(self.stt_secondary_languages)
        return out


def missing_keys(*, live: bool) -> list[str]:
    """Names of required environment variables that are not set."""
    needed = ["ANTHROPIC_API_KEY"]
    if live:
        needed += ["ELEVENLABS_API_KEY", "ELEVENLABS_VOICE_ID"]
    return [name for name in needed if not os.getenv(name, "").strip()]
