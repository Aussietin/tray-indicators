#!/usr/bin/env python3
"""
tray_indicator.py - reusable Windows system-tray indicator harness.

Extracted from claude-tray. Renders a donut/ring icon with centre text, a
colour-coded ring, a tooltip, a dynamic right-click menu, and one-shot toast
notifications. You supply a poll function that returns a State; the harness
owns rendering, the poll loop, the menu, error handling, and toast de-dup.

    from tray_indicator import Indicator, State, GREEN, AMBER, RED, GREY

    def poll():
        return State(fraction=1.0, text="OK", color=GREEN,
                     tooltip="all good", menu_label="Everything fine")

    Indicator("my_thing", poll, poll_seconds=30).run()

Design rule learned the hard way (see vault: claude-tray): a tray light should
measure honest, machine-local signals - never reverse-engineer a number that an
authoritative system already owns.
"""

import threading
import time
from dataclasses import dataclass

from PIL import Image, ImageDraw, ImageFont
import pystray

FONT_PATH = "C:/Windows/Fonts/segoeuib.ttf"

# Shared palette (RGBA)
GREEN = (76, 175, 80, 255)
AMBER = (255, 193, 7, 255)
RED   = (244, 67, 54, 255)
GREY  = (120, 120, 120, 255)
BLUE  = (33, 150, 243, 255)

# Windows' NOTIFYICONDATAW buffers, less the terminating null. pystray passes text
# through unclipped and ctypes raises ValueError when it doesn't fit.
MAX_TOOLTIP     = 127
MAX_TOAST       = 255
MAX_TOAST_TITLE = 63


def clip(text, limit):
    """Cut text to `limit` UTF-16 units, which is how Windows counts (an emoji is two)."""
    if len(text.encode("utf-16-le", "replace")) <= limit * 2:
        return text
    return text.encode("utf-16-le", "replace")[:(limit - 3) * 2].decode("utf-16-le", "ignore") + "..."


@dataclass
class State:
    """One snapshot of an indicator. Returned by a poll function."""
    fraction: float = 1.0          # ring fill 0..1 (use 1.0 for a status light)
    text: str = ""                 # centre label
    color: tuple = GREEN           # ring colour
    tooltip: str = ""              # hover tooltip
    menu_label: str = ""           # first (disabled) line of the right-click menu
    notify: tuple = None           # (title, message) - fired once until it changes


def _rounded_square(d, a, b, fill):
    d.rounded_rectangle([a, a, b, b], radius=(b - a) * 0.28, fill=fill)


def _diamond(d, a, b, fill):
    cx = cy = (a + b) / 2
    d.polygon([(cx, a), (b, cy), (cx, b), (a, cy)], fill=fill)


def _hexagon(d, a, b, fill):
    import math
    cx = cy = (a + b) / 2
    r = (b - a) / 2
    pts = [(cx + r * math.cos(math.radians(60 * i - 30)),
            cy + r * math.sin(math.radians(60 * i - 30))) for i in range(6)]
    d.polygon(pts, fill=fill)


def _house(d, a, b, fill):
    cx = (a + b) / 2
    body_top = a + (b - a) * 0.42
    d.polygon([(cx, a), (b, body_top), (b, b), (a, b), (a, body_top)], fill=fill)


def _card(d, a, b, fill):
    d.rounded_rectangle([a, a + (b - a) * 0.12, b, b - (b - a) * 0.12],
                        radius=(b - a) * 0.16, fill=fill)


# One fixed silhouette per app, so it's recognisable in the tray without
# reading text (see vault: 2026-08-04 tray icon redesign) -- shape carries
# identity, colour carries status, and text should stay to a single glyph
# since anything longer doesn't survive Windows scaling this down to ~20px.
SHAPES = {
    "circle": None,           # special-cased below (keeps pieslice fractions)
    "square": _rounded_square,
    "diamond": _diamond,
    "hexagon": _hexagon,
    "house": _house,
    "card": _card,
}


