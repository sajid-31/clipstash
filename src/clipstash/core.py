"""clipstash core: clipboard access, storage, the daemon and the CLI.

Watches the clipboard via X11 (works on GNOME Wayland through Xwayland's
clipboard bridge), stores text and images in SQLite, and lets you list,
search and re-copy them.

Usage:
    clipstash daemon            run the watcher (foreground)
    clipstash list [-n N]       show recent entries
    clipstash search QUERY      search history (case-insensitive)
    clipstash copy ID           put entry ID back on the clipboard
    clipstash delete ID         remove one entry
    clipstash clear             wipe all history
    clipstash pick              open the GTK popup picker
"""

import argparse
import ctypes
import hashlib
import os
import select
import signal
import sqlite3
import struct
import subprocess
import sys
import time
from pathlib import Path

from . import __version__

POLL_INTERVAL = 0.5          # seconds between checks when XFixes is unavailable
MAX_ENTRIES = 1000           # oldest entries beyond this are pruned
MAX_BYTES = 1_000_000        # skip huge text
MAX_IMAGE_BYTES = 25_000_000 # skip huge images
# Password managers (KeePassXC, KDE, etc.) set this target to say "don't store me".
SENSITIVE_TARGETS = {"x-kde-passwordManagerHint"}
TEXT_TARGETS = {"UTF8_STRING", "STRING", "TEXT", "text/plain", "text/plain;charset=utf-8"}
IMAGE_TARGET = "image/png"

DATA_DIR = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "clipstash"
DB_PATH = Path(os.environ.get("CLIPSTASH_DB", DATA_DIR / "history.db"))
IMAGES_DIR = DB_PATH.parent / "images"  # next to the DB, so tests stay isolated


# --------------------------------------------------------------------------- #
# Clipboard access (xclip)
# --------------------------------------------------------------------------- #

def _xclip(*args, input_bytes=None, timeout=1.0):
    env = {**os.environ, "DISPLAY": os.environ.get("DISPLAY", ":0")}
    return subprocess.run(
        ["xclip", "-selection", "clipboard", *args],
        input=input_bytes,
        capture_output=input_bytes is None,
        stdout=subprocess.DEVNULL if input_bytes is not None else None,
        stderr=subprocess.DEVNULL if input_bytes is not None else None,
        timeout=timeout,
        env=env,
    )


def read_clipboard():
    """Return ("text", str) or ("image", png_bytes), or None to skip.

    Text wins when both are offered (e.g. LibreOffice cells come with a
    picture of the cells too)."""
    try:
        targets = _xclip("-o", "-t", "TARGETS")
        if targets.returncode != 0:
            return None
        names = set(targets.stdout.decode(errors="replace").split())
        if names & SENSITIVE_TARGETS:
            return None

        if names & TEXT_TARGETS:
            out = _xclip("-o", "-t", "UTF8_STRING" if "UTF8_STRING" in names else "STRING")
            if out.returncode != 0 or not out.stdout or len(out.stdout) > MAX_BYTES:
                return None
            text = out.stdout.decode("utf-8", errors="replace")
            return ("text", text) if text.strip() else None

        if IMAGE_TARGET in names:
            out = _xclip("-o", "-t", IMAGE_TARGET, timeout=5.0)
            data = out.stdout
            if out.returncode != 0 or not data or len(data) > MAX_IMAGE_BYTES:
                return None
            return ("image", data) if png_size(data) else None
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return None
    return None  # files, rich formats only, etc.


def write_clipboard(text):
    # xclip forks into the background to keep serving the selection.
    _xclip("-i", input_bytes=text.encode("utf-8"), timeout=2.0)


def write_image(path):
    _xclip("-t", IMAGE_TARGET, "-i", input_bytes=Path(path).read_bytes(), timeout=5.0)


# --------------------------------------------------------------------------- #
# Change notification
# --------------------------------------------------------------------------- #

