#!/usr/bin/env python3
"""
dirty_repos_light.py - tray light for uncommitted / unpushed git work.

Each repo's uncommitted files, stashes and unpushed branches are aged, and the colour comes
from the ages, not from how many repos there are. A branch is as old as its oldest unpushed
commit, and parked once its newest is older than PARKED_DAYS:
  RED   "n"  - something has sat for over OLD_H hours and isn't parked: commit or push it
  AMBER "n"  - only work newer than OLD_H, or ("0") only parked work
  GREY  "?"  - nothing found, but some repos could not be read
  GREEN "0"  - everything committed and pushed
Centre = repos with work that isn't parked; tooltip lists them newest first, then
counts parked and unreadable repos. Being behind the remote is not work at risk, so it
doesn't count. Repos with no remote are only checked for uncommitted files and stashes.

git status leaks kernel tokens on the author's machine, so a normal poll makes one git call
per repo. Branches with commits on no remote are looked up once a day per repo. Between looks
only the checked-out branch is followed, and only if it has an upstream, so new commits on any
other branch can take up to BRANCH_CHECK_H hours to show. Commits on a detached HEAD that are on
no branch are not seen. Rebasing or amending unpushed commits restarts their age.
Windows Dev tree only (WSL repos are skipped to avoid hangs when WSL is off - same rule as
dirty-repos).
"""

import os
import re
import sys
import time
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tray_indicator import Indicator, State, GREEN, AMBER, RED, GREY

SCAN_DIRS = [Path(os.environ.get("REPOS_DIR", Path.home() / "Dev"))]
MAX_DEPTH = 3
POLL      = 900          # 15 min: each git status leaks ~3 kernel tokens on the author's machine (Dec 2026)
RESCAN    = 600          # rediscover repos every 10 min, not every poll
OLD_H       = 24         # work left this long turns the light red
PARKED_DAYS = 7          # untouched this long = parked: still counted, no longer red
BRANCH_CHECK_H = 24      # look for branches on no remote this often per repo
BRANCH_RETRY_H = 1       # ... and this soon after a failed look
GIT_TIMEOUT = 20
SKIP_DIRS = {"node_modules"}
NO_WINDOW = 0x08000000

_repo_cache = {"t": 0.0, "repos": []}
_branch_cache = {}       # repo -> (looked at, {branch: (oldest, newest, last seen unpushed)} or None if it failed)


def git_dir(repo):
    """The repo's git directory, following a .git file. None for a linked worktree: its
    branches and stashes belong to the main checkout, which is scanned itself."""
    dot = repo / ".git"
    if dot.is_dir():
        return dot
    try:
        target = repo / dot.read_text(encoding="utf-8").partition("gitdir:")[2].strip()
    except OSError:
        return dot
    return None if (target / "commondir").exists() else target


def find_repos(base, max_depth=MAX_DEPTH):
    repos = []
    base = Path(base)
    if not base.exists():
        return repos

    def walk(d, depth):
        if depth > max_depth:
            return
        if (d / ".git").exists():
            if git_dir(d) is not None:
                repos.append(d)
            return                             # don't descend into a repo
        try:
            for child in d.iterdir():
                # "_" dirs (_worktrees, _scratch*, _art...) hold agent worktrees and caches:
                # walking them every poll cost ~18 s of disk walk and ~100 git calls
                if (child.is_dir() and child.name[0] not in "._"
                        and child.name not in SKIP_DIRS):
                    walk(child, depth + 1)
        except OSError:
            return

    walk(base, 0)
    return repos


def git(repo, *args):
    """stdout, or None on any failure. --no-optional-locks: never hold index.lock while someone commits."""
    try:
        r = subprocess.run(["git", "--no-optional-locks", "-C", str(repo), *args], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=GIT_TIMEOUT,
                           creationflags=NO_WINDOW)
        return r.stdout if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def mtime(path):
    """Modified time of path, or of its nearest existing parent (a deletion touches the folder)."""
    for p in (path, *path.parents):
        try:
            return p.stat().st_mtime
        except OSError:
            continue
    return 0.0


