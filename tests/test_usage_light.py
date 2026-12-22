from datetime import datetime, timedelta, timezone

import pytest
import usage_light as u
from tray_indicator import AMBER, GREEN, GREY, RED

AEST = timezone(timedelta(hours=10))
WEEK = "2026-12-08"                                   # Tue 8 Dec 12:00 AEST


def aest(day, hour=12):
    """That AEST time in December, as UTC: poll() works in UTC."""
    return datetime(2026, 12, day, hour, tzinfo=AEST).astimezone(timezone.utc)


def snap(when, pct, tokens, week=WEEK):
    return {"timestamp_aest": when.astimezone(AEST).strftime("%Y-%m-%d %H:%M"), "week_start_aest": week,
            "percent_used": str(pct), "out_plus_cache_write_tokens": str(tokens)}


OLD = {"timestamp_aest": "2026-11-05 17:31", "week_start_aest": "2026-11-03",
       "percent_used": "44.0", "out_plus_cache_write_tokens": "44000000"}      # 1M tokens per %


def summary(snaps, tokens):
    return {"weeks": {WEEK: {"output": tokens, "cache_write": 0}}, "snapshots": snaps, "current": WEEK}


def light(monkeypatch, snaps, tokens, now):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)
    monkeypatch.setattr(u, "datetime", Clock)
    monkeypatch.setattr(u.ul, "summary", lambda: summary(snaps, tokens), raising=False)
    return u.poll()


@pytest.mark.parametrize("snaps", [
    [],                                                # none at all
    [OLD],                                             # only another week's
    [OLD, snap(aest(10), 39, 39e6)],                   # this week's, but two days old
    [OLD, {"timestamp_aest": "junk"}],
])
def test_no_fresh_reading_shows_a_question_mark(monkeypatch, snaps):
    s = light(monkeypatch, snaps, 25e6, aest(12))
    assert (s.text, s.color) == ("?", GREY)
    assert "this PC only, no fresh reading" in s.tooltip


def test_reading_expires_at_24_hours():
    snaps = [OLD, snap(aest(10), 30, 30e6)]
    assert u.estimate(summary(snaps, 30e6), aest(11) - timedelta(minutes=1))[0] == 30
    assert u.estimate(summary(snaps, 30e6), aest(11))[0] is None


def test_local_growth_is_added_to_the_reading():
    used, projected, cap = u.estimate(summary([OLD, snap(aest(11), 30, 30e6)], 35e6), aest(11, 23))
    assert used == pytest.approx(35)
    assert projected == pytest.approx(35 / (83 / 168))
    assert cap is None


def test_a_lower_reading_is_a_reset():
    # 39% on Thu, reset Fri morning, 1% straight after, 21% two days later: 10% a day from there
    snaps = [OLD, snap(aest(10), 39, 20e6), snap(aest(11), 1, 22e6), snap(aest(13), 21, 25e6)]
    used, projected, cap = u.estimate(summary(snaps, 25e6), aest(13))
    assert used == 21
    assert projected == pytest.approx(21 + 10 * 2)     # not 21% / 5 days of the full week
    assert cap is None


def test_projection_waits_again_after_a_reset():
    snaps = [OLD, snap(aest(10), 39, 20e6), snap(aest(11), 1, 22e6)]
    assert u.estimate(summary(snaps, 22e6), aest(11, 20)) == (1, None, None)


def test_readings_after_a_reset_do_not_calibrate():
    # 25M tokens at 10% would read as 2.5M per %; the clean 1M per % must be used
    snaps = [OLD, snap(aest(10), 39, 20e6 + 19e6), snap(aest(11), 5, 40e6), snap(aest(12), 10, 45e6)]
    used, _, _ = u.estimate(summary(snaps, 47e6), aest(12, 13))
    assert used == pytest.approx(12)


def test_no_projection_in_the_first_tenth_of_the_week(monkeypatch):
    s = light(monkeypatch, [OLD, snap(aest(8, 14), 3, 3e6)], 3e6, aest(8, 15))
    assert s.color == GREEN and "too early to project" in s.tooltip


def test_colours_and_fixed_toast(monkeypatch):
    s = light(monkeypatch, [OLD, snap(aest(10), 50, 50e6)], 50e6, aest(10))
    assert s.color == AMBER and "caps ~Sat 12:00" in s.tooltip
    toasts = {light(monkeypatch, [OLD, snap(aest(14), p, 80e6)], 80e6, aest(14)).notify for p in (85, 91, 100, 104)}
    assert len(toasts) == 1 and None not in toasts
    assert light(monkeypatch, [OLD, snap(aest(14), 90, 80e6)], 80e6, aest(14)).color == RED