class XFixesWatcher:
    """Wakes up when the X CLIPBOARD owner changes, instead of polling.

    Talks to libX11/libXfixes directly through ctypes. Every copy, including
    copying the same thing again, makes a new owner, so we get an event."""

    event_driven = True

    def __init__(self, display=None):
        x11 = ctypes.CDLL("libX11.so.6")
        xfixes = ctypes.CDLL("libXfixes.so.3")
        vp, ul, ci = ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int
        x11.XOpenDisplay.restype = vp
        x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        x11.XInternAtom.restype = ul
        x11.XInternAtom.argtypes = [vp, ctypes.c_char_p, ci]
        x11.XDefaultRootWindow.restype = ul
        x11.XDefaultRootWindow.argtypes = [vp]
        for name in ("XConnectionNumber", "XPending", "XFlush", "XCloseDisplay"):
            getattr(x11, name).argtypes = [vp]
        x11.XNextEvent.argtypes = [vp, vp]
        xfixes.XFixesQueryExtension.argtypes = [vp, ctypes.POINTER(ci), ctypes.POINTER(ci)]
        xfixes.XFixesSelectSelectionInput.argtypes = [vp, ul, ul, ul]

        display = display or os.environ.get("DISPLAY", ":0")
        self.dpy = x11.XOpenDisplay(display.encode())
        if not self.dpy:
            raise OSError(f"cannot open X display {display}")
        event_base, error_base = ci(), ci()
        if not xfixes.XFixesQueryExtension(self.dpy, ctypes.byref(event_base),
                                           ctypes.byref(error_base)):
            x11.XCloseDisplay(self.dpy)
            raise OSError("X server has no XFixes extension")

        clipboard = x11.XInternAtom(self.dpy, b"CLIPBOARD", 0)
        # 0b111 = owner changed | owner window destroyed | owner client closed
        xfixes.XFixesSelectSelectionInput(self.dpy, x11.XDefaultRootWindow(self.dpy),
                                          clipboard, 0b111)
        x11.XFlush(self.dpy)
        self.x11 = x11
        self.notify_type = event_base.value  # XFixesSelectionNotify
        self.fd = x11.XConnectionNumber(self.dpy)
        self.event = ctypes.create_string_buffer(192)  # sizeof(XEvent)

    def wait(self, timeout):
        """Block up to timeout seconds; True if the clipboard changed."""
        select.select([self.fd], [], [], timeout)
        changed = False
        while self.x11.XPending(self.dpy):  # drain bursts into one change
            self.x11.XNextEvent(self.dpy, self.event)
            if ctypes.c_int.from_buffer(self.event).value == self.notify_type:
                changed = True
        return changed

    def close(self):
        self.x11.XCloseDisplay(self.dpy)


class PollWatcher:
    """Fallback: report a possible change every interval seconds."""

    event_driven = False

    def __init__(self, interval=POLL_INTERVAL):
        self.interval = interval

    def wait(self, timeout):
        time.sleep(min(self.interval, timeout))
        return True

    def close(self):
        pass


def make_watcher():
    try:
        return XFixesWatcher()
    except OSError as e:  # also covers missing libraries
        print(f"clipstash: XFixes unavailable ({e}); polling instead", flush=True)
        return PollWatcher()


# --------------------------------------------------------------------------- #
# Storage
# --------------------------------------------------------------------------- #

def connect(path=None):
    # Look DB_PATH up at call time (not as a default argument) so tests can
    # point it somewhere temporary.
    path = path or DB_PATH
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.execute("PRAGMA journal_mode=WAL")  # daemon writes while CLI reads
    db.execute(
        """CREATE TABLE IF NOT EXISTS entries (
               id        INTEGER PRIMARY KEY,
               content   TEXT NOT NULL,
               hash      TEXT NOT NULL UNIQUE,
               created   REAL NOT NULL,
               last_used REAL NOT NULL,
               kind      TEXT NOT NULL DEFAULT 'text'
           )"""
    )
    # Migrations: add columns that older databases don't have yet.
    columns = {row[1] for row in db.execute("PRAGMA table_info(entries)")}
    for name, definition in MIGRATIONS:
        if name not in columns:
            db.execute(f"ALTER TABLE entries ADD COLUMN {name} {definition}")
    db.execute("CREATE INDEX IF NOT EXISTS idx_last_used ON entries(last_used)")
    db.commit()
    return db


# (column, definition) added over time. Append new ones; never edit old ones.
MIGRATIONS = [
    ("kind", "TEXT NOT NULL DEFAULT 'text'"),    # image support
]


def png_size(data):
    """(width, height) from a PNG header, or None if it isn't a PNG."""
    if data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        return None
    return struct.unpack(">II", data[16:24])


def image_path(digest):
    return IMAGES_DIR / f"{digest}.png"


def thumb_path(digest):
    return IMAGES_DIR / f"{digest}.thumb.png"


def human_size(n):
    for unit in ("B", "KB", "MB"):
        if n < 1024 or unit == "MB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def _upsert(db, kind, content, digest, now):
    db.execute(
        """INSERT INTO entries (content, hash, created, last_used, kind)
           VALUES (?, ?, ?, ?, ?)
           ON CONFLICT(hash) DO UPDATE SET last_used = excluded.last_used""",
        (content, digest, now, now, kind),
    )
    old = [r[0] for r in db.execute(
        "SELECT id FROM entries ORDER BY last_used DESC LIMIT -1 OFFSET ?", (MAX_ENTRIES,))]
    remove(db, old)  # also commits


def save(db, text, now=None):
    """Insert text, or bump it to the top if it already exists."""
    _upsert(db, "text", text, hashlib.sha256(text.encode()).hexdigest(), now or time.time())


def save_image(db, data, now=None):
    """Store PNG bytes as a file plus a DB row labelled for list/search."""
    digest = hashlib.sha256(data).hexdigest()
    path = image_path(digest)
    if not path.exists():
        IMAGES_DIR.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, path)  # atomic: never a half-written image
    w, h = png_size(data)
    _upsert(db, "image", f"[image] {w}×{h} · {human_size(len(data))}", digest,
            now or time.time())


