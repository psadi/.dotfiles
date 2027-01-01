# os/wsl

WSL(2) layer for the shared dotfiles:

- `bootstrap.sh` links WSL-specific files and reuses the generic Linux layer
  (systemd user units) when systemd is enabled.
- `shell.zsh` holds WSL-only shell tweaks (Windows interop, XDG runtime dir).

Enable systemd in WSL by adding this to `/etc/wsl.conf` and running
`wsl --shutdown` from Windows:

```ini
[boot]
systemd=true
```
