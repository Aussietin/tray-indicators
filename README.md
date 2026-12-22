# tray-indicators

A tiny platform for Windows system-tray status lights. Write one `poll()`
function that returns a `State`; the harness owns the icon rendering, the
poll loop, the right-click menu, error handling, and one-shot toast
notifications on state change.

```python
from tray_indicator import Indicator, State, GREEN, AMBER, RED

def poll():
    return State(text="OK", color=GREEN, tooltip="all good",
                 menu_label="Everything fine")

Indicator("my_thing", poll, poll_seconds=30).run()
```

## Why

Small background facts — is my vault syncing, do I have uncommitted repos,
is the work timer running — each want a glanceable indicator, not a
notification and not an app window. Rather than build a bespoke tray app
per fact, this is the shared harness they all run on.

**Design rule (learned the hard way):** a tray light should measure honest,
machine-local signals — never reverse-engineer a number that an
authoritative system already owns.

## How it works

`tray_indicator.py` renders a ring/donut icon with a centre glyph, a
colour-coded ring (green / amber / red / grey), a tooltip, and a dynamic
right-click menu. Each light can also pick a **shape** (circle, rounded
square, diamond, hexagon, house) so several similar-coloured lights stay
distinguishable at real tray size (~20px), where colour and text alone
aren't enough. The harness fires a toast once per state change and
de-dupes until the state changes again; a `poll()` that raises is rendered
as a red `!` rather than crashing the tray. Tooltips and toasts are cut to
Windows' length limits.

## Included lights

| Light | Watches | Shape |
|---|---|---|
| `vault_git_light.py` | the vault's main git checkout: stuck rebase/merge, detached HEAD, behind origin, uncommitted or unpushed work | square |
| `dirty_repos_light.py` | git repos under a configured dir with uncommitted files, stashes or unpushed commits. A branch is as old as its oldest unpushed commit. Red when something has sat for over 24 hours, amber when it is newer or parked (untouched for 7 days, or its upstream was deleted), `?` when a repo can't be read. New commits on a branch with no upstream can take a day to show | circle |
| `homestead_light.py` | the self-hosted household-ops service: overdue / soon-due tasks, reachability | house |
| `machine_health_light.py` | kernel paged pool + access-token count (leak watch), commit charge, C: free; logs a sample with the five largest pool tags each poll. Toasts each problem at most once per 12 hours | diamond |
| `usage_light.py` | Claude Max weekly usage pace: the last live reading plus this PC's tokens since. Grey `?` once the reading is over 24 hours old, because the limit is account-wide and local transcripts can't measure it | card |
| `clockon_light.py` | whether a `clockon` time-tracking timer is running. Retired from startup 2026-11-05 (unused since July) | hexagon |

`vault_sync.py` (Google Drive vault sync) was removed 2026-11-05: the vault moved to git, and it was watching a
stale Drive copy.

These are the author's own lights, so treat them as worked examples. Local
paths come from environment variables (`VAULT_DIR`, `REPOS_DIR`,
`USAGE_LEDGER_DIR`, `TOKEN_SAMPLE_LOG`, `CLOCKON_PY`) with a home-directory
default; `start-trays.vbs` builds its paths from `%USERPROFILE%` and
`%LOCALAPPDATA%`. Point them at your own setup, or copy the pattern for your
own `poll()`.

## Run

```
pip install -r requirements.txt
pythonw tray_indicator.py               # a single light
```

`start-trays.vbs` launches the configured lights silently via
`pythonw` (no console windows) — edit its `base` / `pyw` paths, then
double-click it or drop a shortcut in `shell:startup` to run on login.

## Test

```
pip install pytest
pytest -q
```

## License

MIT
