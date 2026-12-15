"""The coach, with the model replaced by a stand-in."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from parcero import review as rv
from parcero.store import append_jsonl, read_jsonl, write_json


def make_session(data, name, lines, words_per_turn=None, latencies=()):
    """Write a finished session folder the way bot.py would."""
    d = data / "sessions" / name
    d.mkdir(parents=True)
    user_turn = 0
    for n, (role, text) in enumerate(lines, start=1):
        record = {"n": n, "role": role, "text": text, "t_start": n * 5.0, "t_logged": n * 5.0 + 2}
        if role == "user":
            user_turn += 1
            record["user_turn"] = user_turn
            words = (words_per_turn or {}).get(user_turn)
            if words:
                append_jsonl(
                    d / "stt.jsonl",
                    {
                        "user_turn": user_turn,
                        "t": n * 5.0,
                        "text": text,
                        "words": [
                            {"text": w, "start": 0, "end": 0, "logprob": lp} for w, lp in words
                        ],
                    },
                )
        append_jsonl(d / "transcript.jsonl", record)
    for seconds in latencies:
        append_jsonl(
            d / "events.jsonl", {"t": 1.0, "event": "response_latency", "seconds": seconds}
        )
    write_json(
        d / "meta.json",
        {"id": name, "duration_seconds": 120.0, "settings": {"pause_allowance": 4.0}},
    )
    return d


LINES = [
    ("partner", "¡Quiubo, parce! ¿Qué más?"),
    ("user", "Hola, todo bien. Ayer yo fue al mercado."),
    ("partner", "¿Ah, fuiste al mercado? ¿Y qué compraste?"),
    ("user", "Compré frutas y, how do you say, cheese."),
]


def a_review(**overrides) -> rv.Review:
    base = dict(
        summary="Comfortable in the present; past tense endings slip.",
        strengths=["Kept going after the stumble on 'cheese'."],
        errors=[
            rv.ErrorItem(
                line=2,
                said="yo fue",
                better="yo fui",
                category="verb_conjugation",
                note="First person preterite of ir is fui.",
            ),
            rv.ErrorItem(
                line=4,
                said="cheese",
                better="queso",
                category="english_fallback",
                note="Fell back to English.",
                uncertain=False,
            ),
            rv.ErrorItem(
                line=4,
                said="frutas",
                better="fruta",
                category="other",
                note="Possibly misheard.",
                uncertain=True,
            ),
        ],
        vocab_gaps=[rv.VocabGap(wanted="cheese", spanish="queso")],
        avoidance=["No attempt at the imperfect when describing the market."],
        targets=[
            rv.Target(
                name="Preterite, first person",
                why="Recurs.",
                how_to_elicit="Ask what he did yesterday.",
            )
        ],
        next_session_brief="Have him tell you about his last trip, step by step.",
    )
    base.update(overrides)
    return rv.Review(**base)


class StructuredClient:
    """An SDK whose structured-output call works."""

    def __init__(self, review):
        self.calls = []
        self.messages = SimpleNamespace(parse=self._parse)
        self._review = review

    def _parse(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(parsed_output=self._review)


class PlainOnlyClient:
    """An SDK whose structured-output call fails, forcing the plain-JSON path."""

    def __init__(self, review, wrap="Here you go:\n```json\n{}\n```"):
        self.messages = SimpleNamespace(parse=self._parse, create=self._create)
        self._text = wrap.format(review.model_dump_json()) if "{}" in wrap else wrap
        self.create_calls = []

    def _parse(self, **kwargs):
        raise TypeError("output_format not supported")

    def _create(self, **kwargs):
        self.create_calls.append(kwargs)
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=self._text)])


def test_numbers_are_computed_from_the_files(tmp_path):
    d = make_session(tmp_path, "2026-12-13_100000", LINES, latencies=[1.0, 2.0, 5.0])
    stats = rv.session_stats(d)
    assert stats["user_turns"] == 2
    assert stats["user_words"] == 8 + 8  # counted by hand from LINES
    assert stats["partner_words"] == 4 + 7
    assert stats["user_word_share"] == round(16 / 27, 3)
    assert stats["minutes"] == 2.0
    assert stats["user_words_per_session_minute"] == 8.0
    assert stats["response_latency_median_s"] == 2.0
    assert stats["response_latency_p90_s"] == 4.4  # linear interpolation between 2 and 5
    assert stats["settings"] == {"pause_allowance": 4.0}


def test_word_count_handles_spanish():
    assert rv.count_words("¿Ah, fuiste al mercado? ¡Qué bacano!") == 6
    assert rv.count_words("") == 0
    assert rv.count_words("niño, canción, pingüino") == 3


def test_low_confidence_words_are_the_bottom_of_this_session(tmp_path):
    confident = [(f"w{i}", -0.05) for i in range(38)]
    words = {1: confident[:19] + [("fue", -2.5)], 2: confident[19:] + [("queso", -1.9)]}
    d = make_session(tmp_path, "2026-12-13_100000", LINES, words_per_turn=words)
    flagged = rv.low_confidence_words(d, share=0.05)
    assert [w["text"] for w in flagged] == ["fue", "queso"]  # least confident first
    assert [w["line"] for w in flagged] == [2, 4]  # mapped to transcript lines


def test_low_confidence_is_silent_when_there_is_too_little_to_rank(tmp_path):
    d = make_session(tmp_path, "2026-12-13_100000", LINES, words_per_turn={1: [("fue", -3.0)]})
    assert rv.low_confidence_words(d) == []


def test_message_shows_the_model_the_evidence(tmp_path):
    d = make_session(tmp_path, "2026-12-13_100000", LINES)
    message = rv.build_message(
        rv.load_transcript(d),
        [{"line": 2, "text": "fue", "logprob": -2.5}],
        rv.session_stats(d),
        {"sessions_reviewed_before": 0, "recent_sessions": [], "recent_errors": []},
        "Mateo",
    )
    assert "[2] SAM: Hola, todo bien. Ayer yo fue al mercado." in message
    assert "[3] MATEO: ¿Ah, fuiste al mercado?" in message
    assert '- line 2: "fue"' in message


def test_structured_path(tmp_path):
    client = StructuredClient(a_review())
    result = rv.run_review(client, "claude-opus-5-5", "the transcript")
    assert result.errors[0].better == "yo fui"
    call = client.calls[0]
    assert call["model"] == "claude-opus-5-5" and call["output_format"] is rv.Review
    assert "err in either direction" in call["system"]


def test_plain_json_fallback(tmp_path):
    client = PlainOnlyClient(a_review())
    result = rv.run_review(client, "claude-opus-5-5", "the transcript")
    assert result.targets[0].name == "Preterite, first person"
    assert '"next_session_brief"' in client.create_calls[0]["messages"][0]["content"]  # schema sent


def test_a_bad_key_is_not_retried():
    class AuthenticationError(Exception):
        pass

    def refuse(**kwargs):
        raise AuthenticationError("invalid x-api-key")

    calls = []
    client = SimpleNamespace(
        messages=SimpleNamespace(parse=refuse, create=lambda **k: calls.append(k))
    )
    with pytest.raises(RuntimeError, match="invalid x-api-key"):
        rv.run_review(client, "claude-opus-5-5", "the transcript")
    assert calls == []


def test_both_paths_failing_is_reported_not_swallowed():
    client = PlainOnlyClient(a_review(), wrap="I could not do that.")
    with pytest.raises(RuntimeError, match="failed twice"):
        rv.run_review(client, "claude-opus-5-5", "the transcript")


def test_saving_writes_review_error_log_and_next_brief(tmp_path):
    d = make_session(tmp_path, "2026-12-13_100000", LINES)
    flagged = [{"line": 2, "text": "fue", "logprob": -2.5}]
    rv.save_review(d, tmp_path, a_review(), rv.session_stats(d), flagged)
    assert "## Where the recogniser hesitated" in (d / "review.md").read_text()
    assert "[2] fue" in (d / "review.md").read_text()
    assert json.loads((d / "stats.json").read_text())["low_confidence_words"] == flagged

    assert json.loads((d / "review.json").read_text())["errors"][0]["said"] == "yo fue"
    md = (d / "review.md").read_text()
    assert "## Suggested corrections (1)" in md and "## Uncertain" in md and '"yo fue" → "yo fui"' in md
    assert "hide mistakes or introduce them" in md

    log = list(read_jsonl(tmp_path / "errors.jsonl"))
    assert [e["session"] for e in log] == ["2026-12-13_100000"] * 3

    brief = (tmp_path / "brief.md").read_text()
    assert brief.startswith("Have him tell you about his last trip")
    assert "- Preterite, first person: Ask what he did yesterday." in brief


def test_re_reviewing_replaces_rather_than_duplicates(tmp_path):
    d = make_session(tmp_path, "2026-12-13_100000", LINES)
    rv.save_review(d, tmp_path, a_review(), rv.session_stats(d))
    rv.save_review(d, tmp_path, a_review(errors=[]), rv.session_stats(d))
    assert list(read_jsonl(tmp_path / "errors.jsonl")) == []


def test_reviewing_an_old_session_does_not_overwrite_a_newer_brief(tmp_path):
    old = make_session(tmp_path, "2026-12-13_100000", LINES)
    new = make_session(tmp_path, "2026-12-14_100000", LINES)
    rv.save_review(new, tmp_path, a_review(next_session_brief="NEW"), rv.session_stats(new))
    rv.save_review(old, tmp_path, a_review(next_session_brief="OLD"), rv.session_stats(old))
    assert (tmp_path / "brief.md").read_text().startswith("NEW")
    sessions = [e["session"] for e in read_jsonl(tmp_path / "errors.jsonl")]
    assert sessions == sorted(sessions)  # log stays in session order


def test_history_summarises_earlier_sessions_only(tmp_path):
    first = make_session(tmp_path, "2026-12-13_100000", LINES)
    second = make_session(tmp_path, "2026-12-14_100000", LINES)
    make_session(tmp_path, "2026-12-15_100000", LINES)
    rv.save_review(first, tmp_path, a_review(), rv.session_stats(first))
    rv.save_review(second, tmp_path, a_review(), rv.session_stats(second))

    past = rv.history(tmp_path, before="2026-12-15_100000")
    assert past["sessions_reviewed_before"] == 2
    assert past["recent_sessions"][0]["targets"] == ["Preterite, first person"]
    # Uncertain items are not counted as errors.
    assert past["recent_sessions"][0]["errors_by_category"] == {
        "verb_conjugation": 1,
        "english_fallback": 1,
    }
    assert len(past["recent_errors"]) == 4
    assert not any(e["said"] == "frutas" for e in past["recent_errors"])

    assert rv.history(tmp_path, before="2026-12-13_100000")["sessions_reviewed_before"] == 0
