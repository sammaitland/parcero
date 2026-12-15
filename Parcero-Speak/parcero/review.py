"""The coach: turn a finished session into a review, an error log and the next brief.

Division of labour, deliberately strict:

- Code computes every number (turns, words, shares, latencies).
- The model judges language (what was wrong, what to work on next).

The model never sees the audio. It sees the speech-to-text transcript, which
can hide or introduce errors, so it is handed the recogniser's
least-confident words to treat as uncertain.
"""

from __future__ import annotations

import json
import math
import re
import statistics
from collections import Counter
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from parcero.config import PROMPTS_DIR
from parcero.learning import (
    TARGET_HEADING,
    GoalResult,
    TargetCheck,
    checked_goals,
    planned_targets,
    quoted,
    used_brief,
    validate_evidence,
)
from parcero.practice import write_practice
from parcero.scenes import Plan, recommendation
from parcero.store import append_jsonl, read_jsonl, session_dirs, write_json
from parcero.timing import speaker_timing

Category = Literal[
    "verb_conjugation",
    "tense_aspect",
    "subjunctive",
    "agreement",
    "ser_estar",
    "por_para",
    "prepositions",
    "pronouns",
    "articles",
    "word_choice",
    "english_fallback",
    "word_order",
    "other",
]


class ErrorItem(BaseModel):
    line: int = Field(description="Line number of Sam's turn in the transcript")
    said: str = Field(description="Sam's words, quoted exactly from the transcript")
    better: str = Field(description="A natural corrected version")
    category: Category
    note: str = Field(description="Why, in English, 20 words at most")
    uncertain: bool = Field(
        default=False,
        description="True if this may be a speech-recognition artefact rather than Sam's error",
    )


class VocabGap(BaseModel):
    wanted: str = Field(description="What he was trying to say, in English")
    spanish: str = Field(description="The Spanish he needed")


class Target(BaseModel):
    name: str
    why: str
    how_to_elicit: str = Field(description="How the partner can make him need this")


class Review(BaseModel):
    summary: str
    strengths: list[str]
    errors: list[ErrorItem]
    vocab_gaps: list[VocabGap]
    avoidance: list[str]
    targets: list[Target]
    next_session_brief: str
    checks: list[TargetCheck] = Field(default_factory=list)
    goals: list[GoalResult] = Field(default_factory=list)


# --------------------------------------------------------------------------
# Numbers: computed by code, never by the model
# --------------------------------------------------------------------------

_WORD = re.compile(r"[^\W\d_]+(?:['’-][^\W\d_]+)*", re.UNICODE)


def count_words(text: str) -> int:
    return len(_WORD.findall(text or ""))


def load_transcript(session_dir: Path) -> list[dict]:
    return [t for t in read_jsonl(session_dir / "transcript.jsonl") if t.get("text")]


def _quantile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    pos = q * (len(ordered) - 1)
    lower = int(pos)
    upper = min(lower + 1, len(ordered) - 1)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (pos - lower)


def session_stats(session_dir: Path) -> dict:
    transcript = load_transcript(session_dir)
    user = [t for t in transcript if t["role"] == "user"]
    partner = [t for t in transcript if t["role"] == "partner"]
    user_words = sum(count_words(t["text"]) for t in user)
    partner_words = sum(count_words(t["text"]) for t in partner)

    meta_path = session_dir / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
    seconds = meta.get("duration_seconds")
    if not seconds:  # session still open or crashed: fall back to the last logged time
        times = [t.get("t_logged") for t in transcript if t.get("t_logged")]
        seconds = max(times) if times else None
    minutes = round(seconds / 60, 2) if seconds else None

    events = list(read_jsonl(session_dir / "events.jsonl"))
    latencies = [
        e["seconds"]
        for e in events
        if e.get("event") == "response_latency" and isinstance(e.get("seconds"), (int, float))
    ]

    support = [e for e in events if e.get("event") == "support" and e.get("action") != "resume"]
    plan = meta.get("settings", {}).get("plan")
    total = user_words + partner_words
    return {
        "minutes": minutes,
        "support": dict(Counter(e["action"] for e in support)),
        "practice_mode": Plan.model_validate(plan).mode if plan else None,
        "user_turns": len(user),
        "user_words": user_words,
        "partner_words": partner_words,
        "user_word_share": round(user_words / total, 3) if total else None,
        "user_words_per_turn": round(user_words / len(user), 1) if user else None,
        "user_words_per_session_minute": round(60 * user_words / seconds, 1) if seconds else None,
        **speaker_timing(events),
        # From Sam's voice stopping to the partner's starting; includes the
        # pause allowance whenever it was used.
        "response_latency_median_s": round(statistics.median(latencies), 2) if latencies else None,
        "response_latency_p90_s": round(_quantile(latencies, 0.9), 2) if latencies else None,
        "settings": meta.get("settings", {}),
    }