def changed_paths(entries):
    """Paths from the NUL-separated entries of `git status --porcelain=v2 -z`."""
    entries, paths = iter(entries), []
    for e in entries:
        if e[:2] in ("? ", "1 ", "2 ", "u "):
            fields_before_path = {"?": 1, "1": 8, "2": 9, "u": 10}[e[0]]
            paths.append(e.split(" ", fields_before_path)[-1])
            if e[0] == "2":
                next(entries, None)            # a rename is followed by its old path
    return paths


def has_remote(gd):
    try:
        return re.search(r"^\s*\[remote ", (gd / "config").read_text(encoding="utf-8", errors="replace"), re.M)
    except OSError:
        return False


def look_for_unpushed(repo, now):
    """{branch: (oldest, newest, now)} commit times of the commits on no remote, or None if git
    failed. A branch whose upstream was deleted (the usual leftover of a squash-merged PR) gets
    times of 0, so it counts as parked and never as red."""
    log = git(repo, "log", "--branches", "--not", "--remotes", "--topo-order",
              "--decorate=full", "--decorate-refs=refs/heads", "--format=%H%x09%P%x09%ct%x09%D")
    refs = git(repo, "for-each-ref", "refs/heads", "--format=%(refname) %(upstream:track)") if log else ""
    if log is None or refs is None:
        return None
    gone = {l.split(" ")[0] for l in refs.splitlines() if l.endswith("[gone]")}
    on, times = {}, {}                         # commit -> branches containing it; branch -> commit times
    for commit, parents, when, names in (l.split("\t") for l in log.splitlines()):
        branches = on.pop(commit, set()) | {n for n in names.replace("HEAD -> ", "").split(", ") if n}
        for parent in parents.split():         # topo order: every child comes before its parents
            on.setdefault(parent, set()).update(branches)
        for ref in branches:
            times.setdefault(ref, []).append(0.0 if ref in gone else float(when))
    return {ref[len("refs/heads/"):]: (min(t), max(t), now) for ref, t in times.items()}


def unpushed_branches(repo, gd, head, now):
    """[(oldest, newest)] commit times per local branch with commits on no remote, or None if that
    is unknown. Asks git at most once per BRANCH_CHECK_H, and in between follows the checked-out
    branch through `head`, the header lines of this poll's `git status`."""
    at, found = _branch_cache.get(repo, (float("-inf"), None))
    if now - at >= (BRANCH_RETRY_H if found is None else BRANCH_CHECK_H) * 3600:
        at, found = now, look_for_unpushed(repo, now)
        _branch_cache[repo] = at, found
    if found is None:
        return None

    # Between looks, drop branches that were pushed or deleted since, going by git's own files.
    def pushed(b):
        return any(p.stat().st_mtime > found[b][2] for p in (gd / "refs" / "remotes").glob("*/" + b))

    try:
        packed = (gd / "packed-refs").read_text(encoding="utf-8", errors="replace").split()
    except OSError:
        packed = ()

    def deleted(b):
        return not (gd / "refs" / "heads" / b).exists() and "refs/heads/" + b not in packed

    current, (ahead, _, behind) = head.get("branch.head"), head.get("branch.ab", "").partition(" ")
    for b in list(found):
        # A fetch moves the remote branch too. If ours is still ahead and now also behind, that
        # was someone else's push, and our commits are as old as they were.
        diverged = b == current and ahead not in ("", "+0") and behind != "-0"
        if deleted(b) or (b == current and ahead == "+0") or (pushed(b) and not diverged):
            del found[b]
    if ahead not in ("", "+0"):
        moved = mtime(gd / "logs" / "refs" / "heads" / current)
        if current in found:
            oldest, newest, _ = found[current]
            found[current] = oldest, max(newest, moved), now
        elif moved > at:                       # else the look found these commits on some remote
            found[current] = moved, moved, now
    return [(oldest, newest) for oldest, newest, _ in found.values()]


