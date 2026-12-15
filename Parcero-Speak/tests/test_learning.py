"""Evidence, prior-day memory, an offline rehearsal and the two timing directions."""

import subprocess
import sys
from pathlib import Path

import pytest
from test_review import LINES, a_review, make_session

from parcero import review as rv
from parcero.learning import TargetCheck, planned_targets, validate_evidence
from parcero.store import read_jsonl, write_json
from parcero.timing import speaker_timing

TARGET = "Preterite, first person"


def check(**changes):
    base = {
        "target": TARGET,
        "outcome": "missed",
        "cue_line": 1,
        "answer_line": 2,
        "quote": "yo fue",
    }
    return TargetCheck(**{**base, **changes})


def planned_session(data, when):
    d = make_session(data, when, LINES)
    (d / "brief_used.md").write_text(rv.render_brief(a_review()), encoding="utf-8")
    return d


def test_tied_scores_are_not_arbitrarily_flagged(tmp_path):
    repeated = [("igual", -0.02)] * 40
    d = make_session(tmp_path, "A", LINES, words_per_turn={1: repeated})
    assert rv.low_confidence_words(d) == []
    words = [("fue", -0.0203), ("al", -0.0201), ("bien", -0.0201)] + repeated[:-3]
    e = make_session(tmp_path, "B", LINES, words_per_turn={1: words})
    assert rv.low_confidence_words(e) == [{"line": 2, "text": "fue", "logprob": -0.0203}]


@pytest.mark.parametrize(
    "line,said",
    [
        (99, "fue"),
        (3, "fuiste"),
        (2, "Ayer fui"),
        (2, "merc"),
        (4, ""),
        (2, "."),
    ],
)
def test_no_unsupported_quote_in_log_history_or_practice(tmp_path, line, said):
    d = planned_session(tmp_path, "A")
    bad = a_review().errors[0].model_copy(update={"line": line, "said": said})
    clean = rv.save_review(d, tmp_path, a_review(errors=[bad]), rv.session_stats(d))
    assert clean.errors == []
    assert not list(read_jsonl(tmp_path / "errors.jsonl"))
    assert rv.history(tmp_path, before="B")["recent_errors"] == []
    assert "No turns were selected" in (d / "practice.html").read_text()
    assert "Excluded a correction" in (d / "review.md").read_text()


def test_dedup_and_uncertainty_do_not_mutate_source(tmp_path):
    d = planned_session(tmp_path, "A")
    err = a_review().errors[0]
    review = a_review(errors=[err, err.model_copy(update={"uncertain": True})])
    clean = rv.save_review(d, tmp_path, review, rv.session_stats(d))
    assert len(clean.errors) == 1 and clean.errors[0].uncertain
    assert not err.uncertain


def test_flagged_phrase_is_unclear_and_does_not_become_a_firm_example(tmp_path):
    d = planned_session(tmp_path, "A")
    flags = [{"line": 2, "text": "fue,"}]
    review = rv.save_review(d, tmp_path, a_review(checks=[check()]), rv.session_stats(d), flags)
    assert review.errors[0].uncertain
    assert review.checks[0].outcome == "unclear"
    past = rv.history(tmp_path, before="B")
    assert [e["said"] for e in past["recent_errors"]] == ["cheese"]
    assert past["recent_sessions"][0]["checks"] == [{"target": TARGET, "outcome": "unclear"}]


def test_no_opening_is_distinct_from_missing_or_invalid_check(tmp_path):
    d = planned_session(tmp_path, "A")
    targets = planned_targets((d / "brief_used.md").read_text())
    assert targets == [TARGET]
    no = check(outcome="not_elicited", cue_line=0, answer_line=0, quote="")
    clean = rv.save_review(d, tmp_path, a_review(checks=[no]), rv.session_stats(d))
    assert clean.checks == [no]
    assert "not elicited" in (d / "review.md").read_text()
    for case in (
        [],
        [check(cue_line=3)],
        [check(quote="fui")],
        [check(), check()],
        [check(cue_line=2)],
        [check(target="other")],
        [check(outcome="not_elicited")],
    ):
        clean, issues = validate_evidence(a_review(checks=case), rv.load_transcript(d), [], targets)
        assert not clean.checks and issues


