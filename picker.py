#!/usr/bin/env python3
"""GTK4 popup picker for clipstash.

Type to filter, Up/Down to move, Enter to copy, Esc to close,
Shift+Delete to remove an entry from history.

Run through `clipstash pick` (or `python3 picker.py`). The picker only
copies the entry: Wayland doesn't let apps send keystrokes to other
windows, so you paste with Ctrl+V yourself.
"""

import sys
import textwrap

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, Gtk, Pango  # noqa: E402

APP_ID = "dev.clipstash.Picker"
LIMIT = 200  # rows shown at once; search covers the whole history


def first_lines(text, n=2):
    """The first n non-blank lines of text, for the row title."""
    lines = [line.rstrip() for line in textwrap.dedent(text).splitlines() if line.strip()]
    return "\n".join(lines[:n])


class EntryRow(Gtk.ListBoxRow):
    """One history entry: a two-line preview plus a small details line."""

    def __init__(self, store, entry_id, content, ts):
        super().__init__()
        self.entry_id = entry_id
        self.content = content

        title = Gtk.Label(
            label=first_lines(content),
            xalign=0,
            wrap=True,
            wrap_mode=Pango.WrapMode.WORD_CHAR,
            lines=2,
            ellipsize=Pango.EllipsizeMode.END,
            max_width_chars=70,
        )
        n_lines = content.count("\n") + 1
        details = f"{store.ago(ts)} ago · {len(content)} chars"
        if n_lines > 1:
            details += f" · {n_lines} lines"
        meta = Gtk.Label(label=details, xalign=0)
        meta.add_css_class("caption")
        meta.add_css_class("dim-label")

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3,
                      margin_top=6, margin_bottom=6, margin_start=6, margin_end=6)
        box.append(title)
        box.append(meta)
        self.set_child(box)


class PickerWindow(Adw.ApplicationWindow):
    def __init__(self, app, store):
        super().__init__(application=app, title="Clipboard history",
                         default_width=620, default_height=520)
        self.store = store
        self.db = store.connect()
        self._was_active = False

        # Search box in the header bar. key-capture means typing anywhere
        # in the window goes into the search box.
        self.search = Gtk.SearchEntry(placeholder_text="Search clipboard history",
                                      hexpand=True)
        self.search.set_key_capture_widget(self)
        self.search.connect("search-changed", lambda *_: self.refresh())
        header = Adw.HeaderBar()
        header.set_title_widget(self.search)

        # The list of entries, inside a scroller.
        self.listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.BROWSE)
        self.listbox.add_css_class("navigation-sidebar")
        self.listbox.connect("row-activated", lambda _lb, row: self.pick(row))
        self.scroller = Gtk.ScrolledWindow(vexpand=True, child=self.listbox,
                                           hscrollbar_policy=Gtk.PolicyType.NEVER)

        # Shown instead of the list when there's nothing to show.
        self.empty = Adw.StatusPage(icon_name="edit-paste-symbolic")
        self.stack = Gtk.Stack()
        self.stack.add_named(self.scroller, "list")
        self.stack.add_named(self.empty, "empty")

        view = Adw.ToolbarView()
        view.add_top_bar(header)
        view.set_content(self.stack)
        self.set_content(view)

        # CAPTURE phase: the window sees keys before the search box does,
        # so arrows/Enter/Esc work while you're typing.
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self.on_key)
        self.add_controller(keys)

        self.connect("notify::is-active", self.on_active_changed)
        self.connect("close-request", lambda *_: self.db.close())
        self.refresh()

    # ----------------------------------------------------------------- data

    def refresh(self):
        query = self.search.get_text().strip() or None
        rows = self.store.recent(self.db, LIMIT, query)
        self.listbox.remove_all()
        for entry_id, content, ts in rows:
            self.listbox.append(EntryRow(self.store, entry_id, content, ts))

        if rows:
            self.stack.set_visible_child_name("list")
            self.select(0)
        else:
            self.empty.set_title("No matches" if query else "History is empty")
            self.empty.set_description(
                None if query else "Copy something and it will show up here.")
            self.stack.set_visible_child_name("empty")

    def pick(self, row):
        self.store.write_clipboard(row.content)
        self.store.save(self.db, row.content)  # bump to top
        self.close()

    def delete_selected(self):
        row = self.listbox.get_selected_row()
        if row is None:
            return
        index = row.get_index()
        self.db.execute("DELETE FROM entries WHERE id = ?", (row.entry_id,))
        self.db.commit()
        self.refresh()
        self.select(index)  # keep the selection near where it was

    # ------------------------------------------------------------ selection

    def select(self, index):
        count = self.count_rows()
        if count == 0:
            return
        index = max(0, min(index, count - 1))
        row = self.listbox.get_row_at_index(index)
        self.listbox.select_row(row)
        self.scroll_to(row)

    def count_rows(self):
        count = 0
        while self.listbox.get_row_at_index(count) is not None:
            count += 1
        return count

    def scroll_to(self, row):
        # GtkListBox has no scroll_to(), so move the scrollbar ourselves.
        ok, rect = row.compute_bounds(self.listbox)
        if not ok:
            return  # not laid out yet (window still opening)
        adj = self.scroller.get_vadjustment()
        top, bottom = rect.get_y(), rect.get_y() + rect.get_height()
        if top < adj.get_value():
            adj.set_value(top)
        elif bottom > adj.get_value() + adj.get_page_size():
            adj.set_value(bottom - adj.get_page_size())

    # --------------------------------------------------------------- events

    def on_key(self, _controller, keyval, _keycode, state):
        row = self.listbox.get_selected_row()
        index = row.get_index() if row else -1

        if keyval == Gdk.KEY_Escape:
            self.close()
        elif keyval in (Gdk.KEY_Down, Gdk.KEY_KP_Down):
            self.select(index + 1)
        elif keyval in (Gdk.KEY_Up, Gdk.KEY_KP_Up):
            self.select(index - 1)
        elif keyval in (Gdk.KEY_Page_Down, Gdk.KEY_KP_Page_Down):
            self.select(index + 8)
        elif keyval in (Gdk.KEY_Page_Up, Gdk.KEY_KP_Page_Up):
            self.select(index - 8)
        elif keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            if row is not None:
                self.pick(row)
        elif keyval == Gdk.KEY_Delete and state & Gdk.ModifierType.SHIFT_MASK:
            self.delete_selected()
        else:
            return False  # not ours: let the search box handle it
        return True  # handled: stop the key here

    def on_active_changed(self, *_):
        # Close when you click away, like a launcher. The window starts
        # inactive, so only close after it has been active once.
        if self.is_active():
            self._was_active = True
        elif self._was_active:
            self.close()


class PickerApp(Adw.Application):
    def __init__(self, store):
        super().__init__(application_id=APP_ID,
                         flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.store = store

    def do_activate(self):
        # GApplication is single-instance: running `clipstash pick` again
        # while the picker is open lands here in the running copy.
        # Treat that as a toggle so the hotkey also closes it.
        window = self.get_active_window()
        if window is not None:
            window.close()
        else:
            PickerWindow(self, self.store).present()


def run(store):
    # Pass only the program name: the `pick` argument was for clipstash,
    # and GApplication would complain about it.
    return PickerApp(store).run([sys.argv[0]])


if __name__ == "__main__":
    import clipstash

    sys.exit(run(clipstash))