def save_item(db, item):
    kind, payload = item
    (save_image if kind == "image" else save)(db, payload)


def remove(db, ids):
    """Delete entries by id, including image and thumbnail files."""
    if ids:
        marks = ",".join("?" * len(ids))
        for (digest,) in db.execute(
                f"SELECT hash FROM entries WHERE kind = 'image' AND id IN ({marks})", ids):
            image_path(digest).unlink(missing_ok=True)
            thumb_path(digest).unlink(missing_ok=True)
        db.execute(f"DELETE FROM entries WHERE id IN ({marks})", ids)
    db.commit()


def touch(db, entry_id):
    db.execute("UPDATE entries SET last_used = ? WHERE id = ?", (time.time(), entry_id))
    db.commit()


def recent(db, limit=20, query=None):
    """Rows of (id, kind, content, hash, last_used), newest first."""
    sql, params = "SELECT id, kind, content, hash, last_used FROM entries", []
    if query:
        sql += " WHERE content LIKE ? ESCAPE '\\'"
        escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        params.append(f"%{escaped}%")
    sql += " ORDER BY last_used DESC LIMIT ?"
    params.append(limit)
    return db.execute(sql, params).fetchall()


def get(db, entry_id):
    """(kind, content, hash) for one entry, or None."""
    return db.execute("SELECT kind, content, hash FROM entries WHERE id = ?",
                      (entry_id,)).fetchone()


def copy_entry(db, entry_id):
    """Put an entry back on the clipboard and bump it. False if missing."""
    row = get(db, entry_id)
    if row is None:
        return False
    kind, content, digest = row
    if kind == "image":
        if not image_path(digest).exists():
            return False
        write_image(image_path(digest))
    else:
        write_clipboard(content)
    touch(db, entry_id)
    return True


# --------------------------------------------------------------------------- #
# Daemon
# --------------------------------------------------------------------------- #

def run_daemon(reader=read_clipboard, watcher=None):
    db = connect()
    watcher = watcher or make_watcher()
    running = True

    def stop(*_):
        nonlocal running
        running = False

    previous = {sig: signal.signal(sig, stop) for sig in (signal.SIGTERM, signal.SIGINT)}

    mode = "events" if watcher.event_driven else "polling"
    print(f"clipstash: watching clipboard ({mode}) -> {DB_PATH}", flush=True)
    last = None
    changed = True  # read once at startup
    while running:
        if changed:
            item = reader()
            # With events every copy is real, so a repeat bumps the entry.
            # When polling we can't tell a repeat from "nothing happened".
            if item is not None and (watcher.event_driven or item != last):
                save_item(db, item)
                last = item
        changed = watcher.wait(1.0)  # short timeout so SIGTERM is noticed
    watcher.close()
    db.close()
    for sig, handler in previous.items():
        signal.signal(sig, handler)  # put back whatever was there before
    print("clipstash: stopped", flush=True)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def preview(text, width=70):
    one_line = " ".join(text.split())
    return one_line if len(one_line) <= width else one_line[: width - 1] + "…"


def ago(ts):
    s = int(time.time() - ts)
    for unit, n in (("d", 86400), ("h", 3600), ("m", 60)):
        if s >= n:
            return f"{s // n}{unit}"
    return f"{s}s"


def print_rows(rows):
    if not rows:
        print("(no entries)")
    for entry_id, _kind, content, _hash, ts in rows:
        print(f"{entry_id:>5}  {ago(ts):>4}  {preview(content)}")


def main(argv=None):
    p = argparse.ArgumentParser(prog="clipstash", description="Clipboard history.")
    p.add_argument("--version", action="version", version=f"clipstash {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("daemon", help="run the clipboard watcher")
    lp = sub.add_parser("list", help="show recent entries")
    lp.add_argument("-n", type=int, default=20)
    sp = sub.add_parser("search", help="search history")
    sp.add_argument("query")
    sp.add_argument("-n", type=int, default=20)
    for name, text in (("copy", "put an entry back on the clipboard"),
                       ("delete", "remove one entry")):
        sub.add_parser(name, help=text).add_argument("id", type=int)
    sub.add_parser("clear", help="delete all history")
    sub.add_parser("pick", help="open the GTK popup picker")
    args = p.parse_args(argv)

    if args.cmd == "daemon":
        return run_daemon()
    if args.cmd == "pick":
        from . import picker  # imported here so the CLI works without GTK installed
        return picker.run(sys.modules[__name__])

    db = connect()
    if args.cmd == "list":
        print_rows(recent(db, args.n))
    elif args.cmd == "search":
        print_rows(recent(db, args.n, args.query))
    elif args.cmd == "copy":
        if not copy_entry(db, args.id):
            sys.exit(f"no entry {args.id}")
        print(f"copied: {preview(get(db, args.id)[1])}")
    elif args.cmd == "delete":
        remove(db, [args.id])
    elif args.cmd == "clear":
        remove(db, [r[0] for r in db.execute("SELECT id FROM entries")])
        print("history cleared")
