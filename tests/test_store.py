"""Storage, clipboard reading (with a fake xclip) and the CLI."""

import sqlite3
import subprocess

import pytest


def contents(store, db, **kw):
    return [row[2] for row in store.recent(db, 100, **kw)]


# ------------------------------------------------------------------ storage

def test_newest_first(store, db):
    for i, text in enumerate(["one", "two", "three"]):
        store.save(db, text, now=i + 1)
    assert contents(store, db) == ["three", "two", "one"]


def test_copying_again_bumps_instead_of_duplicating(store, db):
    store.save(db, "a", now=1)
    store.save(db, "b", now=2)
    store.save(db, "a", now=3)
    assert contents(store, db) == ["a", "b"]


def test_search_ignores_case(store, db):
    store.save(db, "Hello World")
    store.save(db, "goodbye")
    assert contents(store, db, query="WORLD") == ["Hello World"]


@pytest.mark.parametrize("query, expected", [
    ("100%", ["100% done"]),       # % is a LIKE wildcard
    ("a_b", ["a_b"]),              # so is _
    ("back\\slash", ["back\\slash"]),
])
def test_search_treats_wildcards_literally(store, db, query, expected):
    for text in ["100% done", "1000 things", "a_b", "axb", "back\\slash"]:
        store.save(db, text)
    assert contents(store, db, query=query) == expected


def test_prunes_oldest_beyond_limit(store, db, monkeypatch):
    monkeypatch.setattr(store, "MAX_ENTRIES", 3)
    for i in range(5):
        store.save(db, f"entry {i}", now=i + 1)
    assert contents(store, db) == ["entry 4", "entry 3", "entry 2"]


def test_migrates_database_from_before_image_support(store):
    old = sqlite3.connect(store.DB_PATH)
    old.execute("""CREATE TABLE entries (id INTEGER PRIMARY KEY, content TEXT NOT NULL,
                   hash TEXT NOT NULL UNIQUE, created REAL NOT NULL, last_used REAL NOT NULL)""")
    old.execute("INSERT INTO entries VALUES (1, 'kept', 'h', 1, 1)")
    old.commit()
    old.close()

    db = store.connect()
    assert store.recent(db) == [(1, "text", "kept", "h", 1.0)]
    db.close()


def test_connect_is_safe_to_repeat(store):
    for _ in range(3):
        store.connect().close()


# ------------------------------------------------------------------- images

def test_png_size(store, png):
    assert store.png_size(png(30, 20)) == (30, 20)
    assert store.png_size(b"GIF89a not a png") is None


@pytest.mark.parametrize("n, text", [(512, "512 B"), (2048, "2.0 KB"), (3 * 1024**2, "3.0 MB")])
def test_human_size(store, n, text):
    assert store.human_size(n) == text


def test_image_saved_once_with_label(store, db, png):
    data = png(1920, 1080)
    store.save_image(db, data, now=1)
    store.save_image(db, data, now=2)

    (row,) = store.recent(db)
    _id, kind, label, digest, last_used = row
    assert kind == "image"
    assert label.startswith("[image] 1920×1080 · ")
    assert last_used == 2
    assert store.image_path(digest).read_bytes() == data
    assert [p.name for p in store.IMAGES_DIR.iterdir()] == [f"{digest}.png"]


def test_images_are_searchable_by_label(store, db, png):
    store.save_image(db, png(10, 10))
    store.save(db, "plain text")
    assert len(store.recent(db, query="image")) == 1


def test_remove_deletes_image_and_thumbnail(store, db, png):
    store.save_image(db, png(10, 10))
    (entry_id, _, _, digest, _), = store.recent(db)
    store.thumb_path(digest).write_bytes(b"thumb")

    store.remove(db, [entry_id])
    assert store.recent(db) == []
    assert list(store.IMAGES_DIR.iterdir()) == []


def test_pruning_deletes_image_files(store, db, png, monkeypatch):
    monkeypatch.setattr(store, "MAX_ENTRIES", 1)
    store.save_image(db, png(10, 10), now=1)
    store.save(db, "newer", now=2)
    assert contents(store, db) == ["newer"]
    assert list(store.IMAGES_DIR.iterdir()) == []


# -------------------------------------------------------------- copy_entry

