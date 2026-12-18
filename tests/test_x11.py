"""End-to-end tests against a real X server: xclip round trips and XFixes
events.

These write to the clipboard, so they only run when CLIPSTASH_TEST_DISPLAY
names a throwaway display, never your desktop's. For example:

    Xvfb :99 &
    CLIPSTASH_TEST_DISPLAY=:99 pytest tests/test_x11.py
"""

import os
import shutil

import pytest

TEST_DISPLAY = os.environ.get("CLIPSTASH_TEST_DISPLAY")

pytestmark = [
    pytest.mark.x11,
    pytest.mark.skipif(not TEST_DISPLAY, reason="set CLIPSTASH_TEST_DISPLAY to a throwaway X display"),
    pytest.mark.skipif(not shutil.which("xclip"), reason="xclip not installed"),
]


@pytest.fixture(autouse=True)
def on_test_display(monkeypatch):
    monkeypatch.setenv("DISPLAY", TEST_DISPLAY or "")


def test_text_round_trip(store):
    store.write_clipboard("héllo from the tests")
    assert store.read_clipboard() == ("text", "héllo from the tests")


def test_image_round_trip(store, png, tmp_path):
    data = png(32, 16)
    path = tmp_path / "in.png"
    path.write_bytes(data)
    store.write_image(path)
    assert store.read_clipboard() == ("image", data)


def test_xfixes_reports_each_copy(store):
    watcher = store.XFixesWatcher(TEST_DISPLAY)
    try:
        watcher.wait(0.2)  # drain anything from earlier tests
        store.write_clipboard("first")
        assert watcher.wait(3.0) is True
        assert watcher.wait(0.2) is False  # nothing new
        store.write_clipboard("first")      # the same text again still counts
        assert watcher.wait(3.0) is True
    finally:
        watcher.close()


def test_copy_entry_puts_history_back_on_the_clipboard(store, db):
    store.save(db, "from history")
    store.copy_entry(db, store.recent(db)[0][0])
    assert store.read_clipboard() == ("text", "from history")
