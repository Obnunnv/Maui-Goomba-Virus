#!/usr/bin/env bash
# One-command Linux/macOS installer. Runtime and Python are private to MGV.
set -Eeuo pipefail

OWNER="Obnunnv"
REPOSITORY="Maui-Goomba-Virus"
BRANCH="master"
APP_HOME="${XDG_DATA_HOME:-$HOME/.local/share}/mgv"
BIN_DIR="$APP_HOME/bin"
SOURCE_URL="https://github.com/${OWNER}/${REPOSITORY}/archive/refs/heads/${BRANCH}.tar.gz"
TEMP_DIR=""

say() { printf '%s\n' "$*"; }
fail() { printf 'MGV install failed: %s\n' "$*" >&2; exit 1; }
cleanup() { [ -z "$TEMP_DIR" ] || rm -rf -- "$TEMP_DIR"; }
trap cleanup EXIT
trap 'fail "command failed at line $LINENO; run this installer again to retry."' ERR

case "$(uname -s)" in
  Linux) OS=linux ;;
  Darwin) OS=macos ;;
  *) fail "this script supports Linux and macOS; use install.ps1 on Windows." ;;
esac
case "$(uname -m)" in
  x86_64|aarch64|arm64) ;;
  *) fail "unsupported CPU architecture: $(uname -m)" ;;
esac

if [ "$OS" = linux ]; then
  missing=0
  command -v xclip >/dev/null 2>&1 || missing=1
  command -v xdotool >/dev/null 2>&1 || missing=1
  command -v wl-copy >/dev/null 2>&1 || missing=1
  if [ "$missing" -eq 1 ]; then
    SUDO=()
    if [ "$(id -u)" -ne 0 ]; then
      command -v sudo >/dev/null 2>&1 || fail "sudo is required to install xclip, xdotool, and wl-clipboard automatically."
      sudo -v || fail "could not get permission to install Linux desktop helpers."
      SUDO=(sudo)
    fi
    if command -v apt-get >/dev/null 2>&1; then
      "${SUDO[@]}" apt-get update -y
      "${SUDO[@]}" apt-get install -y xclip xdotool wl-clipboard
    elif command -v dnf >/dev/null 2>&1; then
      "${SUDO[@]}" dnf install -y xclip xdotool wl-clipboard
    else
      fail "automatic desktop-helper installation supports apt (Debian/Ubuntu) and dnf (Fedora)."
    fi
  fi
fi

mkdir -p "$APP_HOME" "$BIN_DIR" "$HOME/.local/bin"
"$HOME/.local/bin/mgv" stop >/dev/null 2>&1 || true
TEMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/mgv-install.XXXXXX")"
SOURCE_DIR="$TEMP_DIR/source"
mkdir -p "$SOURCE_DIR"
say "Downloading MGV source from ${OWNER}/${REPOSITORY}@${BRANCH}..."
curl --fail --location --retry 3 --connect-timeout 10 --max-time 180 "$SOURCE_URL" | tar -xz --strip-components=1 -C "$SOURCE_DIR"

if [ ! -x "$BIN_DIR/uv" ]; then
  say "Installing a private Python runtime manager..."
  curl --fail --location --retry 3 --connect-timeout 10 --max-time 120 https://astral.sh/uv/install.sh \
    | env UV_INSTALL_DIR="$BIN_DIR" UV_NO_MODIFY_PATH=1 sh
fi
UV="$BIN_DIR/uv"
[ -x "$UV" ] || fail "uv did not install into $BIN_DIR."
export UV_PYTHON_INSTALL_DIR="$APP_HOME/python"
export UV_MANAGED_PYTHON=1
export UV_TOOL_DIR="$APP_HOME/tools"
export UV_TOOL_BIN_DIR="$HOME/.local/bin"
export UV_CACHE_DIR="$APP_HOME/cache"
say "Installing MGV and its isolated Python runtime..."
"$UV" python install 3.12 --install-dir "$APP_HOME/python"
"$UV" tool install --python 3.12 --force "$SOURCE_DIR"

PATH_LINE='case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) export PATH="$HOME/.local/bin:$PATH" ;; esac'
for profile in "$HOME/.profile" "$HOME/.bashrc"; do
  touch "$profile"
  if ! grep -Fq '# MGV command path' "$profile"; then
    printf '\n# MGV command path\n%s\n' "$PATH_LINE" >> "$profile"
  fi
done
if [ "${SHELL##*/}" = zsh ]; then
  profile="$HOME/.zprofile"
  touch "$profile"
  if ! grep -Fq '# MGV command path' "$profile"; then
    printf '\n# MGV command path\n%s\n' "$PATH_LINE" >> "$profile"
  fi
fi

"$HOME/.local/bin/mgv" start
"$HOME/.local/bin/mgv" status >/dev/null || fail "installation finished, but MGV did not start."
say "MGV installed and started. Open a new terminal to use: mgv, mgv stop, mgv status, mgv uninstall."
