# psadi/.dotfiles

Niri (Wayland) desktop for Arch/CachyOS — Kanagawa theme, Geist fonts, Waybar,
fuzzel, foot, Nautilus, and rootless Podman (Hermes quadlet) for containers.

## Bootstrap

```sh
git clone https://github.com/psadi/.dotfiles.git ~/.dotfiles
cd ~/.dotfiles
./bootstrap.sh
```

`bootstrap.sh` installs packages from `packages.json` with `pacman`, enables
system services, installs Geist and GeistMono Nerd Font from their upstream
releases, applies the active look (default Kanagawa), and links the dotfiles
with GNU Stow.

Key binds: `Super+Enter` opens foot, `Super+Shift+N` opens Nautilus, `Super+Escape`
opens the niri menu.

## Themes (looks)

The desktop is themed from one token set via `look` (inspired by Regolith's
look system), currently **Poimandres** (from the iTerm2-Color-Schemes palette).
Shipped looks live in `.config/look/looks/` (`graphite`, `kanagawa`,
`gruvbox`, `poimandres`, `catppuccin-mocha`, `tokyonight`); personal looks go
in `~/.local/share/looks/<name>.toml`.

```sh
look list                          # available looks
look set gruvbox                   # switch + reload niri/waybar/mako + restart foot/swaybg
look set kanagawa
look font interface "Geist 12"     # override fonts (persisted)
look font monospace "GeistMono Nerd Font 12"
look font reset all
look doctor                        # verify render, gsettings, niri config, fonts
```

`look refresh` renders fragments consumed by each app: Niri (`look.kdl`),
Waybar (`look.css`), foot, fuzzel, mako, qt6ct, GTK3/GTK4 named colours,
Neovim (`lua/look_palette.lua` via `mini.base16` + lualine), OpenCode
(`themes/look.json`), Ghostty (`themes/look`), ly (`config.ini` from the
`config.ini.in` template + TTY palette), git/delta (`look.gitconfig`), p10k
prompt colours, and the swaylock wallpaper/colours. Tools that follow ANSI
colours (`bat` base16, `eza`, `fzf`, `fastfetch`) inherit the look through the
terminal palette automatically. Add a new look by copying a
TOML under `.config/look/looks/` or `~/.local/share/looks/` and running
`look set <name>`.

Applying a look reloads Niri, Waybar, mako, and restarts the foot server and
swaybg automatically (open foot windows close when the server restarts; set
`LOOK_NO_RESTART_FOOT=1` to skip that). Qt/GTK apps, Ghostty, OpenCode, Neovim
and new shells pick up the new look on next start; ly on next login.

## AFK / power model

The laptop is set up to stay reachable when left alone. `bootstrap.sh`'s
`configure_afk_server` is the source of truth for the generated helpers.

- **Lid close never suspends.** `HandleLidSwitch*` is set to `ignore`.
  `niri-clamshell` locks the console and keeps the tailnet responsive when
  docked/on AC; on battery it stays awake until UPower's emergency action.
- **Battery safety:** UPower warns at 5% and hibernates at 3%
  (`HibernateMode=shutdown`, image in `/swap/swapfile`).
- **Telegram pings:** `battery-notify` (udev) sends AC/battery, 20% and 5%
  messages. Fill `/etc/battery-notify.env` with `TELEGRAM_BOT_TOKEN` and
  `TELEGRAM_CHAT_ID`; until then it is a silent no-op.
- **Hermes:** a rootless Podman quadlet (`hermes.service`, defined in
  `.config/containers/systemd/hermes.container`) runs the pinned gateway
  container on loopback only.
- Daily charge cap is 75/80%; use `battery-charge-limit full` before travel and
  `battery-charge-limit normal` afterwards.
