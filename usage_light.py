#!/usr/bin/env python3
"""
usage_light.py - tray light for Claude Max 5x weekly usage pace.

The limit is account-wide and this PC's transcripts are only part of it, so local tokens
alone are never shown as a percentage. A number appears only when there is a live reading
(usage/snapshots.csv, written by the usage-ledger skill) from this usage week that is under
SNAPSHOT_MAX_AGE_H old; this PC's token growth since that reading is added on top. The week
resets Tue 12:00 AEST. A reading lower than the one before it means the limit was reset
mid-week, so the pace is measured from there.
  GREY  "?"  - no fresh reading
  RED   used >= 85%
  AMBER projected >= 100% (would cap before the weekly reset) or used >= 70%
  GREEN under pace
The projection is hidden until PROJECT_AFTER of a week has been measured.
Card-shaped. Polls every 10 minutes; each poll is an incremental transcript scan.
"""
import os
import statistics
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.environ.get("USAGE_LEDGER_DIR", str(os.path.expanduser(r"~\Dev\claude-config\tools"))))
from tray_indicator import Indicator, State, GREEN, AMBER, RED, GREY
import usage_ledger as ul

POLL = 600
WEEK = timedelta(days=7)
SNAPSHOT_MAX_AGE_H = 24
PROJECT_AFTER = 0.10


def tok(w):
    return w["output"] + w["cache_write"]


def readings(snaps):
    """Snapshot rows as [(when, week, pct, tokens, after_reset)], oldest first. Bad rows are dropped."""
    rows = []
    for r in snaps:
        try:
            when = datetime.strptime(r["timestamp_aest"], "%Y-%m-%d %H:%M").replace(tzinfo=ul.AEST)
            rows.append((when, r["week_start_aest"], float(r["percent_used"]), float(r["out_plus_cache_write_tokens"])))
        except (KeyError, TypeError, ValueError):
            continue
    rows.sort(key=lambda r: r[0])
    out = []
    for r in rows:
        same_week = bool(out) and out[-1][1] == r[1]
        out.append(r + (same_week and (out[-1][4] or r[2] < out[-1][2]),))
    return out


def estimate(s, now):
    """Return (used_pct, projected_pct, cap_time) from a usage_ledger.summary() dict.
    used is None without a fresh reading; projected is None while it is too early to say;
    cap_time is None unless the limit would run out before the weekly reset."""
    snaps, cur = readings(s["snapshots"]), s["current"]
    mine = [r for r in snaps if r[1] == cur and r[0] <= now]
    if not mine or now - mine[-1][0] >= timedelta(hours=SNAPSHOT_MAX_AGE_H):
        return None, None, None
    # Tokens count from the start of the week, so a reading taken after a reset can't calibrate.
    ratios = [t / p for _, _, p, t, after_reset in snaps if p >= 10 and t > 0 and not after_reset]
    used = mine[-1][2]
    if ratios and cur in s["weeks"]:
        used += max(tok(s["weeks"][cur]) - mine[-1][3], 0) / statistics.median(ratios[-3:])

    start, base = ul.week_start(now), 0.0
    end = start + WEEK
    for prev, r in zip(mine, mine[1:]):
        if r[2] < prev[2]:
            start, base = r[0], r[2]
    if now - start < WEEK * PROJECT_AFTER:
        return used, None, None
    rate = (used - base) / (now - start).total_seconds()
    projected = used + rate * (end - now).total_seconds()
    cap = now + timedelta(seconds=(100 - used) / rate) if used < 100 <= projected and rate > 0 else None
    return used, projected, cap


def poll():
    now = datetime.now(timezone.utc)
    s = ul.summary()
    used, proj, cap = estimate(s, now)
    gone = (now - ul.week_start(now)) / WEEK * 100
    if used is None:
        local = tok(s["weeks"][s["current"]]) if s["current"] in s["weeks"] else 0
        tip = "Claude week: this PC only, no fresh reading ({:.1f}M tokens here, {:.0f}% of week gone)".format(
            local / 1e6, gone)
        return State(text="?", color=GREY, tooltip=tip, menu_label=tip + " - run /usage-ledger")
    tip = "Claude week: ~{:.0f}% used, {:.0f}% of week gone, ".format(used, gone)
    tip += "too early to project" if proj is None else "projected {:.0f}%".format(proj)
    if cap:
        tip += " | caps ~{:%a %H:%M}".format(cap.astimezone(ul.AEST))
    text = "{:.0f}".format(min(used, 99))
    if used >= 85:
        return State(text=text, color=RED, tooltip=tip, menu_label=tip,
                     notify=("Claude usage", "Over 85% of the weekly limit used"))
    if used >= 70 or (proj is not None and proj >= 100):
        return State(text=text, color=AMBER, tooltip=tip, menu_label=tip)
    return State(text=text, color=GREEN, tooltip=tip, menu_label=tip)


if __name__ == "__main__":
    Indicator("usage", poll, poll_seconds=POLL, shape="card").run()
