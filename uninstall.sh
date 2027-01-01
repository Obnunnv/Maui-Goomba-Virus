#!/usr/bin/env bash
# MGV uninstaller: https://raw.githubusercontent.com/Obnunnv/relentless-image-persistence/master/uninstall.sh
# Removes the app, keeps your config and saved images.
set -euo pipefail
trap 'echo "❌ Uninstall failed at line $LINENO." >&2; exit 1' ERR

MGV="$HOME/.local/bin/mgv"
[ -x "$MGV" ] && "$MGV" stop 2>/dev/null || true

rm -f "$HOME/.local/bin/mgv"
rm -rf "$HOME/.local/share/mgv"   # venv, pid, logs

echo "✅ MGV removed."
echo "   Kept (delete by hand if you want):"
echo "     Config: ~/.config/mgv/"
echo "     Images: ~/Pictures/MGVImages/"