def low_confidence_words(session_dir: Path, share: float = 0.05, cap: int = 40) -> list[dict]:
    """The words the recogniser was least sure of in this session.

    Relative, not absolute: the bottom `share` of this session's words by
    log-probability. An absolute threshold would need calibrating against
    real recordings first, which has not been done yet.
    """
    line_of_turn = {
        t["user_turn"]: t["n"] for t in load_transcript(session_dir) if t["role"] == "user"
    }
    scored = []
    for segment in read_jsonl(session_dir / "stt.jsonl"):
        for word in segment.get("words") or []:
            value = word.get("logprob")
            line = line_of_turn.get(segment.get("user_turn"))
            text = (word.get("text") or "").strip()
            if (
                line is not None
                and text
                and isinstance(value, (float, int))
                and math.isfinite(value)
            ):
                scored.append({"line": line, "text": text, "logprob": value})
    if len(scored) < 20:
        return []
    # Rank before rounding. Do not cut a tie arbitrarily at the boundary.
    scored.sort(key=lambda w: w["logprob"])
    n = max(0, min(len(scored), cap, math.floor(len(scored) * share)))
    while 0 < n < len(scored) and scored[n - 1]["logprob"] == scored[n]["logprob"]:
        n -= 1
    return scored[:n]


# --------------------------------------------------------------------------
# History: what earlier sessions found, so recurring problems outrank new ones
# --------------------------------------------------------------------------


def previous_days(earlier: list[Path], before: str, mode=None) -> dict:
    """Keep the first check of each skill per day for seven prior practice days.

    Five recent sessions might all be from today. The dates are local, as in
    the session names. These are another view of the same observations.
    """
    days = {}
    for folder in reversed(earlier):
        date = folder.name[:10]
        if date >= before[:10]:
            continue
        if date not in days and len(days) >= 7:
            break
        days.setdefault(date, []).append(folder)
    result = {}
    for date, folders in reversed(days.items()):
        first = {}
        for folder in reversed(folders):
            review = json.loads((folder / "review.json").read_text(encoding="utf-8"))
            if mode and review.get("mode") != mode:
                continue
            for check in review.get("checks", []):
                first.setdefault(check["target"], check["outcome"])
        if first:
            result[date] = first
    return result


def history(data: Path, before: str, sessions: int = 5, recent_errors: int = 15, mode=None) -> dict:
    earlier = [d for d in session_dirs(data) if d.name < before and (d / "review.json").exists()]
    recent = earlier[-sessions:] if sessions > 0 else []
    per_session, examples = [], []
    for d in recent:
        review = json.loads((d / "review.json").read_text(encoding="utf-8"))
        # Recheck old quotes too. The v0.1 global log mixed uncertain examples
        # into subsequent prompts and did not check a quote against its line.
        turns = {t["n"]: t for t in load_transcript(d)}
        firm = [
            e
            for e in review.get("errors", [])
            if not e.get("uncertain") and quoted(turns.get(e.get("line")), e.get("said", ""))
        ]
        counts = Counter(e["category"] for e in firm)
        examples.extend(
            {"session": d.name, **{k: e.get(k) for k in ("category", "said", "better")}}
            for e in firm
        )
        per_session.append(
            {
                "session": d.name,
                "practice_mode": review.get("mode"),
                "plan": review.get("plan"),
                "support": review.get("support"),
                "goals": [
                    {"number": g["number"], "status": g["status"]} for g in review.get("goals", [])
                ],
                "targets": [t["name"] for t in review.get("targets", [])],
                "checks": [
                    {"target": c["target"], "outcome": c["outcome"]}
                    for c in review.get("checks", [])
                ],
                "scenario_used": used_brief(d).partition(TARGET_HEADING)[0].strip()[:400],
                "errors_by_category": dict(counts.most_common()),
            }
        )
    return {
        "sessions_reviewed_before": len(earlier),
        "first_checks_by_prior_day": previous_days(earlier, before, mode),
        "recent_sessions": per_session,
        "recent_errors": examples[-recent_errors:] if recent_errors > 0 else [],
    }


