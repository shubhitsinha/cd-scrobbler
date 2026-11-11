#!/usr/bin/env bash
# Per-user install: virtualenv in ~/.local/share/cd-scrobbler/venv,
# launcher in ~/.local/bin, menu entry in ~/.local/share/applications.
# Does not use sudo; prints the system packages to install if any are missing.
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
VENV="$DATA/cd-scrobbler/venv"
BIN="$HOME/.local/bin"
APPS="$DATA/applications"

missing=()
python3 -c 'import gi; gi.require_version("Gst", "1.0"); from gi.repository import Gst' 2>/dev/null || missing+=("GStreamer Python bindings")
python3 - <<'EOF' 2>/dev/null || missing+=("GStreamer CD audio plugin")
import gi; gi.require_version("Gst", "1.0"); from gi.repository import Gst
Gst.init(None)
assert Gst.ElementFactory.find("cdparanoiasrc") or Gst.ElementFactory.find("cdiocddasrc")
EOF
python3 -c 'import ctypes; ctypes.CDLL("libdiscid.so.0")' 2>/dev/null || missing+=("libdiscid")
command -v cd-info >/dev/null || missing+=("cd-info (libcdio utilities, for CD-Text)")

if ((${#missing[@]})); then
    echo "Missing system components: ${missing[*]}"
    echo
    echo "EndeavourOS / Arch:"
    echo "  sudo pacman -S --needed python python-gobject python-dbus gst-plugins-base gst-plugins-good cdparanoia libdiscid libcdio"
    echo "Kubuntu / Ubuntu:"
    echo "  sudo apt install python3-venv python3-gi python3-dbus gir1.2-gstreamer-1.0 gstreamer1.0-plugins-base gstreamer1.0-plugins-good libdiscid0 libcdio-utils libxcb-cursor0"
    exit 1
fi

umask 077
mkdir -p "$(dirname "$VENV")" "$BIN" "$APPS"
# System site-packages are needed for PyGObject (GStreamer) and dbus-python.
python3 -m venv --system-site-packages "$VENV"
"$VENV/bin/python" -m pip install --upgrade --require-virtualenv pip
"$VENV/bin/python" -m pip install --require-virtualenv -r "$SRC/requirements.txt"
"$VENV/bin/python" -m pip install --require-virtualenv --no-deps "$SRC"

ln -sf "$VENV/bin/cd-scrobbler" "$BIN/cd-scrobbler"
install -m 0644 "$SRC/data/cd-scrobbler.desktop" "$APPS/cd-scrobbler.desktop"
sed -i "s|^Exec=.*|Exec=$BIN/cd-scrobbler|" "$APPS/cd-scrobbler.desktop"
command -v update-desktop-database >/dev/null && update-desktop-database "$APPS" || true

echo "Installed. Start \"CD Scrobbler\" from the application menu, or run: $BIN/cd-scrobbler"
