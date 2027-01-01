#!/usr/bin/env bash
# MGV Installer for Linux/macOS
# Usage: curl -fsSL https://raw.githubusercontent.com/Obnunnv/maui-goomba-virus/main/install.sh | bash

set -euo pipefail

echo "🔧 Installing Maui Goomba Virus (MGV)..."

# Check Python version
if ! command -v python3 &> /dev/null; then
    echo "❌ Python 3.10+ required but not found"
    exit 1
fi

PYTHON_VERSION=$(python3 -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')")
REQUIRED_VERSION="3.10"
if python3 -c "import sys; exit(0 if sys.version_info >= (3,10) else 1)"; then
    echo "✅ Python $PYTHON_VERSION detected"
else
    echo "❌ Python 3.10+ required, found $PYTHON_VERSION"
    exit 1
fi

# Install MGV via pip
echo "📦 Installing MGV via pip..."
pip install --user maui-goomba-virus

# Add user bin to PATH if not already there
USER_BIN="$HOME/.local/bin"
if [[ ":$PATH:" != *":$USER_BIN:"* ]]; then
    echo "📍 Adding $USER_BIN to PATH..."
    SHELL_RC=""
    if [[ -n "$ZSH_VERSION" ]]; then
        SHELL_RC="$HOME/.zshrc"
    elif [[ -n "$BASH_VERSION" ]]; then
        SHELL_RC="$HOME/.bashrc"
    fi
    
    if [[ -n "$SHELL_RC" ]]; then
        echo "export PATH=\"\$PATH:$USER_BIN\"" >> "$SHELL_RC"
        echo "   Added to $SHELL_RC (restart shell or run: source $SHELL_RC)"
    fi
fi

# Install system dependencies
echo "🔧 Checking system dependencies..."
if [[ "$OSTYPE" == "linux-gnu"* ]]; then
    if command -v apt &> /dev/null; then
        echo "📦 Installing Linux dependencies (apt)..."
        sudo apt update && sudo apt install -y xdotool xclip wmctrl python3-pil 2>/dev/null || echo "⚠️  Some packages may need manual install"
    elif command -v dnf &> /dev/null; then
        echo "📦 Installing Linux dependencies (dnf)..."
        sudo dnf install -y xdotool xclip wmctrl python3-pillow 2>/dev/null || echo "⚠️  Some packages may need manual install"
    elif command -v pacman &> /dev/null; then
        echo "📦 Installing Linux dependencies (pacman)..."
        sudo pacman -S --noconfirm xdotool xclip wmctrl python-pillow 2>/dev/null || echo "⚠️  Some packages may need manual install"
    fi
elif [[ "$OSTYPE" == "darwin"* ]]; then
    echo "🍎 macOS detected - using built-in tools (osascript, screencapture, open)"
    echo "   Note: Grant Accessibility permission in System Settings → Privacy & Security"
fi

echo ""
echo "✅ Installation complete!"
echo ""
echo "🚀 Quick start:"
echo "   mgv --image ~/Pictures/my-photo.png"
echo "   mgv --doctor        # Check system compatibility"
echo "   mgv --tui           # Interactive mode"
echo ""
echo "📖 Documentation: https://github.com/Obnunnv/maui-goomba-virus"