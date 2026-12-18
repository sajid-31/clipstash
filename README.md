# clipstash

A small clipboard history daemon for Linux. It runs in the background, saves everything you copy to a local SQLite database, and lets you search and re-copy past entries from a popup window or the terminal.

Built for GNOME on Wayland, where normal programs can't watch the clipboard directly. clipstash goes through Xwayland instead: the XFixes extension tells it when something is copied, and `xclip` reads the content.

## Features

- Popup picker (GTK4) opened with a keyboard shortcut
- Saves text and images (PNG) you copy, e.g. screenshots and "Copy Image" in a browser
- Event-driven: sleeps until something is copied (falls back to polling if XFixes is unavailable)
- Copying the same text again moves it to the top instead of adding a duplicate
- Skips entries that password managers mark as sensitive (e.g. KeePassXC)
- Skips text over 1 MB and images over 25 MB
- Keeps the 1000 most recent entries
- Daemon and CLI use only the Python standard library, plus `xclip`

## Requirements

- Linux with X11, or Wayland with Xwayland (tested on GNOME)
- Python 3.8+
- `xclip`
- For the picker: GTK 4 and libadwaita with Python bindings (preinstalled on Ubuntu GNOME; otherwise `sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1`)

## Install

```bash
sudo apt install xclip
git clone https://github.com/<you>/clipstash.git
cd clipstash
chmod +x clipstash.py
mkdir -p ~/.local/bin
ln -s "$PWD/clipstash.py" ~/.local/bin/clipstash
```

### Start at login (systemd)

```bash
mkdir -p ~/.config/systemd/user
cp clipstash.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now clipstash
```

### Keyboard shortcut for the picker

Settings → Keyboard → View and Customize Shortcuts → Custom Shortcuts → add one with the command `/home/<you>/.local/bin/clipstash pick` (use the full path). On GNOME, Super+V opens the notification list by default, so either pick another key or remove it from that first:

```bash
gsettings set org.gnome.shell.keybindings toggle-message-tray "['<Super>m']"
```

## Picker

| Key | Action |
|---|---|
| type | filter history (matches are highlighted) |
| ↑ / ↓, Page Up / Page Down | move selection |
| Enter or click | copy entry and close |
| Alt+1 … Alt+9 | copy one of the first nine entries |
| Shift+Delete | remove entry from history |
| Esc, click away, or the shortcut again | close |

The picker copies the entry; press Ctrl+V to paste. (Wayland doesn't let apps type into other windows.)

## Usage

```bash
clipstash daemon          # run the watcher in the foreground
clipstash list [-n N]     # show recent entries
clipstash search QUERY    # search history (case-insensitive)
clipstash copy ID         # put an entry back on the clipboard
clipstash delete ID       # remove one entry
clipstash clear           # wipe all history
clipstash pick            # open the popup picker
```

History is stored at `~/.local/share/clipstash/history.db`, with images and thumbnails in `images/` next to it. Set `CLIPSTASH_DB` to use a different path.

Image entries show up in `list` and `search` as `[image] 1920×1080 · 245.0 KB`, so `clipstash search image` lists them all. Copying a *file* in a file manager puts its path on the clipboard, so that's saved as text.

## Privacy note

History is stored **unencrypted**. Apart from entries flagged by password managers, anything you copy ends up on disk: text in the database, images as PNG files. Use `clipstash delete ID` or `clipstash clear` to remove things.

## Roadmap

- [x] GTK popup picker opened with a keyboard shortcut
- [x] Image support