# --------------------------------------------------------------------------
# The model call
# --------------------------------------------------------------------------


def build_message(
    transcript: list[dict],
    flagged: list[dict],
    stats: dict,
    past: dict,
    partner_name: str,
    brief: str = "",
) -> str:
    lines = []
    for turn in transcript:
        speaker = "SAM" if turn["role"] == "user" else partner_name.upper()
        cut = " [cut off by Sam]" if turn.get("interrupted") else ""
        if turn.get("support"):
            lines.append("Help before this reply — " + ", ".join(turn["support"]))
        if turn.get("scene") and turn["scene"] != stats.get("settings", {}).get("plan", {}).get(
            "scene"
        ):
            lines.append("Different scene — " + turn["scene"])
        lines.append(f"[{turn['n']}] {speaker}: {turn['text']}{cut}")

    if flagged:
        low = "\n".join(f'- line {w["line"]}: "{w["text"]}"' for w in flagged)
    else:
        low = "(none available for this session)"

    facts = {
        k: stats[k]
        for k in ("minutes", "user_turns", "user_words", "user_word_share")
        if stats.get(k) is not None
    }
    plan = stats.get("settings", {}).get("plan")
    if plan:
        facts.update(
            {
                "practice_mode": stats["practice_mode"],
                "plan": plan,
                "objectives": Plan.model_validate(plan).card()["goals"],
                "support": stats["support"],
            }
        )
    return (
        "# Brief actually used (context only)\n\n" + (brief or "(unavailable)") + "\n\n"
        "# Planned targets\n\n" + json.dumps(planned_targets(brief), ensure_ascii=False) + "\n\n"
        "# Transcript\n\n" + "\n".join(lines) + "\n\n"
        "# Words the speech recogniser was least confident about\n\n" + low + "\n\n"
        "# Session facts (computed, for context only)\n\n" + json.dumps(facts) + "\n\n"
        "# Earlier sessions\n\n" + json.dumps(past, ensure_ascii=False, indent=1) + "\n"
    )


# Failures a second attempt cannot fix (bad key, no network, rate limit).
_NO_RETRY = {
    "AuthenticationError",
    "PermissionDeniedError",
    "APIConnectionError",
    "APITimeoutError",
    "RateLimitError",
}


def _extract_json(text: str) -> str:
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("the model's reply contained no JSON object")
    return text[start : end + 1]


def run_review(client: Any, model: str, message: str, max_tokens: int = 8000) -> Review:
    """Ask the model for a Review. `client` is an anthropic.Anthropic()."""
    system = (PROMPTS_DIR / "coach.md").read_text(encoding="utf-8")
    try:
        reply = client.messages.parse(
            model=model,
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": message}],
            output_format=Review,
        )
        if reply.parsed_output is not None:
            return reply.parsed_output
        raise ValueError("structured output came back empty")
    except Exception as first_error:  # noqa: BLE001 - fall back for any SDK or schema trouble
        if type(first_error).__name__ in _NO_RETRY:
            raise RuntimeError(f"Coach request failed: {first_error}") from first_error
        # Plain request with the schema spelled out, parsed by hand.
        schema = json.dumps(Review.model_json_schema(), ensure_ascii=False)
        try:
            reply = client.messages.create(
                model=model,
                max_tokens=max_tokens,
                system=system,
                messages=[
                    {
                        "role": "user",
                        "content": message
                        + "\n\nReply with one JSON object and nothing else, matching this "
                        "JSON schema:\n" + schema,
                    }
                ],
            )
            text = "".join(b.text for b in reply.content if getattr(b, "type", "") == "text")
            return Review.model_validate_json(_extract_json(text))
        except Exception as second_error:
            raise RuntimeError(
                f"Coach request failed twice. Structured: {first_error!r}. Plain: {second_error!r}"
            ) from second_error


# --------------------------------------------------------------------------
# Saving
# --------------------------------------------------------------------------


def render_brief(review: Review) -> str:
    lines = [review.next_session_brief.strip(), ""]
    if review.targets:
        lines.append(TARGET_HEADING)
        for target in review.targets[:3]:
            name = " ".join(target.name.split()).replace(": ", " – ")
            cue = " ".join(target.how_to_elicit.split())
            lines.append(f"- {name}: {cue}")
    return "\n".join(lines).strip() + "\n"


