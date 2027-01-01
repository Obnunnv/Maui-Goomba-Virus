#!/usr/bin/env bash
# MGV one-command installer: https://raw.githubusercontent.com/Obnunnv/relentless-image-persistence/master/install.sh
#   curl -fsSL .../install.sh | bash
# Installs into an isolated venv (~/.local/share/mgv/venv), puts `mgv` on
# ~/.local/bin, and starts MGV in the background. Safe to run repeatedly.
set -euo pipefail

# Package source: PyPI-less project -> GitHub by default.
# Override for local/testing installs: MGV_SOURCE=/path/to/repo bash install.sh
MGV_SOURCE="${MGV_SOURCE:-git+https://github.com/Obnunnv/relentless-image-persistence.git}"
MGV_HOME="$HOME/.local/share/mgv"
BIN_DIR="$HOME/.local/bin"
SUDO=""
command -v sudo >/dev/null 2>&1 && [ "$(id -u)" -ne 0 ] && SUDO="sudo"

say()  { printf '%s\n' "$*"; }
fail() { printf '❌ %s\n' "$*" >&2; exit 1; }
trap 'fail "Installation failed at line $LINENO. Fix the issue above and re-run this script."' ERR

case "$(uname -s)" in
    Linux*)  OS="linux" ;;
    Darwin*) OS="macos" ;;
    MINGW*|MSYS*|CYGWIN*)
        fail "Windows detected. Run install.ps1 instead: irm https://raw.githubusercontent.com/Obnunnv/relentless-image-persistence/master/install.ps1 | iex" ;;
    *) fail "Unsupported OS: $(uname -s)" ;;
esac

# --- 1. Python 3.10+ ---------------------------------------------------------
find_python() {
    local p
    for p in python3 python; do
        if command -v "$p" >/dev/null 2>&1 &&
           "$p" -c 'import sys; exit(0 if sys.version_info >= (3,10) else 1)' 2>/dev/null; then
            echo "$p"; return 0
        fi
    done
    return 1
}

PY="$(find_python)" || {
    say "Python 3.10+ not found. Trying to install it..."
    if [ "$OS" = "macos" ]; then
        command -v brew >/dev/null 2>&1 || fail "Please install Python 3.10+ from https://www.python.org/downloads/ (or Homebrew) and re-run."
        brew install python3
    else
        command -v apt-get >/dev/null 2>&1 && $SUDO apt-get update -qq && $SUDO apt-get install -y -qq python3 python3-venv python3-pip && PY=python3 || \
        command -v dnf     >/dev/null 2>&1 && $SUDO dnf install -y -q python3 && PY=python3 || \
        command -v pacman  >/dev/null 2>&1 && $SUDO pacman -S --noconfirm python && PY=python3 || \
        fail "Could not install Python automatically. Install Python 3.10+ and re-run."
    fi
}
PY="$(find_python)" || fail "Python 3.10+ is still missing. Install it and re-run."
say "🐍 Using $PY ($("$PY" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")'))"

# --- 2. Desktop helper tools (Linux, best effort) ----------------------------
if [ "$OS" = "linux" ] && command -v apt-get >/dev/null 2>&1; then
    MISSING=""
    command -v xdotool >/dev/null 2>&1 || MISSING="$MISSING xdotool"
    command -v xclip   >/dev/null 2>&1 || MISSING="$MISSING xclip"
    command -v wl-copy >/dev/null 2>&1 || MISSING="$MISSING wl-clipboard"
    command -v wmctrl  >/dev/null 2>&1 || MISSING="$MISSING wmctrl"
    if [ -n "$MISSING" ]; then
        say "Installing desktop tools:$MISSING (needs sudo; skip with Ctrl+C if you prefer)"
        $SUDO apt-get install -y -qq $MISSING ||
            say "⚠️  Could not install:$MISSING — some destinations may be unavailable. Run 'mgv --doctor' later."
    fi
fi

# --- 3. Install the package into a dedicated venv ----------------------------
say "📦 Installing MGV into $MGV_HOME/venv ..."
mkdir -p "$MGV_HOME"
if [ ! -x "$MGV_HOME/venv/bin/pip" ]; then
    "$PY" -m venv "$MGV_HOME/venv" 2>/dev/null || {
        say "venv module missing; installing python3-venv ..."
        $SUDO apt-get install -y -qq python3-venv 2>/dev/null || true
        "$PY" -m venv "$MGV_HOME/venv" || fail "Could not create a virtualenv. On Debian/Ubuntu run: sudo apt install python3-venv"
    }
fi
"$MGV_HOME/venv/bin/pip" install --quiet --upgrade pip >/dev/null
"$MGV_HOME/venv/bin/pip" install --quiet --upgrade "$MGV_SOURCE" ||
    fail "Package installation failed. Check the source: $MGV_SOURCE"

# --- 4. Put `mgv` on PATH ----------------------------------------------------
mkdir -p "$BIN_DIR"
ln -sf "$MGV_HOME/venv/bin/mgv" "$BIN_DIR/mgv"
case ":$PATH:" in
    *":$BIN_DIR:"*) ;;
    *) say "⚠️  Add MGV to your PATH:  echo 'export PATH=\"$BIN_DIR:\$PATH\"' >> ~/.bashrc && source ~/.bashrc" ;;
esac

# --- 5. Start MGV right away -------------------------------------------------
MGV="$BIN_DIR/mgv"
if "$MGV" status >/dev/null 2>&1; then
    say "✅ MGV was already running and has been upgraded in place."
    say "   Restart it to use the new version:  mgv stop && mgv start"
else
    if "$MGV" start; then
        "$MGV" status || fail "MGV did not start. Run 'mgv start' to see the error."
    fi
fi

say ""
say "🎉 MGV is ready."
say "   Status:  mgv status"
say "   Stop:    mgv stop"
say "   Config:  ~/.config/mgv/config.yaml"
