#!/usr/bin/env bash
# vim: ft=bash sw=2 ts=2 et
#
# OS-aware bootstrap for psadi/.dotfiles
#
# Layers:
#   shared  : portable tool configs (~/.config/{zsh,git,nvim,opencode,mise,ghostty,...})
#   os/*    : platform-specific additions (linux | wsl | macos)
#
# The Arch/CachyOS niri desktop lives on the `arch` branch.

set -euo pipefail

DOTFILES_DIR="${HOME}/.dotfiles"

detect_os() {
  if [[ "$(uname -s)" == "Darwin" ]]; then
    echo "macos"
  elif grep -qi microsoft /proc/version 2>/dev/null || [[ -n "${WSL_DISTRO_NAME:-}" ]]; then
    echo "wsl"
  else
    echo "linux"
  fi
}

stow_link() {
  if ! command -v stow >/dev/null 2>&1; then
    echo "error: GNU stow is required to link dotfiles" >&2
    exit 1
  fi
  # bash login files conflict with our zsh setup
  rm -rf "${HOME}/.profile" "${HOME}/.bash_profile" "${HOME}/.bashrc" || true
  mkdir -p "${HOME}/.config"
  stow -d "${DOTFILES_DIR}" -t "${HOME}" -R .
}

install_zap() {
  if [[ -f "${HOME}/.local/share/zap/zap.zsh" ]]; then
    echo "Zap is already installed."
    return
  fi
  echo "Installing Zap Zsh plugin manager..."
  zsh <(curl -s https://raw.githubusercontent.com/zap-zsh/zap/master/install.zsh) --branch release-v1
  rm -f "${HOME}/.zshrc"
  mkdir -p "${HOME}/.cache/zsh" "${HOME}/.local/share/zsh/site-functions"
}

install_mise_deps() {
  if command -v mise >/dev/null 2>&1; then
    echo "Installing mise tools"
    (cd "${DOTFILES_DIR}/.config/mise" && mise install --yes)
  fi
}

main() {
  local os
  os="$(detect_os)"
  export DOTFILES_OS="${os}"
  echo "Bootstrapping dotfiles: shared + os/${os}"

  stow_link
  install_zap
  install_mise_deps

  if [[ -x "${DOTFILES_DIR}/os/${os}/bootstrap.sh" ]]; then
    "${DOTFILES_DIR}/os/${os}/bootstrap.sh"
  else
    echo "No os/${os}/bootstrap.sh; shared setup complete."
  fi
}

main "$@"
