"""Local, repeatable oral practice using the session's own recording."""

from __future__ import annotations

import math
from html import escape
from pathlib import Path
from string import Template


def _play(turn, label: str, recorded: bool) -> str:
    if not turn or not recorded:
        return ""
    start, end = turn.get("t_start"), turn.get("t_logged")
    if not all(isinstance(x, (float, int)) and math.isfinite(x) for x in (start, end)):
        return ""
    if end <= max(0, start):
        return ""
    return (
        f'<button data-start="{max(0, start - 0.35):.3f}" data-end="{end:.3f}" '
        f'aria-pressed="false">{label}</button>'
    )


def write_practice(folder: Path, transcript: list[dict], errors, checks=()) -> None:
    """Keep one card per turn. Text is untrusted, including coach output."""
    groups = {}
    for error in errors:
        groups.setdefault(error.line, []).append(error)
    # Include a successful exchange for transfer even if there were no corrections.
    for check in checks:
        if len(groups) >= 3:
            break
        if check.outcome in {"independent", "alternative", "self_corrected"}:
            groups.setdefault(check.answer_line, [])
    recorded = (folder / "session.wav").is_file()
    cards, cue = [], None
    for turn in transcript:
        if turn["role"] == "partner":
            cue = turn
            continue
        if turn["n"] not in groups:
            continue
        prompt = escape(cue["text"]) if cue else "Retell this part of the conversation."
        fixes = []
        for item in groups[turn["n"]]:
            if item.uncertain:
                fixes.append(
                    '<p class="unsure">Check by ear · “'
                    + escape(item.said)
                    + "” may be a transcription error. Skip this suggestion if you said it correctly.</p>"
                )
            else:
                fixes.append(
                    '<p class="fix"><span lang="es">'
                    + escape(item.said)
                    + '</span> → <strong lang="es">'
                    + escape(item.better)
                    + "</strong><br><small>"
                    + escape(item.note)
                    + "</small></p>"
                )
        label = "Try again" if any(not x.uncertain for x in groups[turn["n"]]) else "Check by ear"
        if not fixes:
            label = "Change one detail"
        playback = _play(cue, "Play prompt", recorded)
        tip = (
            "Listen, then give a fresh reply aloud."
            if playback
            else "No recorded prompt here. Recall the situation or reveal the text."
        )
        cards.append(f"""
        <article>
          <div class="tag">{label} &nbsp; · &nbsp; Turn {turn["n"]}</div>
          <h2>{tip}</h2>
          <div class="buttons">{playback}
              {_play(turn, "Play my reply", recorded)}</div>
          <details>
            <summary>Show transcript and feedback</summary>
            <p lang="es">{prompt}</p>
            <p lang="es" class="reply">{escape(turn["text"])}</p>
            {"".join(fixes)}
          </details>
        </article>""")
    template = Template(Path(__file__).with_suffix(".html").read_text(encoding="utf-8"))
    page = template.substitute(
        session=escape(folder.name),
        cards="\n".join(cards) or "<p>No turns were selected for review.</p>",
        sound='<audio src="session.wav" preload="metadata"></audio>' if recorded else "",
    )
    (folder / "practice.html").write_text(page, encoding="utf-8")
