#!/usr/bin/env python3
"""GTK4 popup picker for clipstash.

Type to filter, Up/Down to move, Enter to copy, Alt+1..9 to copy one of the
first nine rows, Shift+Delete to remove, Esc to close.

Run through `clipstash pick` (or `python3 picker.py`). The picker only
copies the entry: Wayland doesn't let apps send keystrokes to other
windows, so you paste with Ctrl+V yourself.
"""

import re
import sys
import textwrap

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Adw, Gdk, GdkPixbuf, Gio, GLib, Gtk, Pango  # noqa: E402

APP_ID = "dev.clipstash.Picker"
LIMIT = 200  # rows shown at once; search covers the whole history
THUMB_W, THUMB_H = 320, 160  # largest thumbnail on screen, in logical pixels
QUICK_KEYS = 9  # Alt+1 .. Alt+9
HINTS = "Enter copy · Alt+1–9 quick copy · Shift+Del delete · Esc close"


def first_lines(text, n=2):
    """The first n non-blank lines of text, for the row title."""
    lines = [line.rstrip() for line in textwrap.dedent(text).splitlines() if line.strip()]
    return "\n".join(lines[:n])


def highlight(text, query):
    """Pango markup for text with every match of query highlighted.

    Everything else is escaped, so copied text containing <, > or & can't
    break the markup."""
    if not query:
        return GLib.markup_escape_text(text)
    parts, pos = [], 0
    for m in re.finditer(re.escape(query), text, re.IGNORECASE):
        parts.append(GLib.markup_escape_text(text[pos:m.start()]))
        parts.append('<span weight="bold" background="#f6d32d" bgalpha="40%">'
                     f"{GLib.markup_escape_text(m.group())}</span>")
        pos = m.end()
    parts.append(GLib.markup_escape_text(text[pos:]))
    return "".join(parts)


def load_thumbnail(store, digest):
    """A small texture for an image entry, made once and cached on disk.

    Thumbnails are 2x the on-screen size so they stay sharp on HiDPI
    screens. Returns None if the image file is missing or unreadable."""
    thumb = store.thumb_path(digest)
    try:
        if not thumb.exists():
            src = store.image_path(digest)
            if not src.exists():
                return None
            _fmt, w, h = GdkPixbuf.Pixbuf.get_file_info(str(src))
            scale = min(1.0, 2 * THUMB_W / w, 2 * THUMB_H / h)  # never upscale
            pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(
                str(src), max(1, round(w * scale)), max(1, round(h * scale)), False)
            pixbuf.savev(str(thumb), "png", [], [])
        return Gdk.Texture.new_from_filename(str(thumb))
    except GLib.Error:
        return None


def caption(text):
    label = Gtk.Label(label=text, xalign=0)
    label.add_css_class("caption")
    label.add_css_class("dim-label")
    return label


class Thumbnail(Gtk.Picture):
    """A picture with a fixed on-screen size: fits THUMB_W x THUMB_H,
    keeps its aspect ratio, and never shows a small image larger than it is."""

    def __init__(self, texture):
        super().__init__(paintable=texture, content_fit=Gtk.ContentFit.CONTAIN,
                         halign=Gtk.Align.START)
        self.add_css_class("card")  # rounded corners + subtle border
        tw, th = texture.get_width(), texture.get_height()
        scale = min(THUMB_W / tw, THUMB_H / th, 1.0)
        self.size = (max(1, round(tw * scale)), max(1, round(th * scale)))

    def do_measure(self, orientation, for_size):
        # GTK asks each widget "how big do you want to be?" through measure().
        # Answer with our fixed size for both minimum and natural, so the
        # layout can't squash it or stretch it.
        n = self.size[0] if orientation == Gtk.Orientation.HORIZONTAL else self.size[1]
        return n, n, -1, -1


