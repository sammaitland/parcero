"""Session files: what gets written, and that it survives being read back."""

from __future__ import annotations

import json
import time
import wave
from datetime import UTC, datetime, timedelta

import pytest

from parcero.config import Settings
from parcero.store import Session, latest_session_dir, read_jsonl, session_dirs


def test_session_writes_everything_in_one_folder(tmp_path):
    s = Session(tmp_path, {"pause_allowance": 4.0}, "the brief")
    assert json.loads((s.dir / "meta.json").read_text())["status"] == "open"
    assert (s.dir / "brief_used.md").read_text() == "the brief"

    s.start_clock()
    s.log_turn("partner", "¿Qué más?", interrupted=False)
    s.log_stt(
        "todo bien",
        {
            "words": [
                {"text": "todo", "start": 0.1, "end": 0.3, "type": "word", "logprob": -0.2},
                {"text": " ", "start": 0.3, "end": 0.35, "type": "spacing"},
                {"text": "bien", "start": 0.35, "end": 0.6, "type": "word", "logprob": -0.4},
            ]
        },
    )
    s.log_turn("user", "  todo bien  ")
    s.log_event("partner_start")
    s.write_audio(b"\x01\x00\x02\x00" * 16000, 16000, 2)  # one second of stereo
    s.close()

    turns = list(read_jsonl(s.dir / "transcript.jsonl"))
    assert [(t["n"], t["role"], t["text"]) for t in turns] == [
        (1, "partner", "¿Qué más?"),
        (2, "user", "todo bien"),
    ]
    assert turns[1]["user_turn"] == 1 and "user_turn" not in turns[0]

    stt = list(read_jsonl(s.dir / "stt.jsonl"))
    assert stt[0]["user_turn"] == 1  # logged before the turn closed, so it belongs to turn 1
    assert [w["text"] for w in stt[0]["words"]] == ["todo", "bien"]  # spacing entries dropped

    with wave.open(str(s.dir / "session.wav")) as wf:
        assert (wf.getnchannels(), wf.getframerate(), wf.getnframes()) == (2, 16000, 16000)

    meta = json.loads((s.dir / "meta.json").read_text())
    assert meta["status"] == "closed" and meta["user_turns"] == 1
    assert meta["settings"] == {"pause_allowance": 4.0}


def test_clock_measures_from_first_audio(tmp_path):
    s = Session(tmp_path, {}, "")
    assert s.t() is None and s.offset_of("2026-12-13T10:00:00+00:00") is None
    s.start_clock()
    time.sleep(0.05)
    assert 0.04 <= s.t() < 0.5
    s.start_clock()  # a second call must not reset it
    assert s.t() >= 0.04
    later = (datetime.now(UTC) + timedelta(seconds=10)).isoformat()
    assert 9.5 < s.offset_of(later) < 10.5
    assert s.offset_of("not a timestamp") is None
    s.close()


def test_writes_after_close_are_ignored_and_close_is_idempotent(tmp_path):
    s = Session(tmp_path, {}, "")
    s.write_audio(b"\x00\x00" * 100, 16000, 1)
    s.close()
    s.write_audio(b"\x00\x00" * 100, 16000, 1)  # a late chunk must not raise
    s.close()
    with wave.open(str(s.dir / "session.wav")) as wf:
        assert wf.getnframes() == 100


def test_sessions_in_the_same_second_get_separate_folders(tmp_path):
    a, b = Session(tmp_path, {}, ""), Session(tmp_path, {}, "")
    assert a.dir != b.dir
    assert session_dirs(tmp_path) == sorted([a.dir, b.dir])
    assert latest_session_dir(tmp_path) == sorted([a.dir, b.dir])[-1]
    assert latest_session_dir(tmp_path / "nowhere") is None


def test_settings_come_from_the_environment(monkeypatch):
    for name in (
        "PAUSE_ALLOWANCE",
        "TURN_MODE",
        "TTS_SPEED",
        "STT_SECONDARY_LANGUAGES",
        "AUTO_COACH",
    ):
        monkeypatch.delenv(name, raising=False)
    default = Settings.from_env()
    assert (default.pause_allowance, default.turn_mode, default.tts_speed) == (3.0, "timeout", None)

    monkeypatch.setenv("PAUSE_ALLOWANCE", "6.5")
    monkeypatch.setenv("TURN_MODE", "Timeout")
    monkeypatch.setenv("TTS_SPEED", "0.9")
    monkeypatch.setenv("STT_SECONDARY_LANGUAGES", "en, pt")
    monkeypatch.setenv("AUTO_COACH", "0")
    cfg = Settings.from_env()
    assert (cfg.pause_allowance, cfg.turn_mode, cfg.tts_speed) == (6.5, "timeout", 0.9)
    assert cfg.stt_secondary_languages == ("en", "pt") and cfg.auto_coach is False
    assert cfg.snapshot()["stt_secondary_languages"] == ["en", "pt"]


@pytest.mark.parametrize(
    "name,value",
    [
        ("TURN_MODE", "psychic"),
        ("PAUSE_ALLOWANCE", "60"),
        ("TTS_SPEED", "2"),
        ("PAUSE_ALLOWANCE", "soon"),
    ],
)
def test_out_of_range_dials_are_rejected(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError):
        Settings.from_env()
