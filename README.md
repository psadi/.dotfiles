# psadi/.dotfiles

OS-aware dotfiles: a shared layer for portable tools plus per-OS layers.

## Branches

| Branch | Contents |
|---|---|
| `main` | Shared, cross-platform setup (zsh, git, nvim, opencode, mise, ghostty, fonts, pip) + minimal OS layers (`os/linux`, `os/wsl`, `os/macos`). |
| `arch` | Full Arch/CachyOS niri desktop: niri, waybar, foot, fuzzel, mako, look, ly, systemd units, niri scripts, themes, `packages.json`, full `bootstrap.sh`. |

## Layout (`main`)

```
.zshenv                 shared env + OS detection (DOTFILES_OS)
bootstrap.sh            OS-aware dispatcher
.config/                shared tool configs
  zsh/ git/ nvim/ opencode/ mise/ ghostty/ fontconfig/ pip/
os/
  linux/                generic Linux layer (systemd user units, shell tweaks)
  wsl/                  WSL layer (Windows interop, systemd note)
  macos/                macOS layer (Homebrew + PATH)
```

`.zshenv` detects `linux`, `wsl`, or `macos` and sources
`os/$DOTFILES_OS/shell.zsh` if present.

## Bootstrap

```sh
git clone https://github.com/psadi/.dotfiles.git ~/.dotfiles
cd ~/.dotfiles
./bootstrap.sh
```

The dispatcher:
1. stows the shared `.config` packages,
2. installs Zap (zsh plugin manager) and mise tools when available,
3. runs `os/<detected-os>/bootstrap.sh` for platform-specific setup.

On WSL, enable systemd in `/etc/wsl.conf` (`[boot]\nsystemd=true`) and run
`wsl --shutdown` once for user services.

### Arch / CachyOS niri desktop

The full desktop setup lives on the `arch` branch:

```sh
cd ~/.dotfiles
git checkout arch
./bootstrap.sh
```