def _build_icon(state, font_path, shape="circle"):
    sz, pad, hole = 128, 2, 12
    img = Image.new("RGBA", (sz, sz), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    frac = max(0.0, min(state.fraction, 1.0))

    if shape == "circle":
        # keeps fractional fill (pieslice) -- the one light that uses a
        # real, non-binary fraction (dirty-repos' proportion dirty) needs it.
        d.ellipse([pad, pad, sz - pad, sz - pad], fill=(70, 70, 70, 255))
        if frac > 0.005:
            d.pieslice([pad, pad, sz - pad, sz - pad],
                       start=-90, end=-90 + frac * 360, fill=state.color)
        d.ellipse([hole, hole, sz - hole, sz - hole], fill=(24, 24, 24, 255))
    else:
        draw_shape = SHAPES.get(shape, _rounded_square)
        draw_shape(d, pad, sz - pad, (70, 70, 70, 255))
        if frac > 0.005:
            draw_shape(d, pad, sz - pad, state.color)
        draw_shape(d, hole, sz - hole, (24, 24, 24, 255))

    label = state.text or ""
    if label:
        n = len(label)
        font_size = 46 if n <= 1 else 30 if n <= 2 else 24 if n <= 4 else 18
        try:
            font = ImageFont.truetype(font_path, font_size)
        except OSError:
            font = ImageFont.load_default()
        bbox = d.textbbox((0, 0), label, font=font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        d.text(((sz - tw) // 2 - bbox[0], (sz - th) // 2 - bbox[1]),
               label, fill=(240, 240, 240, 255), font=font)
    return img


class Indicator:
    def __init__(self, name, poll, *, poll_seconds=60, font_path=FONT_PATH,
                 shape="circle", extra_items=()):
        """
        name         - stable id used by pystray.
        poll         - callable returning a State. Exceptions are caught and
                       rendered as a red "!" so a flaky poll never kills the icon.
        shape        - one of SHAPES (circle/square/diamond/hexagon/house/card),
                       fixed per app so it's recognisable in the tray without
                       reading text -- see SHAPES above.
        extra_items  - iterable of (label, callback) where callback takes the
                       pystray icon, inserted above Refresh/Quit.
        """
        self.name = name
        self.poll = poll
        self.poll_seconds = poll_seconds
        self.font_path = font_path
        self.shape = shape
        self.extra_items = tuple(extra_items)
        self._state = State(text="...", color=GREY,
                            tooltip=name + " - loading...", menu_label="Loading...")
        self._last_notify = None

    def _safe_poll(self):
        try:
            s = self.poll()
            if not isinstance(s, State):
                raise TypeError("poll() must return a State")
            return s
        except Exception as e:                       # never let a bad poll kill the icon
            return State(fraction=1.0, text="!", color=RED,
                         tooltip="{} - error: {}".format(self.name, e),
                         menu_label="Error: {}".format(e))

    def _apply(self, icon, state):
        self._state = state
        icon.icon = _build_icon(state, self.font_path, self.shape)
        icon.title = clip(state.tooltip or self.name, MAX_TOOLTIP)
        icon.update_menu()
        if state.notify and state.notify != self._last_notify:
            self._last_notify = state.notify
            title, message = state.notify
            icon.notify(clip(message, MAX_TOAST), clip(title, MAX_TOAST_TITLE))
        elif not state.notify:
            self._last_notify = None

    def _refresh(self, icon):
        """Poll once and show the result. Never raises: this runs in the poll thread,
        and an exception there would leave the last icon on screen for good."""
        try:
            self._apply(icon, self._safe_poll())
        except Exception as e:
            try:
                self._apply(icon, State(text="!", color=RED,
                                        tooltip="{} - display error: {}".format(self.name, e),
                                        menu_label="Display error: {}".format(e)))
            except Exception:
                pass                                 # the next poll tries again

    def _loop(self, icon):
        while True:
            self._refresh(icon)
            time.sleep(self.poll_seconds)

    def _start(self, icon):
        # Runs once the icon exists, so a slow first poll shows "..." rather than nothing,
        # and a toast from the first poll is delivered.
        icon.visible = True
        threading.Thread(target=self._loop, args=(icon,), daemon=True).start()

    def run(self):
        icon = pystray.Icon(self.name, _build_icon(self._state, self.font_path, self.shape),
                            clip(self._state.tooltip, MAX_TOOLTIP))

        items = [
            pystray.MenuItem(lambda _: self._state.menu_label or self.name,
                             None, enabled=False),
            pystray.Menu.SEPARATOR,
        ]
        for label, cb in self.extra_items:
            if isinstance(cb, pystray.Menu):      # (label, Menu) -> submenu
                items.append(pystray.MenuItem(label, cb))
            else:
                items.append(pystray.MenuItem(
                    label, (lambda c: (lambda i, _: c(i)))(cb)))
        items += [
            pystray.MenuItem("Refresh now", lambda i, _: self._refresh(i)),
            pystray.MenuItem("Quit",        lambda i, _: i.stop()),
        ]
        icon.menu = pystray.Menu(*items)
        icon.run(self._start)
