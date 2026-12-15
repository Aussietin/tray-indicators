#!/usr/bin/env python3
"""
dirty_repos_light.py - tray light for uncommitted / unpushed git work.

GREEN "0"  - every repo clean
AMBER "n"  - 1-2 repos need attention
RED   "n"  - 3+ repos need attention
Centre = number of dirty repos; tooltip lists them. Windows Dev tree only
(WSL repos are skipped to avoid hangs when WSL is off - same rule as dirty-repos).
"""

import os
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
SKIP_DIRS = {"node_modules"}
NO_WINDOW = 0x08000000

_repo_cache = {"t": 0.0, "repos": []}


def find_repos(base, max_depth=MAX_DEPTH):
    repos = []
    base = Path(base)
    if not base.exists():
        return repos

    def walk(d, depth):
        if depth > max_depth:
            return
        if (d / ".git").exists():
            repos.append(d)                    # don't descend into a repo
            return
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


def repo_needs_attention(repo):
    """True if the repo has uncommitted changes or local commits not pushed."""
    # One call instead of status + two rev-lists: v2 --branch prints "# branch.ab +ahead -behind"
    # when there is an upstream, and any non-"#" line is a changed or untracked file.
    try:
        st = subprocess.run(
            ["git", "-C", str(repo), "status", "--porcelain=v2", "--branch"],
            capture_output=True, text=True, timeout=8, creationflags=NO_WINDOW)
        if st.returncode != 0:
            return False
        for line in st.stdout.splitlines():
            if not line.startswith("#"):
                return True
            if line.startswith("# branch.ab ") and line.split()[2:4] != ["+0", "-0"]:
                return True
        return False
    except Exception:
        return False


def cached_repos():
    now = time.monotonic()
    if not _repo_cache["repos"] or now - _repo_cache["t"] > RESCAN:
        repos = []
        for base in SCAN_DIRS:
            repos.extend(find_repos(base))
        _repo_cache.update(t=now, repos=repos)
    return _repo_cache["repos"]


def poll():
    repos = cached_repos()
    total = len(repos)

    if total == 0:
        return State(fraction=1.0, text="0", color=GREY,
                     tooltip="No git repos found under " + str(SCAN_DIRS[0]),
                     menu_label="No repos found")

    # Sequential git subprocess calls across ~20 repos took ~3s (measured);
    # a thread pool cuts that to under 1s since each call is mostly waiting
    # on the git process, not CPU-bound in this thread — lets POLL drop from
    # 120s to 60s without meaningfully increasing background load.
    with ThreadPoolExecutor(max_workers=8) as ex:
        flags = list(ex.map(repo_needs_attention, repos))
    dirty = [r.name for r, needs in zip(repos, flags) if needs]
    n = len(dirty)

    if n == 0:
        return State(fraction=1.0, text="0", color=GREEN,
                     tooltip="All {} repos clean".format(total),
                     menu_label="All {} repos clean".format(total))

    color = AMBER if n <= 2 else RED
    sample = ", ".join(dirty[:4])
    frac = max(0.12, n / total)
    label = str(n) if n < 10 else "9+"
    return State(fraction=frac, text=label, color=color,
                 tooltip="{} of {} repos need attention: {}".format(n, total, sample),
                 menu_label="{} of {} need attention - {}".format(n, total, sample))


if __name__ == "__main__":
    Indicator("dirty_repos", poll, poll_seconds=POLL, shape="circle").run()