def test_copy_text_entry(store, db, copied):
    store.save(db, "old", now=1)
    store.save(db, "new", now=2)
    old_id = store.recent(db)[1][0]

    assert store.copy_entry(db, old_id)
    assert copied == [("text", "old")]
    assert contents(store, db)[0] == "old"  # bumped to the top


def test_copy_image_entry(store, db, copied, png):
    data = png(8, 8)
    store.save_image(db, data)
    assert store.copy_entry(db, store.recent(db)[0][0])
    assert copied == [("image", data)]


def test_copy_missing_entry_or_file(store, db, copied, png):
    assert not store.copy_entry(db, 999)
    store.save_image(db, png(8, 8))
    entry_id, _, _, digest, _ = store.recent(db)[0]
    store.image_path(digest).unlink()
    assert not store.copy_entry(db, entry_id)
    assert copied == []


# ------------------------------------------------- reading (fake xclip)

def fake_xclip(targets, data=None, missing=False):
    """Stand-in for core._xclip: answers TARGETS and content requests."""
    def run(*args, input_bytes=None, timeout=1.0):
        if missing:
            raise FileNotFoundError("xclip")
        target = args[args.index("-t") + 1]
        if target == "TARGETS":
            out = "\n".join(targets).encode()
        else:
            out = (data or {}).get(target, b"")
        return subprocess.CompletedProcess(args, 0 if out else 1, out, b"")
    return run


def test_reads_text(store, monkeypatch):
    monkeypatch.setattr(store, "_xclip", fake_xclip(["UTF8_STRING"], {"UTF8_STRING": "héllo".encode()}))
    assert store.read_clipboard() == ("text", "héllo")


def test_text_wins_over_image(store, monkeypatch, png):
    monkeypatch.setattr(store, "_xclip", fake_xclip(
        ["image/png", "UTF8_STRING"], {"UTF8_STRING": b"cells", "image/png": png(4, 4)}))
    assert store.read_clipboard() == ("text", "cells")


def test_reads_png_image(store, monkeypatch, png):
    data = png(4, 4)
    monkeypatch.setattr(store, "_xclip", fake_xclip(["image/png"], {"image/png": data}))
    assert store.read_clipboard() == ("image", data)


@pytest.mark.parametrize("targets, data", [
    (["UTF8_STRING", "x-kde-passwordManagerHint"], {"UTF8_STRING": b"hunter2"}),  # password manager
    (["UTF8_STRING"], {"UTF8_STRING": b"   \n\t "}),                               # only whitespace
    (["image/png"], {"image/png": b"not really a png"}),                         # broken image
    (["text/uri-list"], {}),                                                     # no text or image
    ([], {}),                                                                    # empty clipboard
])
def test_skips_things_not_worth_saving(store, monkeypatch, targets, data):
    monkeypatch.setattr(store, "_xclip", fake_xclip(targets, data))
    assert store.read_clipboard() is None


def test_skips_huge_text(store, monkeypatch):
    big = b"x" * (store.MAX_BYTES + 1)
    monkeypatch.setattr(store, "_xclip", fake_xclip(["UTF8_STRING"], {"UTF8_STRING": big}))
    assert store.read_clipboard() is None


def test_missing_xclip_is_not_fatal(store, monkeypatch):
    monkeypatch.setattr(store, "_xclip", fake_xclip([], missing=True))
    assert store.read_clipboard() is None


# ---------------------------------------------------------------------- CLI

def test_cli_list_search_delete_clear(store, db, capsys):
    store.save(db, "first", now=1)
    store.save(db, "second", now=2)

    store.main(["list"])
    out = capsys.readouterr().out
    assert out.index("second") < out.index("first")

    store.main(["search", "fir"])
    assert "first" in capsys.readouterr().out

    store.main(["delete", str(store.recent(db)[0][0])])
    assert contents(store, db) == ["first"]

    store.main(["clear"])
    store.main(["list"])
    assert "(no entries)" in capsys.readouterr().out


def test_cli_copy(store, db, copied, capsys):
    store.save(db, "copy me")
    store.main(["copy", str(store.recent(db)[0][0])])
    assert copied == [("text", "copy me")]
    with pytest.raises(SystemExit, match="no entry 999"):
        store.main(["copy", "999"])


def test_cli_version(store, capsys):
    with pytest.raises(SystemExit):
        store.main(["--version"])
    assert capsys.readouterr().out.startswith("clipstash ")