def render_markdown(
    session_id: str, review: Review, stats: dict, flagged: list[dict] | None = None
) -> str:
    def fmt(value, suffix=""):
        return "n/a" if value is None else f"{value}{suffix}"

    share = stats.get("user_word_share")
    firm = [e for e in review.errors if not e.uncertain]
    unsure = [e for e in review.errors if e.uncertain]
    by_category = Counter(e.category for e in firm)

    out = [f"# Session {session_id}", "", review.summary.strip(), ""]
    if not stats.get("practice_mode"):
        out += [
            "## Numbers",
            "",
            f"- Length: {fmt(stats.get('minutes'), ' min')}",
            (
                f"- Your turns: {stats.get('user_turns')}, "
                f"averaging {fmt(stats.get('user_words_per_turn'))} words"
            ),
            f"- Your share of transcript words: {fmt(None if share is None else round(share * 100), '%')}",
            f"- Words per minute of session: {fmt(stats.get('user_words_per_session_minute'))}",
            (
                f"- Your reply gap after the partner stops, median {fmt(stats.get('user_reply_gap_median_s'), ' s')} "
                f"({stats.get('user_reply_gap_n', 0)} measured)"
            ),
            (
                f"- Detected pauses inside your turns, median {fmt(stats.get('within_turn_pause_median_s'), ' s')} "
                f"({stats.get('within_turn_pause_n', 0)} measured)"
            ),
            (
                f"- Partner's response gap: median {fmt(stats.get('response_latency_median_s'), ' s')}, "
                f"90th percentile {fmt(stats.get('response_latency_p90_s'), ' s')}"
            ),
            "",
            (
                "Gaps estimate conversational timing. Shorter turn timeouts can split a long pause "
                "into two turns. Recognition can hide mistakes or introduce them."
            ),
            "",
        ]
    if stats.get("practice_mode"):
        plan = Plan.model_validate(stats["settings"]["plan"])
        actions = stats["support"]
        by_number = {g.number: g for g in review.goals}
        goal_lines = []
        for i, goal in enumerate(plan.card()["goals"], 1):
            g = by_number.get(i)
            status = g.status.replace("_", " ") if g else "unscored"
            evidence = f" · [{g.line}] “{g.quote}”" if g and g.quote else ""
            goal_lines.append(f"- {goal} **{status}**{evidence}")

        def times(key):
            return actions.get(key, 0)

        summary = [
            f"## {plan.card()['title']} · {plan.mode}",
            "",
            *goal_lines,
            "",
            "## Support used",
            "",
            f"- Ideas in English · {times('idea')} requested, {times('auto_idea')} automatic",
            f"- Listening · {times('repeat')} repeats, {times('simplify')} simpler versions",
            f"- Spanish wording · {times('word')} word requests, {times('example')} examples",
            f"- Extra time · {times('hold')} holds",
            f"- Vocabulary preview · {'opened' if plan.previewed_words else 'closed'}",
            "",
            "An English idea or extra time does not lower your Spanish result. A word or example "
            "marks the following reply as supported. The coach assesses goals separately from first attempts.",
            "",
        ]
        if times("switch"):
            summary += [
                "The goals above refer to the opening scene. Later scenes are for practice.",
                "",
            ]
        # Keep timing in the machine-readable stats. A long pause may reflect thinking time.
        out += summary + [
            f"You took {stats['user_turns']} turns in {fmt(stats['minutes'], ' min')}. "
            "Speech recognition can hide mistakes or introduce them.",
            "",
        ]
    if stats.get("planned_targets"):
        out += ["## First opportunity for each target", ""]
        checks = {c.target: c for c in review.checks}
        for name in stats["planned_targets"]:
            item = checks.get(name)
            result = item.outcome.replace("_", " ") if item else "unscored"
            evidence = (
                f" · [{item.cue_line} → {item.answer_line}] “{item.quote}”"
                if item and item.quote
                else ""
            )
            out.append(f"- **{name}** · {result}{evidence}")
        out += [
            "",
            (
                "These are the coach’s judgements on one exchange per target. "
                "An alternative answer can be perfectly good Spanish."
            ),
            "",
        ]
    if stats.get("evidence_issues"):
        out += (
            ["## Evidence checks", ""] + ["- " + issue for issue in stats["evidence_issues"]] + [""]
        )
    if review.errors or (
        stats.get("practice_mode")
        and any(
            c.outcome in {"independent", "alternative", "self_corrected"} for c in review.checks
        )
    ):
        out += ["[Practise these turns aloud](practice.html)", ""]
    out += [f"## Suggested corrections ({len(firm)})", ""]
    if by_category:
        out += [", ".join(f"{name} {n}" for name, n in by_category.most_common()), ""]
    for e in firm:
        out.append(f'- [{e.line}] "{e.said}" → "{e.better}" ({e.category}: {e.note})')
    if unsure:
        out += ["", f"## Uncertain: may be the recogniser, not you ({len(unsure)})", ""]
        for e in unsure:
            out.append(f'- [{e.line}] "{e.said}" → "{e.better}" ({e.note})')
    if flagged:
        out += [
            "",
            "## Where the recogniser hesitated",
            "",
            (
                "Its least confident words this session. Either you said something it did "
                "not expect, or it guessed. These are the places to check by ear."
            ),
            "",
            ", ".join(f"[{w['line']}] {w['text']}" for w in flagged[:20]),
        ]
    if review.vocab_gaps:
        out += ["", "## Words you reached for", ""]
        out += [f"- {g.wanted} → {g.spanish}" for g in review.vocab_gaps]
    if review.avoidance:
        out += ["", "## Avoided", ""] + [f"- {a}" for a in review.avoidance]
    if review.strengths:
        out += ["", "## Went well", ""] + [f"- {s}" for s in review.strengths]
    if review.targets:
        out += ["", "## Worth practising again", ""]
        out += [f"- **{t.name}**: {t.why}" for t in review.targets]
    return "\n".join(out) + "\n"


