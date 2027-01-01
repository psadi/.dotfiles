# os/linux

Generic Linux layer for the shared dotfiles:

- `bootstrap.sh` links Linux-only files and refreshes systemd user units.
- `shell.zsh` holds Linux-only shell environment.
- `.config/systemd/user/opencode.service` runs the shared OpenCode server.

Desktop / distro-specific configuration (niri, waybar, foot, look, ...) is kept
on the `arch` branch.
