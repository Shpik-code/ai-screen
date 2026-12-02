#!/bin/sh
# Install the ai-screen skill for Claude Code on Linux (X11).
# Usage: ./install.sh [--dest DIR]      default DIR: ~/.claude/skills/ai-screen
set -eu

src=$(cd "$(dirname "$0")" && pwd)
dest="$HOME/.claude/skills/ai-screen"
while [ $# -gt 0 ]; do
  case "$1" in
    --dest) dest="$2"; shift 2 ;;
    -h|--help) sed -n '2,3p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

if [ "$(cd "$src" && pwd -P)" != "$(mkdir -p "$dest" && cd "$dest" && pwd -P)" ]; then
  # config.json holds the user's own settings (the app writes it): never shipped, kept on upgrade
  keep=""
  [ -f "$dest/config.json" ] && keep=$(cat "$dest/config.json")
  rm -rf "$dest/scripts"
  rm -rf "$dest/assets"
  cp -R "$src/SKILL.md" "$src/README.md" "$src/README.ru.md" "$src/LICENSE" "$src/config.example.json" "$src/scripts" "$src/assets" "$src/browser-extension" "$src/install.sh" "$dest/"
  [ -f "$src/install.ps1" ] && cp "$src/install.ps1" "$dest/"
  [ -n "$keep" ] && printf '%s\n' "$keep" > "$dest/config.json"
  find "$dest" -name __pycache__ -type d -exec rm -rf {} + 2>/dev/null || true
  echo "installed to $dest"
else
  echo "already in place: $dest"
fi
chmod +x "$dest/scripts/screenctl" "$dest/scripts/screenctl.py" "$dest/scripts/pack.py" "$dest/scripts/mcp_server.py" 2>/dev/null || true

# Pillow / python-xlib: the system's packages if present, otherwise fetched from PyPI into pydeps (no root)
if ! python3 -c "import sys; sys.path.insert(0, '$dest/scripts'); import sc_deps; sys.exit(1 if sc_deps.ensure() else 0)"; then
  echo
  echo "Could not get the Python modules. Install them, then run: $dest/scripts/screenctl doctor"
  echo "  sudo apt install python3-pil python3-xlib python3-tk"
  echo "  (or: python3 -m pip install --user pillow python-xlib)"
  exit 1
fi
python3 -c 'import tkinter' 2>/dev/null || \
  echo "note: tkinter is not installed — dialogs will use zenity/kdialog without a preview image (sudo apt install python3-tk)"
[ "${XDG_SESSION_TYPE:-x11}" = "wayland" ] && echo "warning: this is a Wayland session; ai-screen needs X11"

# the app: an entry in the desktop menu with its own icon
apps="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
mkdir -p "$apps"
cat > "$apps/ai-screen.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=ai-screen
GenericName=Screen for an AI agent
GenericName[ru]=Экран для ИИ-агента
Comment=Choose the window for the AI agent, stop it, see the log
Comment[ru]=Выбрать окно для ИИ-агента, остановить его, посмотреть журнал
Exec="$dest/scripts/screenctl" _app
Icon=$dest/assets/ai-screen.png
Terminal=false
Categories=Utility;
Keywords=ai;agent;screen;агент;экран;
StartupWMClass=ai-screen
StartupNotify=true
DESKTOP
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$apps" >/dev/null 2>&1 || true
echo "app: added to the desktop menu as 'ai-screen' ($apps/ai-screen.desktop)"
python3 -c 'import gi; gi.require_version("Gtk", "3.0"); gi.require_version("WebKit2", "4.1")' 2>/dev/null || \
  python3 -c 'import gi; gi.require_version("Gtk", "3.0"); gi.require_version("WebKit2", "4.0")' 2>/dev/null || \
  echo "note: for the app window install GTK WebKit: sudo apt install python3-gi gir1.2-webkit2-4.1 (until then requests use the plain dialog)"

"$dest/scripts/screenctl" doctor

py=$(command -v python3 || command -v python)
echo
echo "MCP config for other agents:"
echo "  { \"mcpServers\": { \"ai-screen\": { \"command\": \"$py\", \"args\": [\"$dest/scripts/mcp_server.py\"] } } }"
