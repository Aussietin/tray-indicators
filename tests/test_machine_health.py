import re
import sys

import pytest
import machine_health_light as m


@pytest.fixture(autouse=True)
def clean():
    m._last_toast.clear()


def test_one_toast_per_condition_per_12_hours_however_the_numbers_move():
    # 58 h of 10-minute polls: pool red throughout, commit crossing its line over and over
    toasts = []
    for i in range(58 * 6):
        red = m.red_conditions(4.1 + i / 80, 42 if i % 3 else 30, 43, 120)
        t = m.due_toast([fixed for fixed, _ in red], i * 600)
        if t:
            toasts.append((i * 600, t[1]))
    for word in ("Kernel pool", "Memory commit"):
        at = [when for when, text in toasts if word in text]
        assert len(at) >= 3                            # still reminds, even while flapping
        assert all(b - a >= 12 * 3600 for a, b in zip(at, at[1:]))


def test_new_condition_toasts_at_once_and_alone():
    assert "Kernel pool" in m.due_toast(["Kernel pool over"], 0)[1]
    assert m.due_toast(["Kernel pool over", "C: low"], 600) == ("Laptop health", "C: low")


def test_two_standing_problems_share_their_repeats():
    # as on 20-22 Dec 2026: the pool went red, commit followed 15 h later, both stayed for 58 h
    toasts = [t for t in (m.due_toast(["pool"] + ["commit"] * (i >= 15 * 6), i * 600) for i in range(58 * 6)) if t]
    assert [t[1] for t in toasts] == ["pool", "pool", "commit", "pool; commit", "pool; commit", "pool; commit"]


def test_nothing_red_no_toast():
    assert m.red_conditions(1.2, 20, 43, 120) == []
    assert m.due_toast([], 0) is None


def test_log_line_keeps_the_old_fields_and_ends_with_the_tags(tmp_path, monkeypatch):
    class Out:
        stdout = '"claude.exe","1"\n"git.exe","2"\n'
    monkeypatch.setattr(m.subprocess, "run", lambda *a, **k: Out)
    monkeypatch.setattr(m, "LOG", str(tmp_path / "s.log"))
    m.log_sample(7901, 1.2, 24, 43, [("MmSt", 6500 * m.MB, 9), ("Toke", 40 * m.MB, 7901)])
    line = (tmp_path / "s.log").read_text()
    assert re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d toke 7901 paged 1\.2 GB commit 24/43 procs 2 \| "
                        r"claude=1 git=1 \| pool MB MmSt=6500 Toke=40\n", line)


def test_tag_name():
    assert m.tag_name(b"Toke") == "Toke"
    assert m.tag_name(b"Se") == "Se"
    assert m.tag_name(b"Fil\xe5") == "File"
    assert " " not in m.tag_name(b"A Bc")


@pytest.mark.skipif(sys.platform != "win32", reason="reads the Windows kernel")
def test_pool_tags_reads_this_machine():
    tags = m.pool_tags()
    assert len(tags) > 50 and tags[0][1] >= tags[1][1] > 0
    assert any(name == "Toke" and live > 0 for name, _, live in tags)