def test_history_keeps_older_days_visible_even_after_many_sessions_today(tmp_path):
    for i, date in enumerate(["2026-12-10"] * 2 + ["2026-12-12"] * 6):
        d = planned_session(tmp_path, f"{date}_10{i}000")
        outcome = "missed" if i == 0 else "assisted"
        rv.save_review(d, tmp_path, a_review(checks=[check(outcome=outcome)]), rv.session_stats(d))
    past = rv.history(tmp_path, before="2026-12-12_180000")
    assert len(past["recent_sessions"]) == 5
    assert past["first_checks_by_prior_day"] == {"2026-12-10": {TARGET: "missed"}}


def test_dry_run_reads_actual_plan_and_partner(tmp_path, monkeypatch):
    d = planned_session(tmp_path, "2026-12-13_100000")
    (tmp_path / "brief.md").write_text("Newer unrelated brief")
    write_json(d / "meta.json", {"settings": {"partner_name": "Lina"}})
    monkeypatch.setenv("PARCERO_DATA_DIR", str(tmp_path))
    coach = Path(__file__).resolve().parents[1] / "coach.py"
    result = subprocess.run(
        [sys.executable, str(coach), str(d), "--dry-run"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert TARGET in result.stdout and "LINA:" in result.stdout
    assert "Newer unrelated brief" not in result.stdout
    assert not (d / "review.json").exists()


def test_html_escapes_untrusted_text_groups_turns_and_handles_missing_wav(tmp_path):
    d = make_session(tmp_path, "A", [("partner", "<script>alert(3)</script>"), *LINES[1:]])
    rv.save_review(d, tmp_path, a_review(), rv.session_stats(d))
    html = (d / "practice.html").read_text()
    assert "<script>alert(3)" not in html
    assert "&lt;script&gt;" in html
    assert html.count("<article>") == 2 and "Check by ear" in html
    assert '<audio src="session.wav"' not in html
    assert "fruta</strong>" not in html


def event(kind, t, delay=None):
    e = {"t": t, "event": kind}
    if delay is not None:
        e["vad_delay_s"] = delay
    return e


def test_gaps_exclude_overlap_and_do_not_confuse_partner_latency_with_learner_latency():
    events = [
        event("partner_start", 0),
        event("partner_stop", 2),
        event("user_voice_start", 3.2, 0.2),
        event("user_voice_stop", 5.2, 0.2),
        event("user_voice_start", 6, 0.2),
        event("user_voice_stop", 8.2, 0.2),
        event("user_turn_stop", 11.2),
        event("partner_start", 12),
        event("response_latency", 12, None),
        event("user_voice_start", 12.5, 0.2),
        event("partner_stop", 12.6),
        event("user_voice_stop", 13.2, 0.2),
    ]
    assert speaker_timing(events) == {
        "user_reply_gap_median_s": 1.0,
        "user_reply_gap_n": 1,
        "within_turn_pause_median_s": 0.8,
        "within_turn_pause_n": 1,
        "user_overlap_starts": 1,
    }


def test_legacy_events_are_unmeasured():
    stats = speaker_timing(
        [event("partner_start", 0), event("partner_stop", 2), event("user_voice_start", 3.2)]
    )
    assert stats["user_reply_gap_median_s"] is None
    assert stats["user_overlap_starts"] is None


def test_recorded_rehearsal_links_audio_and_hides_feedback(tmp_path):
    import wave

    d = planned_session(tmp_path, "2026-12-11_110000")
    with wave.open(str(d / "session.wav"), "wb") as wav:
        wav.setparams((2, 2, 16000, 0, "NONE", "not compressed"))
        wav.writeframes(bytes(25 * 16000 * 4))
    rv.save_review(d, tmp_path, a_review(), rv.session_stats(d))
    html = (d / "practice.html").read_text()
    assert '<audio src="session.wav"' in html
    assert '<button data-start="4.650" data-end="7.000"' in html
    assert '<button data-start="9.650" data-end="12.000"' in html
    assert "<details>" in html and "<details open" not in html


def test_history_describes_the_actual_scenario(tmp_path):
    d = planned_session(tmp_path, "2026-12-11_110000")
    rv.save_review(d, tmp_path, a_review(next_session_brief="Something else"), rv.session_stats(d))
    past = rv.history(tmp_path, "2026-12-12_100000")
    assert past["recent_sessions"][0]["scenario_used"].startswith("Have him tell you")


def test_relative_data_path_is_stable_across_processes(tmp_path, monkeypatch):
    from parcero.config import ROOT, data_dir

    monkeypatch.setenv("PARCERO_DATA_DIR", "my-data")
    monkeypatch.chdir(tmp_path)
    assert data_dir() == ROOT / "my-data"
