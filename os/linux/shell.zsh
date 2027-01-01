# Linux-specific zsh environment
# Shared environment lives in ~/.dotfiles/.zshenv; keep platform-only tweaks here.

# User-local binaries
if [[ -d "${HOME}/.local/bin" ]]; then
  export PATH="${HOME}/.local/bin:${PATH}"
fi
