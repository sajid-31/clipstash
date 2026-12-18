"""The GTK picker, built in memory (never shown on screen).

Skipped when GTK 4 / libadwaita aren't installed or there's no display.
"""

import pytest

gi = pytest.importorskip("gi")
try:
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gdk, Gtk
except (ValueError, ImportError):
    pytest.skip("GTK 4 / libadwaita not installed", allow_module_level=True)

from clipstash import picker  # noqa: E402

if not Gtk.init_check():
    pytest.skip("no display for GTK", allow_module_level=True)
Adw.init()

SHIFT, ALT = Gdk.ModifierType.SHIFT_MASK, Gdk.ModifierType.ALT_MASK


@pytest.fixture
def window(store, db, copied):
    for i, text in enumerate(["alpha", "beta <b>&", "gamma", "delta"]):
        store.save(db, text, now=i + 1)
    win = picker.PickerWindow(None, store)
    yield win
    win.db.close()


def rows(win):
    return [win.listbox.get_row_at_index(i) for i in range(win.count_rows())]


def selected(win):
    return win.listbox.get_selected_row().content


def press(win, key, mods=0):
    return win.on_key(None, key, 0, mods)


def type_search(win, text):
    win.search.set_text(text)
    win.refresh()  # search-changed is debounced; refresh right away


# ------------------------------------------------------------ pure helpers

def test_first_lines_keeps_relative_indentation():
    assert picker.first_lines("\n    def f():\n        return 1\n    f()") == "def f():\n    return 1"


def test_highlight_escapes_markup_and_marks_matches():
    markup = picker.highlight("a <b> & B", "b")
    assert markup.count("<span") == 2
    assert "&lt;" in markup and "&amp;" in markup
    assert picker.highlight("<x>", None) == "&lt;x&gt;"


# ---------------------------------------------------------------- window

def test_shows_newest_first_with_quick_keys(window):
    assert [r.content for r in rows(window)] == ["delta", "gamma", "beta <b>&", "alpha"]
    assert selected(window) == "delta"
    hints = [r.get_child().get_last_child().get_label() for r in rows(window)]
    assert hints == ["Alt+1", "Alt+2", "Alt+3", "Alt+4"]


def test_arrow_keys_move_and_stop_at_the_ends(window):
    press(window, Gdk.KEY_Down)
    assert selected(window) == "gamma"
    for _ in range(10):
        press(window, Gdk.KEY_Down)
    assert selected(window) == "alpha"
    for _ in range(10):
        press(window, Gdk.KEY_Up)
    assert selected(window) == "delta"


def test_typing_is_left_to_the_search_box(window):
    assert press(window, Gdk.KEY_a) is False
    assert press(window, Gdk.KEY_Delete) is False  # plain Delete edits the search


def test_search_filters_and_highlights(window):
    type_search(window, "B")
    (row,) = rows(window)
    assert row.content == "beta <b>&"
    label = row.get_child().get_first_child().get_first_child()
    assert label.get_label().count("<span") == 2


def test_empty_states(window, store):
    type_search(window, "zzz")
    assert window.stack.get_visible_child_name() == "empty"
    assert window.empty.get_title() == "No matches"
    store.remove(window.db, [r[0] for r in store.recent(window.db, 100)])
    type_search(window, "")
    assert window.empty.get_title() == "History is empty"


def test_enter_copies_selected(window, copied):
    press(window, Gdk.KEY_Down)
    press(window, Gdk.KEY_Return)
    assert copied == [("text", "gamma")]


def test_alt_number_copies_that_row(window, copied):
    press(window, Gdk.KEY_3, ALT)
    assert copied == [("text", "beta <b>&")]
    press(window, Gdk.KEY_9, ALT)  # no ninth row: nothing happens
    assert len(copied) == 1


def test_shift_delete_removes_and_keeps_position(window, store):
    press(window, Gdk.KEY_Down)  # gamma
    press(window, Gdk.KEY_Delete, SHIFT)
    assert [r.content for r in rows(window)] == ["delta", "beta <b>&", "alpha"]
    assert selected(window) == "beta <b>&"


# ------------------------------------------------------------ thumbnails

@pytest.mark.parametrize("size, shown", [
    ((1920, 1080), (284, 160)),  # wide: limited by height
    ((800, 2000), (64, 160)),    # tall: keeps its shape
    ((40, 30), (40, 30)),        # small: never enlarged
])
def test_thumbnail_sizes(store, db, png, size, shown):
    store.save_image(db, png(*size))
    win = picker.PickerWindow(None, store)
    thumb = rows(win)[0].get_child().get_first_child().get_first_child()
    measured = (thumb.measure(Gtk.Orientation.HORIZONTAL, -1)[1],
                thumb.measure(Gtk.Orientation.VERTICAL, -1)[1])
    assert measured == shown
    win.db.close()


def test_missing_image_file_shows_placeholder(store, db, png):
    store.save_image(db, png(10, 10))
    store.image_path(store.recent(db)[0][3]).unlink()
    win = picker.PickerWindow(None, store)
    preview = rows(win)[0].get_child().get_first_child().get_first_child()
    assert isinstance(preview, Gtk.Image)
    win.db.close()
