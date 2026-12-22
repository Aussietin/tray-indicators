import pytest
import tray_indicator as ti


class WindowsLikeIcon:
    """Rejects what the real NOTIFYICONDATAW buffers reject."""
    def __init__(self):
        self.titles, self.toasts, self.icon = [], [], None

    @property
    def title(self):
        return self.titles[-1]

    @title.setter
    def title(self, value):
        if len(value.encode("utf-16-le")) // 2 > 127:
            raise ValueError("string too long")
        self.titles.append(value)

    def update_menu(self):
        pass

    def notify(self, message, title):
        if len(message) > 255 or len(title) > 63:
            raise ValueError("string too long")
        self.toasts.append((title, message))


class Stop(Exception):
    pass


def run_loop(monkeypatch, poll, polls, icon=None):
    """Run the real loop until it has slept `polls` times."""
    slept = []

    def sleep(seconds):
        slept.append(seconds)
        if len(slept) == polls:
            raise Stop
    monkeypatch.setattr(ti.time, "sleep", sleep)
    icon = icon or WindowsLikeIcon()
    with pytest.raises(Stop):
        ti.Indicator("t", poll, poll_seconds=5)._loop(icon)
    return icon


def test_300_character_tooltip_and_toast_do_not_stop_the_loop(monkeypatch):
    icon = run_loop(monkeypatch, lambda: ti.State(tooltip="x" * 300, notify=("t" * 300, "m" * 300)), 3)
    assert len(icon.titles) == 3
    assert icon.title == "x" * 124 + "..."
    assert len(icon.toasts) == 1


def test_clip_counts_utf16_units():
    assert ti.clip("a" * 127, 127) == "a" * 127
    for text in ("\U0001F600" * 100, "a" + "\U0001F600" * 100):
        assert len(ti.clip(text, 127).encode("utf-16-le")) // 2 <= 127


def test_display_error_is_shown_and_the_loop_goes_on(monkeypatch):
    class Flaky(WindowsLikeIcon):
        fails = 1

        def update_menu(self):
            if self.fails:
                self.fails -= 1
                raise OSError("shell restarted")
    icon = run_loop(monkeypatch, lambda: ti.State(tooltip="fine"), 2, Flaky())
    assert icon.titles == ["fine", "t - display error: shell restarted", "fine"]


def test_first_poll_delivers_its_toast(monkeypatch):
    icon = run_loop(monkeypatch, lambda: ti.State(notify=("a", "b")), 1)
    assert icon.toasts == [("a", "b")]
