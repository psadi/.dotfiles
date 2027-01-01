# WSL-specific zsh environment
# Shared environment lives in ~/.dotfiles/.zshenv; keep platform-only tweaks here.

# Windows interop helpers (PowerShell / Windows binaries are on PATH in WSL).
if [[ -d "/mnt/c/Windows/System32" ]]; then
  export BROWSER="${BROWSER:-wslview}"
fi

# XDG runtime dir fallback for tools that expect it.
if [[ -z "${XDG_RUNTIME_DIR:-}" && -d "/run/user/$(id -u)" ]]; then
  export XDG_RUNTIME_DIR="/run/user/$(id -u)"
fi
