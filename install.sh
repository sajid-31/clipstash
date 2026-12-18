#!/usr/bin/env bash
# Install (or uninstall) clipstash: the app, its systemd user service, and a
# GNOME keyboard shortcut for the picker.
#
#   ./install.sh                  install (shortcut: Super+V)
#   ./install.sh --editable       install so code changes apply immediately (development)
#   ./install.sh --shortcut '<Control><Alt>v'   use a different shortcut
#   ./install.sh --no-shortcut    don't touch keyboard shortcuts
#   ./install.sh --uninstall      remove everything except your history
#   ./install.sh --uninstall --purge   ...and delete your history too
set -euo pipefail
cd "$(dirname "$0")"

SHORTCUT='<Super>v'
EDITABLE=()
SET_SHORTCUT=1
UNINSTALL=0
PURGE=0
while [ $# -gt 0 ]; do
    case "$1" in
        --editable)    EDITABLE=(--editable) ;;
        --shortcut)    SHORTCUT="$2"; shift ;;
        --no-shortcut) SET_SHORTCUT=0 ;;
        --uninstall)   UNINSTALL=1 ;;
        --purge)       PURGE=1 ;;
        -h|--help)     sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *)             echo "unknown option: $1 (see --help)"; exit 1 ;;
    esac
    shift
done

UNIT_DIR="$HOME/.config/systemd/user"
DATA_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/clipstash"
MEDIA_KEYS=org.gnome.settings-daemon.plugins.media-keys
KB_PATH=/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/clipstash/
KB_SCHEMA="$MEDIA_KEYS.custom-keybinding:$KB_PATH"

step() { printf '\033[1m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[33mwarning:\033[0m %s\n' "$*"; }
has_gnome_keys() { gsettings list-keys "$MEDIA_KEYS" >/dev/null 2>&1; }

# gsettings stores lists as "['a', 'b']" (or "@as []" when empty).
# list_edit KEY add|remove VALUE: add or remove VALUE in a list setting.
list_edit() {
    local schema_key=($1) current new
    current=$(gsettings get "${schema_key[0]}" "${schema_key[1]}")
    new=$(python3 - "$current" "$2" "$3" <<'EOF'
import ast, sys
current, action, value = sys.argv[1:]
items = ast.literal_eval(current.removeprefix("@as "))
if action == "add" and value not in items:
    items.append(value)
elif action == "remove":
    items = [i for i in items if i != value]
print(repr(items))
EOF
)
    gsettings set "${schema_key[0]}" "${schema_key[1]}" "$new"
}

# ------------------------------------------------------------------ uninstall
if [ "$UNINSTALL" = 1 ]; then
    step "Stopping the service"
    systemctl --user disable --now clipstash 2>/dev/null || true
    rm -f "$UNIT_DIR/clipstash.service"
    systemctl --user daemon-reload

    step "Removing the app"
    pipx uninstall clipstash 2>/dev/null || true

    if has_gnome_keys; then
        step "Removing the keyboard shortcut"
        list_edit "$MEDIA_KEYS custom-keybindings" remove "$KB_PATH"
        for key in name command binding; do gsettings reset "$KB_SCHEMA" "$key"; done
        # Give Super+V back to the notification list if we took it.
        list_edit "org.gnome.shell.keybindings toggle-message-tray" add '<Super>v'
    fi

    if [ "$PURGE" = 1 ]; then
        step "Deleting history in $DATA_DIR"
        rm -rf "$DATA_DIR"
    else
        echo "Your history is still in $DATA_DIR (use --purge to delete it)."
    fi
    echo "clipstash uninstalled."
    exit 0
fi

# -------------------------------------------------------------------- install
step "Checking requirements"
command -v xclip >/dev/null || { echo "xclip is missing: sudo apt install xclip"; exit 1; }
command -v pipx >/dev/null  || { echo "pipx is missing: sudo apt install pipx"; exit 1; }
python3 - 2>/dev/null <<'EOF' || warn "GTK 4/libadwaita for Python not found; 'clipstash pick' won't work. Fix: sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1"
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
EOF

BIN_DIR=$(pipx environment --value PIPX_BIN_DIR)
# An earlier manual setup symlinked clipstash.py into the bin folder.
if [ -L "$BIN_DIR/clipstash" ] && [[ "$(readlink "$BIN_DIR/clipstash")" == *clipstash.py ]]; then
    step "Removing the old manual symlink"
    rm "$BIN_DIR/clipstash"
fi

step "Installing the app with pipx"
# --system-site-packages lets the app see the system's PyGObject (GTK).
pipx install --force --system-site-packages "${EDITABLE[@]}" .
EXE="$BIN_DIR/clipstash"

step "Installing the systemd user service"
mkdir -p "$UNIT_DIR"
sed "s|^ExecStart=.*|ExecStart=$EXE daemon|" clipstash.service > "$UNIT_DIR/clipstash.service"
systemctl --user daemon-reload
systemctl --user enable clipstash
systemctl --user restart clipstash

if [ "$SET_SHORTCUT" = 1 ]; then
    if has_gnome_keys; then
        step "Setting the picker shortcut to $SHORTCUT"
        gsettings set "$KB_SCHEMA" name 'clipstash picker'
        gsettings set "$KB_SCHEMA" command "$EXE pick"
        gsettings set "$KB_SCHEMA" binding "$SHORTCUT"
        list_edit "$MEDIA_KEYS custom-keybindings" add "$KB_PATH"
        if [ "$SHORTCUT" = '<Super>v' ]; then
            # GNOME uses Super+V for the notification list (Super+M also works).
            list_edit "org.gnome.shell.keybindings toggle-message-tray" remove '<Super>v'
        fi
    else
        warn "Not on GNOME: set a shortcut for '$EXE pick' in your desktop's settings."
    fi
fi

echo
echo "clipstash is installed and running ($(systemctl --user is-active clipstash))."
case ":$PATH:" in
    *":$BIN_DIR:"*) ;;
    *) warn "$BIN_DIR is not on your PATH; run 'pipx ensurepath' and open a new terminal." ;;
esac