def save_review(
    session_dir: Path, data: Path, review: Review, stats: dict, flagged: list[dict] | None = None
) -> Review:
    transcript = load_transcript(session_dir)
    targets = planned_targets(used_brief(session_dir))
    plan_data = stats.get("settings", {}).get("plan")
    plan = Plan.model_validate(plan_data) if plan_data else None
    review, issues = validate_evidence(
        review, transcript, flagged or [], targets, scene=plan.scene if plan else None
    )
    if plan:
        goals, goal_issues = checked_goals(review.goals, transcript, flagged or [], plan)
        review = review.model_copy(update={"goals": goals})
        issues.extend(goal_issues)
    stats = {**stats, "planned_targets": targets, "evidence_issues": issues}
    session_id = session_dir.name
    write_practice(session_dir, transcript, review.errors, review.checks if plan else ())
    saved = review.model_dump()
    if plan:
        saved.update({"mode": plan.mode, "plan": plan.model_dump(), "support": stats["support"]})
    write_json(session_dir / "review.json", saved)
    write_json(session_dir / "stats.json", {**stats, "low_confidence_words": flagged or []})
    (session_dir / "review.md").write_text(
        render_markdown(session_id, review, stats, flagged), encoding="utf-8"
    )
    next_brief = render_brief(review)
    if plan:
        following = recommendation(plan, review)
        next_brief = following.brief(review.next_session_brief[:650])
    (session_dir / "brief_next.md").write_text(next_brief, encoding="utf-8")

    # The running error log, in session order. Re-reviewing a session replaces
    # its earlier entries instead of duplicating them.
    log_path = data / "errors.jsonl"
    entries = [e for e in read_jsonl(log_path) if e.get("session") != session_id]
    entries += [{"session": session_id, **error.model_dump()} for error in review.errors]
    entries.sort(key=lambda e: e.get("session", ""))
    scratch = log_path.with_suffix(".jsonl.tmp")
    if scratch.exists():
        scratch.unlink()
    for entry in entries:
        append_jsonl(scratch, entry)
    if entries:
        scratch.replace(log_path)
    elif log_path.exists():
        log_path.unlink()

    # The brief the next session will load. Re-reviewing an old session must
    # not overwrite a brief that came from a later one.
    newer_reviewed = any(
        d.name > session_id and (d / "review.json").exists() for d in session_dirs(data)
    )
    if not newer_reviewed:
        (data / "brief.md").write_text(next_brief, encoding="utf-8")
    if plan:
        scratch = session_dir / "next.tmp"
        write_json(scratch, following.model_dump())
        scratch.replace(session_dir / "next.json")
    return review
