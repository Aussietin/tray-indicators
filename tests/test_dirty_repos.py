import os
import subprocess
import time

import pytest
import dirty_repos_light as d
from tray_indicator import AMBER, GREEN, GREY, RED

HOUR = 3600
DAY = 24 * HOUR


def run(cwd, *args, when=None):
    env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
               GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com")
    if when is not None:
        env["GIT_COMMITTER_DATE"] = env["GIT_AUTHOR_DATE"] = "@{} +0000".format(int(when))
    subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True)


@pytest.fixture
def dev(tmp_path):
    """tmp/dev/repo: a pushed clone of tmp/remote.git."""
    d._branch_cache.clear()
    run(tmp_path, "init", "-q", "--bare", "-b", "main", "remote.git")
    repo = tmp_path / "dev" / "repo"
    repo.mkdir(parents=True)
    run(repo, "init", "-q", "-b", "main")
    (repo / "a.txt").write_text("1")
    run(repo, "add", ".")
    run(repo, "commit", "-qm", "one")
    run(repo, "remote", "add", "origin", str(tmp_path / "remote.git"))
    run(repo, "push", "-qu", "origin", "main")
    return repo


def ages(repo, now=None):
    """Age of the oldest part of each piece of work."""
    now = now or time.time()
    return [now - oldest for oldest, _ in d.work_times(repo, now)]


def test_pushed_repo_is_clean(dev):
    assert d.work_times(dev, time.time()) == []


def test_unpushed_branch_without_upstream_and_stash_are_flagged(dev):
    (dev / "a.txt").write_text("2")
    run(dev, "stash")
    run(dev, "checkout", "-qb", "feature")
    (dev / "b.txt").write_text("b")
    run(dev, "add", ".")
    run(dev, "commit", "-qm", "two", when=time.time() - 2 * DAY)
    branch, stash = sorted(ages(dev), reverse=True)
    assert branch == pytest.approx(2 * DAY, abs=60) and stash < 60


def test_each_kind_of_uncommitted_change_is_aged(dev):
    for name in ("mod", "ren", "gone"):
        (dev / name).write_text(name * 50)
    run(dev, "add", ".")
    run(dev, "commit", "-qm", "files")
    run(dev, "push", "-q")
    (dev / "mod").write_text("changed")
    run(dev, "mv", "ren", "new name é.txt")
    (dev / "gone").unlink()
    (dev / "untracked file").write_text("u")
    for name, days in (("mod", 1), ("new name é.txt", 2), ("untracked file", 3)):
        os.utime(dev / name, (time.time() - days * DAY,) * 2)
    assert [round(a / DAY) for a in sorted(ages(dev))] == [0, 1, 2, 3]


def test_ahead_counts_and_behind_does_not(dev):
    (dev / "a.txt").write_text("2")
    run(dev, "commit", "-qam", "two")
    d._branch_cache[dev] = (time.time() - HOUR, {})     # only `git status` can see it
    assert len(ages(dev)) == 1
    run(dev, "push", "-q")
    run(dev, "reset", "-q", "--hard", "HEAD~1")
    assert ages(dev) == []


def light(repo, now=None):
    now = now or time.time()
    return d.summarise([("repo", d.work_times(repo, now))], now)


def commit(repo, days_ago, now=None):
    run(repo, "commit", "-qm", "c", "--allow-empty", when=(now or time.time()) - days_ago * DAY)


@pytest.mark.parametrize("branch", ["main", "no-upstream"])
def test_unpushed_work_is_aged_from_its_oldest_commit(dev, branch):
    if branch != "main":
        run(dev, "checkout", "-qb", branch)
    commit(dev, 3)
    commit(dev, 0)
    s = light(dev)
    assert s.color == RED and "1 with work (1 over 24h)" in s.tooltip


def test_branch_worked_on_for_weeks_and_never_pushed_is_red(dev):
    commit(dev, 20)
    commit(dev, 0)
    assert light(dev).color == RED


def test_live_branch_on_top_of_one_whose_upstream_was_deleted_is_red(dev):
    run(dev, "checkout", "-qb", "merged-pr")
    commit(dev, 3)
    run(dev, "push", "-qu", "origin", "merged-pr")
    run(dev, "push", "-q", "origin", "--delete", "merged-pr")
    run(dev, "checkout", "-qb", "next")
    commit(dev, 0)
    assert light(dev).color == RED


def test_new_stash_does_not_hide_an_old_one(dev):
    for days in (3, 0):
        (dev / "a.txt").write_text("stash %d" % days)
        run(dev, "stash", when=time.time() - days * DAY)
    s = light(dev)
    assert s.color == RED and "1 over 24h" in s.tooltip


def touch_reflog(repo, when, branch="main"):
    os.utime(repo / ".git" / "logs" / "refs" / "heads" / branch, (when, when))


def test_first_ahead_time_is_kept_between_daily_looks(dev, monkeypatch):
    start = time.time()
    assert d.work_times(dev, start) == []               # the daily look: clean
    calls = count_calls(monkeypatch)
    monkeypatch.setattr(d, "BRANCH_CHECK_H", 1000)      # hold off the next look
    for hours in (1, 20, 30):
        commit(dev, 0)
        touch_reflog(dev, start + hours * HOUR)
        s = light(dev, start + hours * HOUR + 60)
    assert s.color == RED and len(calls) == 3


