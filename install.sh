#!/usr/bin/env bash
# MGV Installer - Usage: curl -fsSL https://raw.githubusercontent.com/Obnunnv/Maui-Goomba-Virus/main/install.sh | bash

set -euo pipefail

command -v python3 >/dev/null || { echo "❌ Python 3.10+ required"; exit 1; }
python3 -c "import sys; exit(0 if sys.version_info >= (3,10) else 1)" || { echo "❌ Python 3.10+ required"; exit 1; }

echo "📦 Installing MGV..."
pip install --user maui-goomba-virus

# Add ~/.local/bin to PATH if missing
case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) export PATH="$PATH:$HOME/.local/bin";; esac

echo "✅ MGV installed. Run: mgv --image ~/Pictures/photo.png"
echo "📖 Docs: github.com/Obnunnv/Maui-Goomba-Virus"