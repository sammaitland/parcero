"""Parcero: the coach. Reviews a finished session and writes the next brief.

    python coach.py                         review the most recent session
    python coach.py data/sessions/<id>      review a specific one
    python coach.py --dry-run               show what would be sent; no API call

Writes into the session folder:
    review.md      the review, for you to read
    review.json    the same, structured
    stats.json     the computed numbers and rejected evidence
    practice.html  replay and retry the selected exchanges locally
    brief_next.md  the brief this review produced

and updates, one level up:
    data/errors.jsonl   every error from every reviewed session
    data/brief.md       what the partner is told at the start of the next session

bot.py runs this automatically when a session ends (AUTO_COACH=1).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from parcero.config import Settings, data_dir, load_settings_files, missing_keys
from parcero.learning import used_brief
from parcero.review import (
    build_message,
    history,
    load_transcript,
    low_confidence_words,
    run_review,
    save_review,
    session_stats,
)
from parcero.store import latest_session_dir

load_settings_files()


def main() -> int:
    parser = argparse.ArgumentParser(description="Review a Parcero session.")
    parser.add_argument("session", nargs="?", help="session folder (default: most recent)")
    parser.add_argument("--dry-run", action="store_true", help="print the prompt and stop")
    args = parser.parse_args()

    cfg = Settings.from_env()
    data = data_dir()
    session_dir = Path(args.session) if args.session else latest_session_dir(data)
    if session_dir is None or not session_dir.is_dir():
        print("No session found to review.", file=sys.stderr)
        return 1

    transcript = load_transcript(session_dir)
    if not any(t["role"] == "user" for t in transcript):
        print(f"{session_dir.name}: Sam never spoke; nothing to review.", file=sys.stderr)
        return 1

    stats = session_stats(session_dir)
    flagged = low_confidence_words(session_dir)
    past = history(data, before=session_dir.name, mode=stats.get("practice_mode"))
    partner = stats["settings"].get("partner_name") or cfg.partner_name
    message = build_message(transcript, flagged, stats, past, partner, used_brief(session_dir))

    if args.dry_run:
        print(message)
        return 0

    missing = missing_keys(live=False)
    if missing:
        print(f"Missing in .env: {', '.join(missing)}", file=sys.stderr)
        return 1

    import anthropic

    failure = session_dir / "review_failed"
    failure.unlink(missing_ok=True)

    print(f"Reviewing {session_dir.name} with {cfg.coach_model}...")
    try:
        review = run_review(anthropic.Anthropic(), cfg.coach_model, message)
        review = save_review(session_dir, data, review, stats, flagged)
    except Exception as error:
        failure.touch()
        print(f"{error}\nRun coach.py again to retry.", file=sys.stderr)
        return 1

    firm = sum(1 for e in review.errors if not e.uncertain)
    print(f"\n{review.summary}\n")
    print(f"{firm} suggested corrections, {len(review.errors) - firm} uncertain.")
    if review.targets:
        print("Next session: " + "; ".join(t.name for t in review.targets))
    print(f"Full review: {session_dir / 'review.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
