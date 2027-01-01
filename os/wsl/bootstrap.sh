#!/usr/bin/env bash
# vim: ft=bash sw=2 ts=2 et
#
# WSL(2) layer. Keep WSL-specific tweaks here; shared Linux tool configs come
# from the shared layer and os/linux where applicable.

set -euo pipefail

DOTFILES_DIR="${HOME}/.dotfiles"
OS_DIR="${DOTFILES_DIR}/os/wsl"

# Link WSL-specific files if any exist
if command -v stow >/dev/null 2>&1; then
  stow -d "${OS_DIR}" -t "${HOME}" -R .
fi

# Reuse the generic Linux layer (systemd user units) when systemd is available.
if [[ -x "${DOTFILES_DIR}/os/linux/bootstrap.sh" ]]; then
  "${DOTFILES_DIR}/os/linux/bootstrap.sh"
elif command -v systemctl >/dev/null 2>&1; then
  systemctl --user daemon-reload 2>/dev/null || true
fi

# systemd is required for user services (opencode server, etc.)
if [[ ! -f /etc/wsl.conf ]] || ! grep -q '^systemd *= *true' /etc/wsl.conf 2>/dev/null; then
  echo "note: enable systemd in WSL: add '[boot]\\nsystemd=true' to /etc/wsl.conf and run 'wsl --shutdown'"
fi
