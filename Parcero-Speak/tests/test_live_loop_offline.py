"""Run the real live loop end to end with the network taken out (see rig.py).

What this proves: the pipeline wiring, the turn/transcript/event logging, the
recording, and the shutdown path all work together. What it cannot prove:
anything about the real services (accents, latency on a real connection).
That needs keys and a microphone.
"""

from __future__ import annotations

import json
import struct
import wave

import pytest
from pipecat.turns.user_turn_strategies import ExternalUserTurnStrategies
from rig import PARTNER_LINE, ScriptedUser, live_session, wait_for

from parcero.store import read_jsonl


@pytest.mark.asyncio
async def test_a_whole_session_offline(tmp_path, monkeypatch):
    async with live_session(
        tmp_path,
        monkeypatch,
        stt=ScriptedUser,
        turn_strategies=lambda cfg: ExternalUserTurnStrategies(),
    ) as session:
        for i, line in enumerate(["Hola Mateo, todo bien.", "Ayer yo fue al mercado."], start=1):
            await session.stt.say(line)
            await wait_for(
                lambda i=i: session.count("user") >= i and session.count("partner") >= i + 1
            )

    d = session.dir

    # Transcript: partner greets, then strict alternation, numbered in order.
    t = session.turns()
    assert [x["role"] for x in t] == ["partner", "user", "partner", "user", "partner"]
    assert [x["n"] for x in t] == [1, 2, 3, 4, 5]
    assert t[3]["text"] == "Ayer yo fue al mercado."  # the error survives verbatim
    assert t[3]["user_turn"] == 2
    assert all(x["text"] == PARTNER_LINE for x in t if x["role"] == "partner")

    # Speech-to-text detail: word timings and confidence, tied to the right turn.
    stt = list(read_jsonl(d / "stt.jsonl"))
    assert [s["user_turn"] for s in stt] == [1, 2]
    assert stt[1]["words"][2] == {"text": "fue", "start": 0.6, "end": 0.85, "logprob": -0.1}

    # Events: both sides' speaking boundaries were seen, with session-clock times.
    events = session.events()
    kinds = [e["event"] for e in events]
    assert kinds.count("user_turn_start") == 2 and kinds.count("user_turn_stop") == 2
    assert kinds.count("partner_start") >= 3 and kinds.count("partner_stop") >= 3
    assert all(e["t"] is not None and e["t"] >= 0 for e in events)

    # Recording: a valid stereo file containing sound on both channels.
    with wave.open(str(d / "session.wav")) as wf:
        assert (wf.getnchannels(), wf.getsampwidth(), wf.getframerate()) == (2, 2, 16000)
        frames = wf.readframes(wf.getnframes())
    samples = struct.unpack(f"<{len(frames) // 2}h", frames)
    left, right = samples[0::2], samples[1::2]
    assert any(abs(s) > 1000 for s in left), "nothing recorded on Sam's channel"
    assert any(abs(s) > 1000 for s in right), "nothing recorded on the partner's channel"

    # The logged clock indexes into the recording: where sound first appears on
    # each channel matches the time the event log gives for it.
    def onset(channel) -> float:
        return next(i for i, s in enumerate(channel) if abs(s) > 1000) / 16000

    first_partner = next(e["t"] for e in events if e["event"] == "partner_start")
    first_user = next(e["t"] for e in events if e["event"] == "user_turn_start")
    assert abs(onset(right) - first_partner) < 0.1
    assert abs(onset(left) - first_user) < 0.1

    # Meta: closed cleanly, with the dials that were in force.
    meta = json.loads((d / "meta.json").read_text())
    assert meta["status"] == "closed" and meta["user_turns"] == 2
    assert meta["settings"]["turn_mode"] in ("smart", "timeout")
    assert (d / "brief_used.md").read_text().startswith("First session")
