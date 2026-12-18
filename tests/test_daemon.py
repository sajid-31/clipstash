"""The daemon loop, with a fake watcher and a fake clipboard reader."""

import os
import signal

import pytest


class FakeWatcher:
    """Reports `changes` wake-ups, then asks the daemon to stop with SIGTERM,
    the same way systemd does."""

    def __init__(self, changes, event_driven=True):
        self.changes = changes
        self.event_driven = event_driven
        self.closed = False

    def wait(self, timeout):
        if self.changes:
            self.changes -= 1
            return True
        os.kill(os.getpid(), signal.SIGTERM)
        return False

    def close(self):
        self.closed = True


def run(store, items, event_driven, monkeypatch):
    """Run the daemon over a list of clipboard reads; return what it saved."""
    saved = []
    monkeypatch.setattr(store, "save_item", lambda db, item: saved.append(item))
    reads = iter(items)
    # One read at startup plus one per change.
    watcher = FakeWatcher(len(items) - 1, event_driven)
    store.run_daemon(reader=lambda: next(reads), watcher=watcher)
    assert watcher.closed
    return saved


def test_event_mode_saves_every_copy_including_repeats(store, monkeypatch):
    items = [("text", "a"), ("text", "a"), ("text", "b")]
    assert run(store, items, True, monkeypatch) == items


def test_poll_mode_skips_unchanged_clipboard(store, monkeypatch):
    items = [("text", "a"), ("text", "a"), ("text", "b"), ("text", "b")]
    assert run(store, items, False, monkeypatch) == [("text", "a"), ("text", "b")]


def test_nothing_saved_for_skipped_reads(store, monkeypatch):
    assert run(store, [None, ("text", "x"), None], True, monkeypatch) == [("text", "x")]


def test_images_go_through_the_same_loop(store, monkeypatch, png):
    item = ("image", png(4, 4))
    assert run(store, [item, item], False, monkeypatch) == [item]


def test_saves_end_up_in_the_database(store, png):
    reads = iter([("text", "hello"), ("image", png(4, 4))])
    store.run_daemon(reader=lambda: next(reads), watcher=FakeWatcher(1))
    db = store.connect()
    assert [row[1] for row in store.recent(db)] == ["image", "text"]
    db.close()


def test_signal_handlers_are_restored(store):
    before = signal.getsignal(signal.SIGTERM)
    store.run_daemon(reader=lambda: None, watcher=FakeWatcher(0))
    assert signal.getsignal(signal.SIGTERM) is before


def test_falls_back_to_polling_without_xfixes(store, monkeypatch, capsys):
    def broken(*args, **kwargs):
        raise OSError("no display")

    monkeypatch.setattr(store, "XFixesWatcher", broken)
    watcher = store.make_watcher()
    assert not watcher.event_driven
    assert "polling instead" in capsys.readouterr().out


def test_poll_watcher_always_reports_a_possible_change(store):
    assert store.PollWatcher(interval=0.01).wait(1.0) is True


@pytest.mark.parametrize("display", [":12345"])
def test_xfixes_watcher_needs_a_display(store, display):
    with pytest.raises(OSError):
        store.XFixesWatcher(display)
