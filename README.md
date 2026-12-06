# psadi/.dotfiles

Niri (Wayland) desktop for Arch/CachyOS — Kanagawa theme, Geist fonts, Waybar,
fuzzel, foot, Nautilus, Docker for containers, and the AUR via paru.

## Bootstrap

```sh
git clone https://github.com/psadi/.dotfiles.git ~/.dotfiles
cd ~/.dotfiles
./bootstrap.sh
```

`bootstrap.sh` installs packages from `packages.json` with `pacman`, bootstraps
`paru` and installs the `aur` packages, enables Docker, installs Geist and
GeistMono Nerd Font from their upstream releases, applies the Kanagawa theme,
and links the dotfiles with GNU Stow.

Key binds: `Super+Enter` opens foot, `Super+Shift+N` opens Nautilus, `Super+Escape`
opens the niri menu.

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
- **Hermes:** `hermes-run` starts the pinned gateway container on loopback only,
  with a 60s stop timeout so SQLite flushes before shutdown/update.
- Daily charge cap is 75/80%; use `battery-charge-limit full` before travel.
