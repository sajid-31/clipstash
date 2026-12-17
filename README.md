# clipstash

A small clipboard history daemon for Linux. It runs in the background, saves everything you copy to a local SQLite database, and lets you list, search and re-copy past entries from the terminal.

Built for GNOME on Wayland, where normal programs can't watch the clipboard directly. clipstash reads it through Xwayland using `xclip`.

## Features

- Saves text you copy, polling twice a second
- Copying the same text again moves it to the top instead of adding a duplicate
- Skips entries that password managers mark as sensitive (e.g. KeePassXC)
- Skips images and anything over 1 MB
- Keeps the 1000 most recent entries
- Uses only the Python standard library, plus `xclip`

## Requirements

- Linux with X11, or Wayland with Xwayland (tested on GNOME)
- Python 3.8+
- `xclip`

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

## Usage

```bash
clipstash daemon          # run the watcher in the foreground
clipstash list [-n N]     # show recent entries
clipstash search QUERY    # search history (case-insensitive)
clipstash copy ID         # put an entry back on the clipboard
clipstash delete ID       # remove one entry
clipstash clear           # wipe all history
```

History is stored at `~/.local/share/clipstash/history.db`. Set `CLIPSTASH_DB` to use a different path.

## Privacy note

History is stored **unencrypted**. Apart from entries flagged by password managers, anything you copy ends up in the database as readable text. Use `clipstash delete ID` or `clipstash clear` to remove things.

## Roadmap

- [ ] GTK popup picker opened with a keyboard shortcut
- [ ] Pinned entries
- [ ] Image support
