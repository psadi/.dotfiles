# macOS-specific zsh environment
# Shared environment lives in ~/.dotfiles/.zshenv; keep platform-only tweaks here.

if [[ -d "/opt/homebrew" ]]; then
  eval "$(/opt/homebrew/bin/brew shellenv)"
elif [[ -d "/usr/local/Homebrew" ]]; then
  eval "$(/usr/local/bin/brew shellenv)"
fi
