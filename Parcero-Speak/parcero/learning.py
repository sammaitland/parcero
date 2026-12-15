"""Keep model judgements separate from verifiable transcript evidence."""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

TARGET_HEADING = "Make him need these, without ever naming them:"


class TargetCheck(BaseModel):
    target: str = Field(description="Copy the exact name from Planned targets")
    outcome: Literal[
        "independent",
        "self_corrected",
        "assisted",
        "missed",
        "alternative",
        "unclear",
        "not_elicited",
    ]
    cue_line: int = Field(description="Partner's opening, or 0 for not_elicited")
    answer_line: int = Field(description="Sam's response, or 0 for not_elicited")
    quote: str = Field(description="Exact excerpt of Sam's response, empty for not_elicited")


class GoalResult(BaseModel):
    number: int = Field(description="One-based goal number in the learner's original plan")
    status: Literal["achieved", "partial", "unclear", "not_attempted"]
    line: int = Field(description="Line with learner evidence, or zero if not attempted")
    quote: str = Field(
        description="Exact excerpt from that learner line, or empty if not attempted"
    )


def checked_goals(results, transcript, flags, plan):
    """Require an attributable learner quote for each claim of completion."""
    turns = {t["n"]: t for t in transcript}
    valid, issues = [], []
    for i, _ in enumerate(plan.card()["goals"], 1):
        matches = [item for item in results if item.number == i]
        if len(matches) != 1:
            issues.append(f"Missing or duplicate evidence for goal {i}.")
            continue
        item = matches[0]
        turn = turns.get(item.line, {})
        if item.status == "not_attempted" and item.line == 0 and not item.quote.strip():
            valid.append(item)
        elif (
            item.status != "not_attempted"
            and turn.get("scene", plan.scene) == plan.scene
            and quoted(turn, item.quote)
        ):
            if touches_flag(item.line, item.quote, flags):
                item = item.model_copy(update={"status": "unclear"})
            valid.append(item)
        else:
            issues.append(f"Excluded unsupported evidence for goal {i}.")
    return valid, issues


def used_brief(folder: Path) -> str:
    path = folder / "brief_used.md"
    return path.read_text(encoding="utf-8").strip() if path.exists() else ""


def planned_targets(brief: str) -> list[str]:
    """Read the same named bullets from both original and v0.2 briefs."""
    _, sep, section = brief.rpartition(TARGET_HEADING)
    if not sep:
        return []
    names = []
    for line in section.splitlines():
        if line.startswith("- ") and ": " in line:
            name = line[2:].split(": ", 1)[0].strip()
            if name and name not in names:
                names.append(name)
    return names[:3]


def _normalise(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).split())


def quoted(turn: dict | None, excerpt: str) -> bool:
    """Allow whitespace and Unicode normalisation, never a partial word."""
    if not turn or turn.get("role") != "user":
        return False
    excerpt = _normalise(excerpt)
    if not any(ch.isalpha() for ch in excerpt):
        return False
    pattern = r"(?<!\w)" + re.escape(excerpt) + r"(?!\w)"
    return bool(re.search(pattern, _normalise(turn["text"])))


def touches_flag(line: int, excerpt: str, flags: list[dict]) -> bool:
    # A word can occur twice on one line. With no reliable span alignment,
    # err on the side of review by ear.
    words = set(re.findall(r"\w+", _normalise(excerpt).casefold()))
    return any(
        item["line"] == line
        and words.intersection(re.findall(r"\w+", _normalise(item["text"]).casefold()))
        for item in flags
    )


def validate_evidence(
    review, transcript: list[dict], flags: list[dict], targets: list[str], *, scene=None
):
    """Filter claims before writing files. Grammar itself remains a judgement."""
    by_line = {t["n"]: t for t in transcript}
    errors, issues, checks = {}, [], {}
    for error in review.errors:
        if not quoted(by_line.get(error.line), error.said):
            issues.append(
                f"Excluded a correction without a matching learner quote on line {error.line}."
            )
            continue
        key = (error.line, _normalise(error.said), _normalise(error.better))
        if not key[2] or key[1] == key[2]:
            issues.append(f"Excluded an empty or unchanged correction on line {error.line}.")
            continue
        uncertain = error.uncertain or touches_flag(error.line, error.said, flags)
        if key in errors:
            # Preserve the more cautious of two identical judgements.
            errors[key].uncertain |= uncertain
        else:
            errors[key] = error.model_copy(update={"uncertain": uncertain})

    # Corrections may use any turn. Only score targets in the planned scene.
    if scene:
        by_line = {n: t for n, t in by_line.items() if t.get("scene", scene) == scene}
    for item in review.checks:
        if item.target not in targets:
            issues.append("Excluded a check for a target outside the saved plan.")
            continue
        if item.target in checks:
            # Do not choose whichever of two judgements looks more favourable.
            checks[item.target] = None
            issues.append(f"Conflicting or duplicate checks for {item.target}.")
            continue
        checks[item.target] = None
        if item.outcome == "not_elicited":
            if item.cue_line == item.answer_line == 0 and not item.quote.strip():
                checks[item.target] = item
            continue
        if not (
            by_line.get(item.cue_line, {}).get("role") == "partner"
            and item.cue_line < item.answer_line
            and quoted(by_line.get(item.answer_line), item.quote)
        ):
            continue
        if touches_flag(item.answer_line, item.quote, flags):
            item = item.model_copy(update={"outcome": "unclear"})
        elif item.outcome in ("independent", "self_corrected") and set(
            by_line[item.answer_line].get("support", [])
        ).intersection({"word", "example"}):
            # Conservative exposure rule. An idea, a replay or extra time
            # says nothing about whether the learner supplied the wording.
            item = item.model_copy(update={"outcome": "assisted"})
        checks[item.target] = item

    for name in targets:
        if not checks.get(name):
            issues.append(f"No usable check for {name}.")
    valid = [checks[name] for name in targets if checks.get(name)]
    return review.model_copy(update={"errors": list(errors.values()), "checks": valid}), issues
