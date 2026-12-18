#!/usr/bin/env python3
"""clipstash - a tiny clipboard history daemon + CLI.

Polls the clipboard via xclip (works on GNOME Wayland through Xwayland's
clipboard bridge), stores text entries in SQLite, and lets you list, search
and re-copy them.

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
import hashlib
import os
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

POLL_INTERVAL = 0.5          # seconds between clipboard checks
MAX_ENTRIES = 1000           # oldest entries beyond this are pruned
MAX_BYTES = 1_000_000        # skip huge clipboard contents
# Password managers (KeePassXC, KDE, etc.) set this target to say "don't store me".
SENSITIVE_TARGETS = {"x-kde-passwordManagerHint"}

DATA_DIR = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "clipstash"
DB_PATH = Path(os.environ.get("CLIPSTASH_DB", DATA_DIR / "history.db"))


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
    """Return current clipboard text, or None if empty / non-text / sensitive."""
    try:
        targets = _xclip("-o", "-t", "TARGETS")
        if targets.returncode != 0:
            return None
        names = set(targets.stdout.decode(errors="replace").split())
        if names & SENSITIVE_TARGETS:
            return None
        if not names & {"UTF8_STRING", "STRING", "TEXT", "text/plain", "text/plain;charset=utf-8"}:
            return None  # image or other non-text content
        out = _xclip("-o", "-t", "UTF8_STRING" if "UTF8_STRING" in names else "STRING")
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return None
    if out.returncode != 0 or not out.stdout or len(out.stdout) > MAX_BYTES:
        return None
    text = out.stdout.decode("utf-8", errors="replace")
    return text if text.strip() else None


def write_clipboard(text):
    # xclip forks into the background to keep serving the selection.
    _xclip("-i", input_bytes=text.encode("utf-8"), timeout=2.0)


# --------------------------------------------------------------------------- #
# Storage
# --------------------------------------------------------------------------- #

def connect(path=DB_PATH):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.execute("PRAGMA journal_mode=WAL")  # daemon writes while CLI reads
    db.execute(
        """CREATE TABLE IF NOT EXISTS entries (
               id        INTEGER PRIMARY KEY,
               content   TEXT NOT NULL,
               hash      TEXT NOT NULL UNIQUE,
               created   REAL NOT NULL,
               last_used REAL NOT NULL
           )"""
    )
    db.execute("CREATE INDEX IF NOT EXISTS idx_last_used ON entries(last_used)")
    return db


def save(db, text, now=None):
    """Insert text, or bump it to the top if it already exists."""
    now = now or time.time()
    h = hashlib.sha256(text.encode()).hexdigest()
    db.execute(
        """INSERT INTO entries (content, hash, created, last_used) VALUES (?, ?, ?, ?)
           ON CONFLICT(hash) DO UPDATE SET last_used = excluded.last_used""",
        (text, h, now, now),
    )
    db.execute(
        """DELETE FROM entries WHERE id NOT IN
           (SELECT id FROM entries ORDER BY last_used DESC LIMIT ?)""",
        (MAX_ENTRIES,),
    )
    db.commit()


def recent(db, limit=20, query=None):
    sql, params = "SELECT id, content, last_used FROM entries", []
    if query:
        sql += " WHERE content LIKE ? ESCAPE '\\'"
        escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        params.append(f"%{escaped}%")
    sql += " ORDER BY last_used DESC LIMIT ?"
    params.append(limit)
    return db.execute(sql, params).fetchall()


def get(db, entry_id):
    row = db.execute("SELECT content FROM entries WHERE id = ?", (entry_id,)).fetchone()
    return row[0] if row else None


# --------------------------------------------------------------------------- #
# Daemon
# --------------------------------------------------------------------------- #

def run_daemon(reader=read_clipboard, interval=POLL_INTERVAL):
    db = connect()
    running = True

    def stop(*_):
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    print(f"clipstash: watching clipboard -> {DB_PATH}", flush=True)
    last = None
    while running:
        text = reader()
        if text is not None and text != last:
            save(db, text)
            last = text
        time.sleep(interval)
    db.close()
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
    for entry_id, content, ts in rows:
        print(f"{entry_id:>5}  {ago(ts):>4}  {preview(content)}")


def main(argv=None):
    p = argparse.ArgumentParser(prog="clipstash", description="Clipboard history.")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("daemon", help="run the clipboard watcher")
    lp = sub.add_parser("list", help="show recent entries")
    lp.add_argument("-n", type=int, default=20)
    sp = sub.add_parser("search", help="search history")
    sp.add_argument("query")
    sp.add_argument("-n", type=int, default=20)
    for name in ("copy", "delete"):
        sub.add_parser(name).add_argument("id", type=int)
    sub.add_parser("clear", help="delete all history")
    sub.add_parser("pick", help="open the GTK popup picker")
    args = p.parse_args(argv)

    if args.cmd == "daemon":
        return run_daemon()
    if args.cmd == "pick":
        import picker  # imported here so the CLI works without GTK installed
        return picker.run(sys.modules[__name__])

    db = connect()
    if args.cmd == "list":
        print_rows(recent(db, args.n))
    elif args.cmd == "search":
        print_rows(recent(db, args.n, args.query))
    elif args.cmd == "copy":
        text = get(db, args.id)
        if text is None:
            sys.exit(f"no entry {args.id}")
        write_clipboard(text)
        save(db, text)  # bump to top
        print(f"copied: {preview(text)}")
    elif args.cmd == "delete":
        db.execute("DELETE FROM entries WHERE id = ?", (args.id,))
        db.commit()
    elif args.cmd == "clear":
        db.execute("DELETE FROM entries")
        db.commit()
        print("history cleared")


if __name__ == "__main__":
    main()
