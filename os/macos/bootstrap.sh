#!/usr/bin/env bash
# vim: ft=bash sw=2 ts=2 et
#
# macOS layer: Homebrew packages + platform files.

set -euo pipefail

DOTFILES_DIR="${HOME}/.dotfiles"
OS_DIR="${DOTFILES_DIR}/os/macos"

install_homebrew() {
  if ! command -v brew >/dev/null 2>&1; then
    echo "Installing Homebrew..."
    /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
  fi
}

install_brew_packages() {
  brew install stow git neovim mise ripgrep fd fzf zoxide bat eza git-delta gh \
    starship jq yq wget curl tmux || true
}

install_homebrew
install_brew_packages

if command -v stow >/dev/null 2>&1; then
  stow -d "${OS_DIR}" -t "${HOME}" -R .
fi
