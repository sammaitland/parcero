"""The difficulty dial, tested with the real voice-activity detector.

Synthetic Spanish speech is played into the microphone: the first half of a
sentence, a 1.5 second pause, then the rest.

    "Ayer fui al mercado con mi hermano porque queríamos comprar"
    ... 1.5 s ...
    "unas frutas para el desayuno."

The real Silero detector and the real `timeout` turn strategy decide when the
turn is over. With a pause allowance longer than the pause, that is one turn.
With a shorter one, the partner jumps in and it becomes two.

`smart` mode is deliberately not asserted here. Its end-of-turn model judges
from intonation, and these fixtures are synthesized phrase by phrase, so the
first half is spoken with sentence-final intonation that a real mid-sentence
pause would not have. It has to be judged on a real voice.
"""

from __future__ import annotations

import asyncio

import pytest
from rig import VadDrivenSTT, live_session, silence, speech, wait_for

from parcero.review import session_stats

FIRST_HALF = "Ayer fui al mercado con mi hermano porque queríamos comprar"
SECOND_HALF = "unas frutas para el desayuno."
PAUSE = 1.5


def stt(_microphone):
    return VadDrivenSTT([FIRST_HALF, SECOND_HALF])


async def speak_with_a_pause(session):
    await asyncio.sleep(1.2)  # let the partner's greeting finish
    session.microphone.play(speech("a") + silence(PAUSE) + speech("b"))


@pytest.mark.asyncio
async def test_a_pause_inside_the_allowance_keeps_the_turn_open(tmp_path, monkeypatch):
    env = {"TURN_MODE": "timeout", "PAUSE_ALLOWANCE": "3.0"}
    async with live_session(tmp_path, monkeypatch, stt=stt, env=env) as session:
        await speak_with_a_pause(session)
        await wait_for(lambda: session.count("partner") >= 2, timeout=20)

    turns = session.turns()
    assert [t["role"] for t in turns] == ["partner", "user", "partner"]
    assert turns[1]["text"] == f"{FIRST_HALF} {SECOND_HALF}"  # one turn, both halves

    events = session.events()
    kinds = [e["event"] for e in events]
    # The detector heard two bursts of voice, but only one turn was declared.
    assert kinds.count("user_voice_start") == 2 and kinds.count("user_voice_stop") == 2
    assert kinds.count("user_turn_start") == 1 and kinds.count("user_turn_stop") == 1

    stats = session_stats(session.dir)
    assert stats["user_reply_gap_n"] == 1
    assert 0.7 < stats["user_reply_gap_median_s"] < 2.0
    assert stats["within_turn_pause_n"] == 1
    assert 1.0 < stats["within_turn_pause_median_s"] < 2.5

    # The partner waited the allowance out, and the wait was measured.
    latency = [e["seconds"] for e in events if e["event"] == "response_latency"]
    assert len(latency) == 1 and 3.0 <= latency[0] < 4.0


@pytest.mark.asyncio
async def test_a_pause_beyond_the_allowance_hands_the_turn_over(tmp_path, monkeypatch):
    env = {"TURN_MODE": "timeout", "PAUSE_ALLOWANCE": "0.6"}
    async with live_session(tmp_path, monkeypatch, stt=stt, env=env) as session:
        await speak_with_a_pause(session)
        await wait_for(lambda: session.count("partner") >= 3, timeout=20)

    turns = session.turns()
    assert [t["role"] for t in turns] == ["partner", "user", "partner", "user", "partner"]
    assert turns[1]["text"] == FIRST_HALF and turns[3]["text"] == SECOND_HALF

    latency = [e["seconds"] for e in session.events() if e["event"] == "response_latency"]
    assert len(latency) == 2 and all(0.6 <= s < 1.5 for s in latency)
