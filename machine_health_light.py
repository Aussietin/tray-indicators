#!/usr/bin/env python3
"""
machine_health_light.py - tray light for this laptop's memory and disk headroom.

Watches the kernel access-token leak found 2026-11-04 (pool tag Toke grew to 3.46 M live
tokens / 16.5 GB paged pool and pushed commit to the limit; vault:
[[2026-11-04 C drive and Google Drive cleanup]], [[Kernel Pool Tag Check]]):
  RED   "!"  - paged pool > 4 GB, commit > 85% of limit, or C: < 50 GB free: restart / clean up
  AMBER "!"  - paged pool > 2.5 GB, or C: < 100 GB free
  GREEN ""   - fine; tooltip has the numbers
Every poll also appends a line to SystemMaintenance\\token_sample.log with live tokens,
counts of the heavy apps running and the largest paged pool tags in MB, so growth that the
Toke tag does not explain names its own culprit. A tray light instead of a scheduled task:
console tasks freeze on this laptop (2026-11-05).
Each red condition toasts at most once per TOAST_EVERY_H, in fixed words; the live numbers
are in the tooltip.
Diamond-shaped.
"""

import collections
import ctypes
import os
import shutil
import subprocess
import sys
import time
from ctypes import wintypes
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tray_indicator import Indicator, State, GREEN, AMBER, RED

POLL      = 600
LOG       = os.environ.get("TOKEN_SAMPLE_LOG", os.path.expanduser(r"~\token_sample.log"))
WATCH     = ("Unity", "Godot", "codex", "claude", "git", "node", "python", "pwsh", "java", "vmmem")
TOP_TAGS  = 5
TOAST_EVERY_H = 12
NO_WINDOW = 0x08000000
GB        = 1 << 30
MB        = 1 << 20

_last_toast = {}         # condition -> time.time() of its last toast


class PerfInfo(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD)] + [(n, ctypes.c_size_t) for n in (
        "CommitTotal", "CommitLimit", "CommitPeak", "PhysicalTotal", "PhysicalAvailable",
        "SystemCache", "KernelTotal", "KernelPaged", "KernelNonpaged", "PageSize")] + [
        ("HandleCount", wintypes.DWORD), ("ProcessCount", wintypes.DWORD), ("ThreadCount", wintypes.DWORD)]


class Tag(ctypes.Structure):
    _fields_ = [("Tag", ctypes.c_char * 4), ("PagedAllocs", ctypes.c_ulong), ("PagedFrees", ctypes.c_ulong),
                ("PagedUsed", ctypes.c_size_t), ("NonPagedAllocs", ctypes.c_ulong), ("NonPagedFrees", ctypes.c_ulong),
                ("NonPagedUsed", ctypes.c_size_t)]


def tag_name(raw):
    """Printable pool tag, padded: 'Se  ' -> 'Se'. The high bit of the last byte marks protected tags."""
    return "".join(chr(b & 0x7F) if 32 < b & 0x7F < 127 else "_" for b in raw.ljust(4)).rstrip("_") or "?"


def pool_tags():
    """[(tag, paged bytes, live allocations)] for every kernel pool tag, largest paged use first."""
    nt, size = ctypes.WinDLL("ntdll"), 1 << 21
    while True:
        buf, ret = ctypes.create_string_buffer(size), ctypes.c_ulong()
        st = nt.NtQuerySystemInformation(22, buf, size, ctypes.byref(ret)) & 0xFFFFFFFF  # SystemPoolTagInformation
        if st != 0xC0000004:  # STATUS_INFO_LENGTH_MISMATCH
            break
        size = max(size * 2, ret.value + 4096)
    count = ctypes.c_ulong.from_buffer(buf).value
    tags = [(tag_name(t.Tag), t.PagedUsed, (t.PagedAllocs - t.PagedFrees) + (t.NonPagedAllocs - t.NonPagedFrees))
            for t in (Tag * count).from_buffer(buf, ctypes.sizeof(ctypes.c_size_t))]
    return sorted(tags, key=lambda t: -t[1])


def red_conditions(paged, commit, limit, free):
    """[(fixed toast text, detail with live numbers)] for each red condition that holds."""
    return [(fixed, live) for bad, fixed, live in (
        (paged > 4, "Kernel pool over 4 GB: restart soon", "kernel pool {:.1f} GB - restart soon".format(paged)),
        (commit / limit > 0.85, "Memory commit over 85%: close apps or restart",
         "commit {:.0f}/{:.0f} GB".format(commit, limit)),
        (free < 50, "C: under 50 GB free: clean up", "C: {:.0f} GB free".format(free))) if bad]


def due_toast(conditions, now):
    """Toast for the conditions that need one now, or None. A new condition toasts at once. A repeat
    waits TOAST_EVERY_H, and up to that long again for the other red conditions to come due, so that
    two standing problems share one toast."""
    hours = {c: (now - _last_toast.get(c, float("-inf"))) / 3600 for c in conditions}
    share = all(h >= TOAST_EVERY_H for h in hours.values())
    due = [c for c, h in hours.items() if h >= TOAST_EVERY_H * (1 if share else 2)]
    _last_toast.update((c, now) for c in due)
    return ("Laptop health", "; ".join(due)) if due else None


def log_sample(toke, paged, commit, limit, top):
    try:
        out = subprocess.run(["tasklist", "/fo", "csv", "/nh"], capture_output=True, text=True,
                             timeout=60, creationflags=NO_WINDOW).stdout
        names = [l.split('","')[0].strip('"').lower() for l in out.splitlines() if l]
        c = collections.Counter(next((w for w in WATCH if n.startswith(w.lower())), None) for n in names)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write("{:%Y-%m-%d %H:%M} toke {} paged {:.1f} GB commit {:.0f}/{:.0f} procs {} | {} | pool MB {}\n".format(
                datetime.now(), toke, paged, commit, limit, len(names),
                " ".join("{}={}".format(w, c[w]) for w in WATCH if c[w]),
                " ".join("{}={:.0f}".format(name, used / MB) for name, used, _ in top)))
    except Exception:
        pass  # logging must never break the light


def poll():
    pi = PerfInfo(cb=ctypes.sizeof(PerfInfo))
    ctypes.WinDLL("psapi").GetPerformanceInfo(ctypes.byref(pi), pi.cb)
    commit, limit = pi.CommitTotal * pi.PageSize / GB, pi.CommitLimit * pi.PageSize / GB
    paged = pi.KernelPaged * pi.PageSize / GB
    free = shutil.disk_usage("C:\\").free / GB
    tags = pool_tags()
    toke = next((live for name, _, live in tags if name == "Toke"), 0)
    log_sample(toke, paged, commit, limit, tags[:TOP_TAGS])

    summary = "pool {:.1f} GB ({:,} tokens) | commit {:.0f}/{:.0f} GB | C: {:.0f} GB free".format(
        paged, toke, commit, limit, free)
    if tags:
        summary += " | top {} {:.1f} GB".format(tags[0][0], tags[0][1] / GB)
    red = red_conditions(paged, commit, limit, free)
    if red:
        return State(text="!", color=RED, tooltip=summary, menu_label="; ".join(live for _, live in red),
                     notify=due_toast([fixed for fixed, _ in red], time.time()))
    if paged > 2.5 or free < 100:
        return State(text="!", color=AMBER, tooltip=summary, menu_label=summary)
    return State(text="", color=GREEN, tooltip=summary, menu_label=summary)


if __name__ == "__main__":
    Indicator("machine_health", poll, poll_seconds=POLL, shape="diamond").run()