@pytest.mark.parametrize("event", ["push", "fetch", "reset"])
def test_ahead_branch_after_a_push_fetch_or_reset_between_looks(dev, tmp_path, monkeypatch, event):
    commit(dev, 3)
    assert [round(a / DAY) for a in ages(dev)] == [3]
    calls = count_calls(monkeypatch)
    time.sleep(0.05)
    if event == "push":                                 # the old commit is safe, today's is not
        run(dev, "push", "-q")
        commit(dev, 0)
    elif event == "fetch":                              # someone else pushed; ours is still 3 days old
        run(tmp_path, "clone", "-q", "remote.git", "other")
        commit(tmp_path / "other", 0)
        run(tmp_path / "other", "push", "-q")
        run(dev, "fetch", "-q")
    else:
        run(dev, "reset", "-q", "--hard", "origin/main")
    calls.clear()
    assert [round(a / DAY) for a in ages(dev)] == {"push": [0], "fetch": [3], "reset": []}[event]
    assert len(calls) == 1


def test_branch_pushed_under_another_name_than_its_upstream_is_clean(dev):
    run(dev, "checkout", "-qb", "feature", "--track", "origin/main")
    commit(dev, 3)
    run(dev, "push", "-q", "origin", "feature")
    assert ages(dev) == []


def test_git_error_and_timeout_are_unknown(dev, tmp_path, monkeypatch):
    broken = tmp_path / "dev" / "broken"
    (broken / ".git").mkdir(parents=True)
    assert d.work_times(broken, time.time()) is None

    def slow(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 20)
    monkeypatch.setattr(d.subprocess, "run", slow)
    assert d.work_times(dev, time.time()) is None


def test_linked_worktrees_are_skipped_but_a_separate_git_dir_is_not(dev, tmp_path):
    run(dev, "worktree", "add", "-q", "../wt", "-b", "wt")
    run(tmp_path / "dev", "init", "-q", "--separate-git-dir", str(tmp_path / "elsewhere"), "split")
    assert sorted(p.name for p in d.find_repos(tmp_path / "dev")) == ["repo", "split"]


def count_calls(monkeypatch):
    calls, real = [], d.subprocess.run
    monkeypatch.setattr(d.subprocess, "run", lambda cmd, **kw: (
        calls.append(cmd) if "--no-optional-locks" in cmd else None) or real(cmd, **kw))
    return calls


def test_one_git_call_per_normal_poll_and_branches_once_a_day(dev, monkeypatch):
    calls, now = count_calls(monkeypatch), time.time()
    d.work_times(dev, now)
    first = len(calls)
    for hours in (0.25, 12, 23.9):
        d.work_times(dev, now + hours * HOUR)
    assert first == 2 and len(calls) == first + 3
    d.work_times(dev, now + DAY)
    assert len(calls) == first + 3 + 2
    assert all("--no-optional-locks" in c for c in calls)


def test_failed_branch_check_is_unknown_and_retried_in_an_hour(dev, monkeypatch):
    real, now = d.git, time.time()
    monkeypatch.setattr(d, "git", lambda r, *a: None if a[0] == "log" else real(r, *a))
    assert d.work_times(dev, now) is None
    monkeypatch.setattr(d, "git", real)
    assert d.work_times(dev, now + 900) is None
    assert d.work_times(dev, now + HOUR) == []


@pytest.mark.parametrize("cleared_by", ["push", "delete"])
def test_pushed_or_deleted_branch_clears_before_the_next_daily_look(dev, cleared_by):
    run(dev, "checkout", "-qb", "claude/x")
    run(dev, "commit", "-qm", "x", "--allow-empty")
    run(dev, "checkout", "-q", "main")
    assert len(ages(dev, time.time())) == 1
    run(dev, "pack-refs", "--all")
    assert len(ages(dev, time.time())) == 1
    time.sleep(0.05)
    run(dev, *(("push", "-q", "origin", "claude/x") if cleared_by == "push" else ("branch", "-qD", "claude/x")))
    assert ages(dev, time.time()) == []


def test_branch_whose_upstream_was_deleted_is_parked(dev):
    run(dev, "checkout", "-qb", "merged-pr")
    run(dev, "commit", "-qm", "x", "--allow-empty")
    run(dev, "push", "-qu", "origin", "merged-pr")
    run(dev, "push", "-q", "origin", "--delete", "merged-pr")
    assert d.work_times(dev, time.time()) == [(0.0, 0.0)]


def test_repo_without_a_remote_only_counts_uncommitted_work(dev):
    run(dev, "remote", "remove", "origin")
    assert d.work_times(dev, time.time()) == []


NOW = 1_800_000_000


def state(**repos):
    return d.summarise([(name, None if hours is None else [(NOW - h * HOUR,) * 2 for h in hours])
                        for name, hours in repos.items()], NOW)


def test_colour_follows_age_not_count():
    assert (state(a=[]).text, state(a=[]).color) == ("0", GREEN)
    many_new = state(**{"r%d" % i: [i] for i in range(12)})
    assert (many_new.text, many_new.color) == ("12", AMBER)
    assert state(a=[25]).color == RED
    parked = state(a=[24 * 30], b=[24 * 8])
    assert (parked.text, parked.color) == ("0", AMBER) and "2 parked" in parked.tooltip
    assert state(a=[1, 24 * 30]).color == AMBER         # a stale leftover beside today's work


def test_newest_first():
    s = state(old=[100], new=[1], mid=[30], idle=[])
    assert "new, mid, old" in s.tooltip


def test_unreadable_is_never_green_and_always_mentioned():
    s = state(a=[], b=None)
    assert (s.text, s.color) == ("?", GREY) and "1 unreadable: b" in s.tooltip
    assert "1 unreadable: b" in state(a=[1], b=None).tooltip
