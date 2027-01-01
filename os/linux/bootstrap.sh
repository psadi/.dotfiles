#!/usr/bin/env bash
# vim: ft=bash sw=2 ts=2 et
#
# Generic Linux layer (works on any systemd distro; also used by WSL with systemd).
# Distro/desktop-specific setups (niri, waybar, look, ...) live on the `arch` branch.

set -euo pipefail

DOTFILES_DIR="${HOME}/.dotfiles"
OS_DIR="${DOTFILES_DIR}/os/linux"

# Link Linux-specific files (e.g. systemd user units).
if command -v stow >/dev/null 2>&1; then
  stow -d "${OS_DIR}" -t "${HOME}" -R .
fi

# Refresh systemd user units if available.
if command -v systemctl >/dev/null 2>&1; then
  systemctl --user daemon-reload 2>/dev/null || true
fi
