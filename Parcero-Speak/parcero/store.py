"""Session files on disk.

One session = one browser connect-to-disconnect. Each gets a folder:

    data/sessions/2026-12-13_103300/
        session.wav       stereo, continuous: you on the left, partner on the right
        transcript.jsonl  one line per finished turn, in order
        stt.jsonl         raw speech-to-text segments: word timings and confidence
        events.jsonl      speaking start/stop and response-latency measurements
        meta.json         the settings in force, start and end times
        brief_used.md     the brief the partner was given

Everything is append-only and flushed as it is written, so a crash loses at
most the last few seconds. The `t` field on every record is seconds from the
start of session.wav, which is what lets later code line text up with audio.
"""

from __future__ import annotations

import json
import time
import wave
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SESSIONS_DIRNAME = "sessions"


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def read_jsonl(path: Path) -> Iterator[dict]:
    if not path.exists():
        return
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                yield json.loads(line)


def append_jsonl(path: Path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def session_dirs(data: Path) -> list[Path]:
    """All session folders, oldest first (names sort chronologically)."""
    root = data / SESSIONS_DIRNAME
    if not root.exists():
        return []
    return sorted(p for p in root.iterdir() if p.is_dir())


def latest_session_dir(data: Path) -> Path | None:
    dirs = session_dirs(data)
    return dirs[-1] if dirs else None


class Session:
    """Writer for one live session."""

    def __init__(self, data: Path, settings: dict, brief: str):
        stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
        self.dir = data / SESSIONS_DIRNAME / stamp
        suffix = 1
        while self.dir.exists():  # two sessions started within the same second
            suffix += 1
            self.dir = data / SESSIONS_DIRNAME / f"{stamp}_{suffix}"
        self.dir.mkdir(parents=True)

        self.id = self.dir.name
        self.started_at = now_iso()
        self._settings = settings
        self._wav: wave.Wave_write | None = None
        self._closed = False
        self._seq = 0
        self.user_turns = 0
        self.nonempty_turns = 0

        # Clock: zero is the first sample of session.wav.
        self._t0_monotonic: float | None = None
        self._t0_epoch: float | None = None

        (self.dir / "brief_used.md").write_text(brief, encoding="utf-8")
        self._write_meta(status="open")

    # -- clock ---------------------------------------------------------

    def start_clock(self) -> None:
        """Call on the first audio frame recorded. Later calls do nothing."""
        if self._t0_monotonic is None:
            self._t0_monotonic = time.monotonic()
            self._t0_epoch = time.time()

    def t(self) -> float | None:
        """Seconds since recording started, or None before it has."""
        if self._t0_monotonic is None:
            return None
        return round(time.monotonic() - self._t0_monotonic, 3)

    def offset_of(self, iso: str | None) -> float | None:
        """Convert an ISO timestamp to seconds since recording started."""
        if not iso or self._t0_epoch is None:
            return None
        try:
            return round(datetime.fromisoformat(iso).timestamp() - self._t0_epoch, 3)
        except ValueError:
            return None

    # -- records -------------------------------------------------------

    def log_turn(
        self,
        role: str,
        text: str | None,
        started_at: str | None = None,
        interrupted: bool | None = None,
        support: list[str] | None = None,
        scene: str | None = None,
    ) -> int:
        """Append a finished turn to the transcript. Returns its line number."""
        self._seq += 1
        record: dict[str, Any] = {"n": self._seq, "role": role, "text": (text or "").strip()}
        if role == "user":
            self.user_turns += 1
            record["user_turn"] = self.user_turns
            if record["text"]:
                self.nonempty_turns += 1
        if support:
            record["support"] = support
        if scene:
            record["scene"] = scene
        record["t_start"] = self.offset_of(started_at)
        record["t_logged"] = self.t()
        if interrupted is not None:
            record["interrupted"] = interrupted
        append_jsonl(self.dir / "transcript.jsonl", record)
        return self._seq

    def log_stt(self, text: str, result: Any) -> None:
        """Append one committed speech-to-text segment with its word detail."""
        words = None
        if isinstance(result, dict) and isinstance(result.get("words"), list):
            words = [
                {k: w.get(k) for k in ("text", "start", "end", "logprob")}
                for w in result["words"]
                if isinstance(w, dict) and w.get("type", "word") == "word"
            ]
        append_jsonl(
            self.dir / "stt.jsonl",
            # Segments arrive before their turn is closed, so they belong to
            # the turn that is currently open: the next one to be logged.
            {"user_turn": self.user_turns + 1, "t": self.t(), "text": text, "words": words},
        )

    def log_event(self, kind: str, **fields: Any) -> None:
        append_jsonl(self.dir / "events.jsonl", {"t": self.t(), "event": kind, **fields})

    # -- audio ---------------------------------------------------------

    def write_audio(self, pcm: bytes, sample_rate: int, channels: int) -> None:
        """Append a chunk of 16-bit PCM to session.wav."""
        if self._closed or not pcm:
            return
        if self._wav is None:
            self._wav = wave.open(str(self.dir / "session.wav"), "wb")
            self._wav.setnchannels(channels)
            self._wav.setsampwidth(2)
            self._wav.setframerate(sample_rate)
        self._wav.writeframes(pcm)

    # -- lifecycle -----------------------------------------------------

    def _write_meta(self, **extra: Any) -> None:
        write_json(
            self.dir / "meta.json",
            {
                "id": self.id,
                "started_at": self.started_at,
                "settings": self._settings,
                **extra,
            },
        )

    def close(self, *, review_expected=False) -> None:
        if self._closed:
            return
        self._closed = True
        if self._wav is not None:
            self._wav.close()
        self._write_meta(
            status="closed",
            review_expected=review_expected,
            ended_at=now_iso(),
            duration_seconds=self.t(),
            user_turns=self.user_turns,
        )
