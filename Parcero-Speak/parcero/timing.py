"""Conversation timing proxies from voice activity, independent of ASR text."""

from __future__ import annotations

import math
import statistics


def _median(values):
    return round(statistics.median(values), 2) if values else None


def _seconds(value):
    return isinstance(value, (int, float)) and math.isfinite(value) and value >= 0


def speaker_timing(events: list[dict]) -> dict:
    """Measure a first reply once per partner turn and pauses within learner turns.

    A gap is eligible only if both boundaries were seen, in order, with
    detector metadata. Older sessions lack that metadata. Speaking over the
    partner is counted separately, never as a zero-second reply.
    """
    replies, pauses = [], []
    partner_active = False
    heard_partner = False
    partner_end = None
    start = stop = None
    overlaps = 0
    for event in events:
        kind, t = event.get("event"), event.get("t")
        if not _seconds(t):
            continue
        if kind == "partner_start":
            partner_active = heard_partner = True
            partner_end = stop = None
        elif kind == "partner_stop":
            if heard_partner and start is None:
                partner_end = t
            partner_active = heard_partner = False
        elif kind == "user_turn_stop":
            stop = None
        elif kind in ("user_voice_start", "user_voice_stop"):
            delay = event.get("vad_delay_s")
            if not _seconds(delay):
                partner_end = start = stop = None
                continue
            at = max(0.0, t - delay)
            if kind == "user_voice_start":
                if partner_active or (partner_end is not None and at < partner_end):
                    overlaps += 1
                    heard_partner = False
                elif partner_end is not None:
                    replies.append(at - partner_end)
                elif stop is not None and at >= stop:
                    pauses.append(at - stop)
                partner_end = stop = None
                start = at
            else:
                if start is not None and at > start and not partner_active:
                    stop = at
                start = None
    return {
        "user_reply_gap_n": len(replies),
        "user_reply_gap_median_s": _median(replies),
        "within_turn_pause_n": len(pauses),
        "within_turn_pause_median_s": _median(pauses),
        "user_overlap_starts": overlaps
        if any(_seconds(e.get("vad_delay_s")) for e in events)
        else None,
    }
