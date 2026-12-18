"""Shared test fixtures.

Every test gets its own temporary database and images folder, and no test
may touch a real clipboard unless it's marked `x11` (those run only against
a throwaway display; see test_x11.py).
"""

import struct
import zlib
from pathlib import Path

import pytest

from clipstash import core


@pytest.fixture(autouse=True)
def no_real_clipboard(request, monkeypatch):
    """Fail loudly if a test would run xclip against a real display."""
    if request.node.get_closest_marker("x11"):
        return

    def forbidden(*args, **kwargs):
        raise AssertionError("test tried to use the real clipboard (xclip); "
                             "fake it or mark the test with @pytest.mark.x11")

    monkeypatch.setattr(core, "_xclip", forbidden)


@pytest.fixture
def store(tmp_path, monkeypatch):
    """The clipstash core module, pointed at a temporary data folder."""
    monkeypatch.setattr(core, "DB_PATH", tmp_path / "history.db")
    monkeypatch.setattr(core, "IMAGES_DIR", tmp_path / "images")
    return core


@pytest.fixture
def db(store):
    conn = store.connect()
    yield conn
    conn.close()


@pytest.fixture
def copied(store, monkeypatch):
    """Fake clipboard writers. The list records what would have been copied."""
    log = []
    monkeypatch.setattr(store, "write_clipboard", lambda text: log.append(("text", text)))
    monkeypatch.setattr(store, "write_image",
                        lambda path: log.append(("image", Path(path).read_bytes())))
    return log


def make_png(width, height, rgb=(51, 102, 204)):
    """A valid solid-colour PNG, built by hand so tests don't need GTK."""
    def chunk(kind, data):
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    row = b"\x00" + bytes(rgb) * width  # filter byte + pixels
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(row * height))
            + chunk(b"IEND", b""))


@pytest.fixture
def png():
    return make_png