def stash_times(gd):
    """When each stash was made, from the stash's reflog."""
    log = gd / "logs" / "refs" / "stash"
    try:
        found = re.findall(r"> (\d+) [+-]\d{4}(?:\t|$)", log.read_text(encoding="utf-8", errors="replace"), re.M)
    except OSError:
        found = []
    return [float(t) for t in found] or [mtime(log)]


def work_times(repo, now):
    """[(oldest, newest)] times of each piece of uncommitted or unpushed work; they differ only
    for a branch. None = could not tell."""
    gd = git_dir(repo) or repo / ".git"
    out = git(repo, "status", "--porcelain=v2", "--branch", "--show-stash", "-z")
    if out is None:
        return None
    entries = out.split("\0")
    times = [mtime(repo / p) for p in changed_paths(entries)]
    head = {k: v for k, _, v in (e[2:].partition(" ") for e in entries if e.startswith("# "))}
    if head.get("stash"):
        times += stash_times(gd)
    work = [(t, t) for t in times]
    if has_remote(gd):
        branches = unpushed_branches(repo, gd, head, now)
        if branches is None:
            return work or None
        work += branches
    return work


def cached_repos():
    now = time.monotonic()
    if not _repo_cache["repos"] or now - _repo_cache["t"] > RESCAN:
        repos = []
        for base in SCAN_DIRS:
            repos.extend(find_repos(base))
        _repo_cache.update(t=now, repos=repos)
    return _repo_cache["repos"]


def summarise(results, now):
    """State from [(repo name, work_times)]."""
    total = len(results)
    unknown = [name for name, times in results if times is None]
    # per repo: [(hours since its oldest part, hours since its newest part)] for each piece of work
    work = sorted(((name, [((now - a) / 3600, (now - b) / 3600) for a, b in times]) for name, times in results if times),
                  key=lambda w: min(newest for _, newest in w[1]))
    live = [(name, [o for o, newest in ages if newest < PARKED_DAYS * 24]) for name, ages in work]
    recent = [name for name, ages in live if ages]
    parked = [name for name, ages in live if not ages]
    old = [name for name, ages in live if any(o >= OLD_H for o in ages)]

    def line(shown):
        bits = []
        if recent:
            bits.append("{} with work ({} over {}h): {}{}".format(
                len(recent), len(old), OLD_H, ", ".join(recent[:shown]), "..." if len(recent) > shown else ""))
        if parked:
            bits.append("{} parked ({}d+ or upstream deleted)".format(len(parked), PARKED_DAYS))
        if unknown:
            bits.append("{} unreadable: {}".format(len(unknown), ", ".join(unknown[:2])))
        # counts first: Windows cuts a long tooltip from the end
        return " | ".join(bits[1:] + bits[:1] if recent else bits)

    if not work and not unknown:
        msg = "All {} repos committed and pushed".format(total)
        return State(text="0", color=GREEN, tooltip=msg, menu_label=msg)
    if not work:
        return State(text="?", color=GREY, tooltip=line(4), menu_label=line(12))
    return State(fraction=max(0.12, len(recent) / total), text=str(min(len(recent), 99)),
                 color=RED if old else AMBER, tooltip=line(4), menu_label=line(12))


def poll():
    repos = cached_repos()
    if not repos:
        return State(fraction=1.0, text="0", color=GREY,
                     tooltip="No git repos found under " + str(SCAN_DIRS[0]),
                     menu_label="No repos found")
    now = time.time()
    # Each call mostly waits on the git process, so a small thread pool cuts the wall time.
    with ThreadPoolExecutor(max_workers=8) as ex:
        times = list(ex.map(lambda r: work_times(r, now), repos))
    return summarise([(r.name, t) for r, t in zip(repos, times)], now)


if __name__ == "__main__":
    Indicator("dirty_repos", poll, poll_seconds=POLL, shape="circle").run()