class EntryRow(Gtk.ListBoxRow):
    """One history entry: preview and details on the left, quick-copy
    hint on the right."""

    def __init__(self, store, row, thumbnails, query=None, quick_key=None):
        super().__init__()
        self.entry_id, self.kind, self.content, digest, ts = row
        when = f"{store.ago(ts)} ago"

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, hexpand=True)
        if self.kind == "image":
            body.append(self.image_preview(store, digest, thumbnails))
            # content is the stored label, e.g. "[image] 1920×1080 · 245.0 KB"
            body.append(caption(f"{self.content.removeprefix('[image] ')} · {when}"))
        else:
            body.append(Gtk.Label(
                label=highlight(first_lines(self.content), query),
                use_markup=True,
                xalign=0,
                wrap=True,
                wrap_mode=Pango.WrapMode.WORD_CHAR,
                lines=2,
                ellipsize=Pango.EllipsizeMode.END,
                max_width_chars=70,
            ))
            n_lines = self.content.count("\n") + 1
            details = f"{when} · {len(self.content)} chars"
            if n_lines > 1:
                details += f" · {n_lines} lines"
            body.append(caption(details))

        box = Gtk.Box(spacing=8, margin_top=6, margin_bottom=6, margin_start=6, margin_end=6)
        box.append(body)
        if quick_key is not None:
            hint = caption(f"Alt+{quick_key}")
            hint.set_valign(Gtk.Align.START)
            box.append(hint)
        self.set_child(box)

    @staticmethod
    def image_preview(store, digest, thumbnails):
        # thumbnails is the window's cache, so typing in the search box
        # doesn't reload every image from disk.
        if digest not in thumbnails:
            thumbnails[digest] = load_thumbnail(store, digest)
        texture = thumbnails[digest]
        if texture is None:
            return Gtk.Image(icon_name="image-missing-symbolic", pixel_size=48,
                             halign=Gtk.Align.START)
        return Thumbnail(texture)


class PickerWindow(Adw.ApplicationWindow):
    def __init__(self, app, store):
        super().__init__(application=app, title="Clipboard history",
                         default_width=620, default_height=560)
        self.store = store
        self.db = store.connect()
        self._was_active = False
        self.thumbnails = {}  # hash -> texture, for this window's lifetime

        # Search box in the header bar. key-capture means typing anywhere
        # in the window goes into the search box.
        self.search = Gtk.SearchEntry(placeholder_text="Search clipboard history",
                                      hexpand=True)
        self.search.set_key_capture_widget(self)
        self.search.connect("search-changed", lambda *_: self.refresh())
        header = Adw.HeaderBar(decoration_layout=":close")  # no minimize/maximize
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

        footer = caption(HINTS)
        footer.set_halign(Gtk.Align.CENTER)
        footer.set_margin_top(6)
        footer.set_margin_bottom(6)
        footer.set_ellipsize(Pango.EllipsizeMode.END)

        view = Adw.ToolbarView()
        view.add_top_bar(header)
        view.set_content(self.stack)
        view.add_bottom_bar(footer)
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
        for i, row in enumerate(rows):
            quick = i + 1 if i < QUICK_KEYS else None
            self.listbox.append(EntryRow(self.store, row, self.thumbnails, query, quick))

        if rows:
            self.stack.set_visible_child_name("list")
            self.select(0)
        else:
            self.empty.set_title("No matches" if query else "History is empty")
            self.empty.set_description(
                None if query else "Copy something and it will show up here.")
            self.stack.set_visible_child_name("empty")

    def pick(self, row):
        self.store.copy_entry(self.db, row.entry_id)  # copies and bumps to top
        self.close()

    def delete_selected(self):
        row = self.listbox.get_selected_row()
        if row is None:
            return
        index = row.get_index()
        self.store.remove(self.db, [row.entry_id])  # also deletes image files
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
        alt = state & Gdk.ModifierType.ALT_MASK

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
        elif alt and Gdk.KEY_1 <= keyval <= Gdk.KEY_9:
            target = self.listbox.get_row_at_index(keyval - Gdk.KEY_1)
            if target is not None:
                self.pick(target)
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
