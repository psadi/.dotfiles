#!/usr/bin/env bash
# vim: ft=bash sw=2 ts=2 et

export HISTIGNORE='*sudo -S*'

echo "Bootstrapping your system (niri desktop)"

# Validate sudo access
read -rs -p "Enter your sudo password: " SUDO_PASSWORD
echo "${SUDO_PASSWORD}" | sudo -S -v &>/dev/null || {
  echo "Error: Invalid sudo password or no sudo privileges."
  exit 1
}

set -euox pipefail

install_python_deps() {
  echo "Installing Python3 Dependencies"
  python3 -m pip install --upgrade --no-cache-dir --break-system-packages --no-warn-script-location pip ansible jmespath pynvim
}

install_mise_deps() {
  echo "Installing mise tools"
  (cd "${HOME}/.dotfiles/.config/mise" && mise install --yes)
}

install_os_deps() {
  if ! command -v jq &>/dev/null; then
    sudo pacman -Sy --noconfirm --needed "jq"
  fi

  local install_pkgs=$(jq -r '.pacman.install | unique | sort | join(" ")' < "${HOME}/.dotfiles/packages.json")
  # Only remove packages that are actually installed (pacman aborts on missing targets).
  local remove_pkgs=$(jq -r '.pacman.remove[]' < "${HOME}/.dotfiles/packages.json" |
    while read -r p; do pacman -Qq "$p" &>/dev/null && printf '%s ' "$p"; done)

  sudo pacman -Syu --noconfirm --needed --quiet $install_pkgs
  install_mise_deps
  sudo pacman -Sc --noconfirm
  if [ -n "${remove_pkgs// /}" ]; then
    sudo pacman -Rns --noconfirm $remove_pkgs || true
  fi
}

install_aur_deps() {
  echo "Installing AUR packages"
  # paru is the AUR helper and has to be bootstrapped from source before it
  # can install anything else (AUR has no repository to enable).
  if ! command -v paru &>/dev/null; then
    local tmp
    tmp="$(mktemp -d)"
    trap 'rm -rf "${tmp}"' RETURN
    echo "Bootstrapping paru (AUR helper)"
    git clone --depth 1 https://aur.archlinux.org/paru-bin.git "${tmp}/paru-bin"
    sudo -S -v <<< "${SUDO_PASSWORD}" &>/dev/null
    (cd "${tmp}/paru-bin" && makepkg -si --noconfirm)
  fi

  local install_pkgs=$(jq -r '.aur.install // [] | unique | sort | join(" ")' < "${HOME}/.dotfiles/packages.json")
  if [ -n "${install_pkgs// /}" ]; then
    # Refresh the sudo timestamp so paru's pacman calls don't prompt mid-run.
    sudo -S -v <<< "${SUDO_PASSWORD}" &>/dev/null
    paru -S --noconfirm --needed --quiet $install_pkgs
  fi
}

clone_dotfiles() {
  local DOTFILES_DIR="${HOME}/.dotfiles"
  if [[ -d "${DOTFILES_DIR}" ]]; then
    echo "Updating psadi/.dotfiles"
    (cd "${DOTFILES_DIR}" && git pull)
  else
    echo "Cloning psadi/.dotfiles"
    git clone https://github.com/psadi/.dotfiles.git "${DOTFILES_DIR}"
  fi
}

configure_user_shell() {
  sudo chsh -s /usr/bin/zsh "${USER}"
}

configure_systemd_services() {
  local system_services=(
    docker
    ufw
    bluetooth
    NetworkManager
    tailscaled
    power-profiles-daemon
    ananicy-cpp
    limine-snapper-sync
    panel-power
    snapper-cleanup.timer
    snapper-boot.timer
  )

  local user_services=(
    syncthing
    hyprpolkitagent
  )

  for service in "${system_services[@]}"; do
    sudo systemctl enable --now "${service}" || true
  done
  for service in "${user_services[@]}"; do
    systemctl --user enable --now "${service}" || true
  done

  # Enable Fast Connectable for instant Bluetooth reconnection after boot
  if ! grep -q "FastConnectable=true" /etc/bluetooth/main.conf 2>/dev/null; then
    echo "Enabling Bluetooth Fast Connectable..."
    sudo sed -i '/^\[General\]/a FastConnectable=true' /etc/bluetooth/main.conf
    sudo systemctl restart bluetooth
  fi
}

configure_docker() {
  echo "Configuring Docker"
  # Group membership lets the user talk to the daemon without sudo; it takes
  # effect on the next login.
  sudo usermod -aG docker "${USER}"

  # Containers are managed with docker compose and kept alive by their restart
  # policy, so there is no systemd user unit for them. Start the headroom proxy
  # once if the daemon is already reachable (it isn't right after the first
  # usermod, before the group change is picked up by a new login).
  if docker info &>/dev/null && [ -f "${HOME}/.dotfiles/headroom/docker-compose.yml" ]; then
    (cd "${HOME}/.dotfiles/headroom" && docker compose up -d)
  fi
}

configure_firecrawl() {
  echo "Configuring self-hosted Firecrawl"

  # opencode's firecrawl MCP server talks to the API this stack publishes on
  # 127.0.0.1:3002 (see ~/.config/opencode/opencode.jsonc). The stack lives in
  # the dotfiles repo: stacks/firecrawl/ (vendored upstream compose + prebuilt
  # override, both tracked). Upgrades are deliberate: bump the vendored
  # compose/image tags, then `firecrawl-stack up`.
  cat > "${HOME}/.local/bin/firecrawl-stack" <<'EOF'
#!/usr/bin/env bash
# firecrawl-stack - manage the self-hosted Firecrawl stack (dotfiles repo).
#
#   firecrawl-stack up      # start (prebuilt images, no local build)
#   firecrawl-stack ps      # status
#   firecrawl-stack logs -f api
#   firecrawl-stack down    # stop and remove containers
#
# Compose:  ~/.dotfiles/stacks/firecrawl/compose.yaml (vendored upstream)
# Override: ~/.dotfiles/stacks/firecrawl/prebuilt.override.yaml (prebuilt
#           images, loopback-only API on 127.0.0.1:3002, restart policies).
# The self-hosted API has no authentication: never expose 3002 off-loopback.
set -euo pipefail

STACK_DIR="${FIRECRAWL_STACK:-$HOME/.dotfiles/stacks/firecrawl}"
COMPOSE_FILE="$STACK_DIR/compose.yaml"
OVERRIDE="$STACK_DIR/prebuilt.override.yaml"
[ -f "$COMPOSE_FILE" ] || { echo "firecrawl-stack: missing $COMPOSE_FILE" >&2; exit 1; }

compose() {
  docker compose --project-directory "$STACK_DIR" -f "$COMPOSE_FILE" -f "$OVERRIDE" "$@"
}

case "${1:-}" in
  up)
    shift
    compose up -d --no-build "$@"
    ;;
  ""|-h|--help|help)
    sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'
    ;;
  *)
    compose "$@"
    ;;
esac
EOF
  chmod +x "${HOME}/.local/bin/firecrawl-stack"

  if docker info &>/dev/null; then
    "${HOME}/.local/bin/firecrawl-stack" up
  fi
}

configure_headroom_stack() {
  echo "Configuring Headroom stack"

  # Proxy on 127.0.0.1:8787, long-running MCP endpoint on
  # http://127.0.0.1:8788/mcp (clients point there instead of spawning a
  # container per session). Compose lives in the dotfiles repo:
  # stacks/headroom/compose.yaml (tracked, no secrets).
  cat > "${HOME}/.local/bin/headroom-stack" <<'EOF'
#!/usr/bin/env bash
# headroom-stack - manage the Headroom proxy/MCP pair (dotfiles repo).
#
#   headroom-stack up | ps | logs | restart | stop | down
#
# Compose: ~/.dotfiles/stacks/headroom/compose.yaml
# Proxy:  127.0.0.1:8787   MCP endpoint: http://127.0.0.1:8788/mcp
set -euo pipefail

COMPOSE_FILE="${HEADROOM_COMPOSE:-$HOME/.dotfiles/stacks/headroom/compose.yaml}"
[ -f "$COMPOSE_FILE" ] || { echo "headroom-stack: missing $COMPOSE_FILE" >&2; exit 1; }
PROJECT_DIR="$(dirname "$COMPOSE_FILE")"

compose() {
  docker compose --project-directory "$PROJECT_DIR" -f "$COMPOSE_FILE" "$@"
}

case "${1:-up}" in
  up)      compose up -d ;;
  ps)      compose ps ;;
  logs)    compose logs -f --tail 100 ;;
  restart) compose restart ;;
  stop)    compose stop ;;
  down)    compose down ;;
  *) echo "usage: headroom-stack [up|ps|logs|restart|stop|down]" >&2; exit 2 ;;
esac
EOF
  chmod +x "${HOME}/.local/bin/headroom-stack"

  if docker info &>/dev/null; then
    "${HOME}/.local/bin/headroom-stack" up
  fi
}

configure_login() {
  # TUI display manager (ly), using the version-controlled config in ~/.config/ly.
  # tty1 conflicts with getty automatically.
  if command -v ly-dm &>/dev/null; then
    echo "Configuring ly login manager"
    sudo mkdir -p /etc/systemd/system/ly@.service.d
    sudo tee /etc/systemd/system/ly@.service.d/override.conf >/dev/null <<EOF
[Service]
ExecStart=
ExecStart=/usr/bin/ly-dm -c ${HOME}/.config/ly
EOF
    sudo systemctl daemon-reload
    sudo systemctl disable gdm 2>/dev/null || true
    sudo systemctl disable 'ly@tty2.service' 2>/dev/null || true
    sudo systemctl enable 'ly@tty1.service' || true
  fi
}

configure_power_key() {
  echo "Configuring power button to open the niri power menu"
  sudo mkdir -p /etc/systemd/logind.conf.d
  printf '[Login]\nHandlePowerKey=ignore\n' | sudo tee /etc/systemd/logind.conf.d/10-power-key.conf >/dev/null
}

install_zap() {
  if [[ -f "${HOME}/.local/share/zap/zap.zsh" ]]; then
    echo "Zap is already installed."
    return
  fi

  echo "Installing Zap Zsh plugin manager..."
  zsh <(curl -s https://raw.githubusercontent.com/zap-zsh/zap/master/install.zsh) --branch release-v1
  rm -f ~/.zshrc
  mkdir -p "$HOME/.cache/zsh"
  mkdir -p "$HOME/.local/share/zsh/site-functions"
}

configure_font() {
  local tmp geist_url nerd_url
  tmp="$(mktemp -d)"
  trap 'rm -rf "${tmp}"' RETURN

  geist_url="https://github.com/vercel/geist-font/releases/download/v1.8.2/geist-font-v1.8.2.zip"
  nerd_url="https://github.com/ryanoasis/nerd-fonts/releases/download/v3.5.1/GeistMono.zip"

  if [ ! -f /usr/share/fonts/geist/Geist-Regular.otf ]; then
    echo "Installing Geist and Geist Mono"
    curl -fsSL "${geist_url}" -o "${tmp}/geist.zip"
    sudo mkdir -p /usr/share/fonts/geist
    sudo unzip -j -o "${tmp}/geist.zip" \
      'geist-font/Geist/otf/*.otf' 'geist-font/GeistMono/otf/*.otf' \
      -d /usr/share/fonts/geist >/dev/null
  fi

  if [ ! -f /usr/share/fonts/geistmono-nerd/GeistMonoNerdFont-Regular.otf ]; then
    echo "Installing GeistMono Nerd Font"
    curl -fsSL "${nerd_url}" -o "${tmp}/nerd.zip"
    sudo mkdir -p /usr/share/fonts/geistmono-nerd
    sudo unzip -j -o "${tmp}/nerd.zip" '*.otf' -d /usr/share/fonts/geistmono-nerd >/dev/null
  fi

  sudo fc-cache -f >/dev/null
}

configure_theme() {
  mkdir -p "${HOME}/.local/share/themes"
  mkdir -p "${HOME}/.local/share/icons"

  local theme_url="https://github.com/Fausto-Korpsvart/Kanagawa-GKT-Theme/archive/refs/heads/master.zip"
  local cursor_url="https://github.com/ful1e5/banana-cursor/releases/download/v2.0.0/Banana.tar.xz"

  # GTK3/GTK4 theme; the -l flag links the GTK4 theme into ~/.config/gtk-4.0
  # so libadwaita/GTK4 apps (and Waybar) pick up Kanagawa too.
  if [ ! -d "${HOME}/.local/share/themes/Kanagawa-Dark" ]; then
    echo "Configuring Theme..."
    curl -sSL "${theme_url}" -o /tmp/Kanagawa-GKT-Theme-main.zip
    unzip -q /tmp/Kanagawa-GKT-Theme-main.zip -d /tmp
    (
      cd /tmp/Kanagawa-GKT-Theme-main/themes
      chmod +x install.sh
      ./install.sh -c dark -l --tweaks macos -d "${HOME}/.local/share/themes"
    )
    rm -rf /tmp/Kanagawa-GKT-Theme-*
  fi

  if [ ! -d "${HOME}/.local/share/icons/Banana" ]; then
    echo "Configuring Banana Cursor..."
    curl -sSL "${cursor_url}" -o /tmp/Banana.tar.xz
    tar -xf /tmp/Banana.tar.xz -C "${HOME}/.local/share/icons"
    rm -rf /tmp/Banana.tar.xz
  fi

  # Legacy cursor search path for apps that don't read XDG_DATA_HOME
  mkdir -p "${HOME}/.icons"
  ln -sfn "${HOME}/.local/share/icons/Banana" "${HOME}/.icons/Banana"
  mkdir -p "${HOME}/.icons/default"
  printf '[Icon Theme]\nInherits=Banana\n' > "${HOME}/.icons/default/index.theme"

  fc-cache -f >/dev/null 2>&1 || true
}

configure_gsettings() {
  # GTK/libadwaita apps (Waybar, gsimplecal, etc.) read these; no GNOME shell needed.
  gsettings set org.gnome.desktop.interface gtk-theme 'Kanagawa-Dark' || true
  gsettings set org.gnome.desktop.interface color-scheme 'prefer-dark' || true
  gsettings set org.gnome.desktop.interface font-name 'Geist 11' || true
  gsettings set org.gnome.desktop.interface document-font-name 'Geist 11' || true
  gsettings set org.gnome.desktop.interface monospace-font-name 'GeistMono Nerd Font 11' || true
  gsettings set org.gnome.desktop.interface cursor-theme 'Banana' || true
  gsettings set org.gnome.desktop.interface show-battery-percentage true || true
  gsettings set org.gnome.desktop.interface icon-theme 'Adwaita' || true
}

configure_default_apps() {
  echo "Configuring default applications"
  xdg-settings set default-web-browser brave-origin.desktop || true
  xdg-mime default brave-origin.desktop x-scheme-handler/http x-scheme-handler/https text/html || true
  # Nautilus as the folder handler (already required by the GNOME portal).
  xdg-mime default org.gnome.Nautilus.desktop inode/directory || true
  update-desktop-database "${HOME}/.local/share/applications" 2>/dev/null || true
}

configure_io_scheduler() {
  local rules_file="/etc/udev/rules.d/60-ioschedulers.rules"
  if [ ! -f "$rules_file" ] || ! grep -q "adios" "$rules_file" 2>/dev/null; then
    echo "Configuring ADIOS I/O scheduler via udev..."
    sudo tee "$rules_file" > /dev/null <<'EOF'
# HDD
ACTION=="add|change", KERNEL=="sd[a-z]*", ATTR{queue/rotational}=="1", \
    ATTR{queue/scheduler}="bfq"

# SSD
ACTION=="add|change", KERNEL=="sd[a-z]*|mmcblk[0-9]*", ATTR{queue/rotational}=="0", \
    ATTR{queue/scheduler}="adios"

# NVMe SSD
ACTION=="add|change", KERNEL=="nvme[0-9]*", ATTR{queue/rotational}=="0", \
    ATTR{queue/scheduler}="adios"
EOF
    sudo udevadm control --reload-rules
    sudo udevadm trigger
  fi
}

general_system_tweaks() {
  # Reference: https://wiki.cachyos.org/configuration/general_system_tweaks
  sudo cpupower frequency-set -g powersave
  echo balance_power | sudo tee /sys/devices/system/cpu/cpu*/cpufreq/energy_performance_preference
  if ! grep -q "active" /sys/devices/system/cpu/amd_pstate/status 2>/dev/null; then
    echo active | sudo tee /sys/devices/system/cpu/amd_pstate/status
  fi
  if [ ! -f /etc/sysctl.d/99-splitlock.conf ] || ! grep -q "kernel.split_lock_mitigate=0" /etc/sysctl.d/99-splitlock.conf; then
    echo 'kernel.split_lock_mitigate=0' | sudo tee /etc/sysctl.d/99-splitlock.conf
  fi
  if ! grep -q "rcutree.enable_rcu_lazy=1" /proc/cmdline; then
    if [ -f /etc/default/limine ]; then
      echo "Enabling RCU Lazy in /etc/default/limine..."
      sudo sed -i '/^KERNEL_CMDLINE\[default\]/ s/"$/ rcutree.enable_rcu_lazy=1"/' /etc/default/limine
    elif [ -f /etc/kernel/cmdline ]; then
      echo "Enabling RCU Lazy in /etc/kernel/cmdline..."
      echo " rcutree.enable_rcu_lazy=1" | sudo tee -a /etc/kernel/cmdline
    else
      echo "Warning: rcutree.enable_rcu_lazy=1 not in kernel cmdline"
    fi
  fi
  for var in /sys/firmware/efi/efivars/db-* /sys/firmware/efi/efivars/KEK-*; do
    if [ -e "$var" ] && lsattr "$var" 2>/dev/null | awk '{print $1}' | grep -q "i"; then
      sudo chattr -i "$var" 2>/dev/null
    fi
  done
}

configure_power_tweaks() {
  echo "Configuring battery/power tweaks"

  # CPU boost off on battery, on with AC. Install to /usr/local/bin so udev
  # does not depend on $HOME being available during early boot.
  sudo install -Dm755 "${HOME}/.local/bin/cpu-boost" /usr/local/bin/cpu-boost
  sudo tee /etc/udev/rules.d/60-cpu-boost.rules >/dev/null <<'EOF'
# Toggle CPU boost on AC changes.
SUBSYSTEM=="power_supply", KERNEL=="AC", ACTION=="add|change", RUN+="/usr/local/bin/cpu-boost"
EOF
  sudo udevadm control --reload-rules
  sudo udevadm trigger --subsystem-match=power_supply

  # Audio codec runtime power save
  echo 'options snd_hda_intel power_save=1' | sudo tee /etc/modprobe.d/audio-power.conf >/dev/null

  # AMD panel power savings on every boot
  sudo tee /etc/systemd/system/panel-power.service >/dev/null <<'EOF'
[Unit]
Description=AMD panel power savings
After=multi-user.target

[Service]
Type=oneshot
ExecStart=/bin/sh -c 'for i in /sys/class/drm/*/amdgpu/panel_power_savings; do echo 2 > $i; done'
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
EOF
  sudo systemctl daemon-reload

  # Battery charge threshold
  if [ -e /sys/class/power_supply/BAT0/charge_control_end_threshold ]; then
    if [ -e /sys/class/power_supply/BAT0/charge_control_start_threshold ]; then
      echo 75 | sudo tee /sys/class/power_supply/BAT0/charge_control_start_threshold >/dev/null
    fi
    echo 80 | sudo tee /sys/class/power_supply/BAT0/charge_control_end_threshold >/dev/null
  fi

  # Power profile used on this setup
  busctl set-property net.hadess.PowerProfiles /net/hadess/PowerProfiles \
    net.hadess.PowerProfiles ActiveProfile s power-saver 2>/dev/null || true
}

# AFK server mode: closing the lid keeps the machine running (that is the
# "call it a day" path). Hibernate stays only as UPower's low-battery emergency
# exit (PercentageAction=3). Pings are host-level because Hermes itself is
# frozen when the system hibernates.
configure_afk_server() {
  echo "Configuring AFK server mode (lid close = keep running)"

  # 1. Lid: closing it never sleeps the machine, on AC or battery, docked or not.
  sudo sed -i \
    -e 's/^#\?[[:space:]]*HandleLidSwitch=.*/HandleLidSwitch=ignore/' \
    -e 's/^#\?[[:space:]]*HandleLidSwitchExternalPower=.*/HandleLidSwitchExternalPower=ignore/' \
    -e 's/^#\?[[:space:]]*HandleLidSwitchDocked=.*/HandleLidSwitchDocked=ignore/' \
    /etc/systemd/logind.conf
  # Takes effect after: sudo systemctl restart systemd-logind (or a reboot)

  # 2. battery-notify: direct Telegram ping on power events, independent of
  #    Hermes. Silently no-ops until /etc/battery-notify.env is filled in.
  mkdir -p "${HOME}/.local/bin"
  cat > "${HOME}/.local/bin/battery-notify" <<'EOF'
#!/bin/sh
# Host-level Telegram ping on battery events (works while Hermes is frozen).
# Needs /etc/battery-notify.env: TELEGRAM_BOT_TOKEN=... TELEGRAM_CHAT_ID=...
ENV=/etc/battery-notify.env
[ -r "$ENV" ] && . "$ENV"
[ -n "${TELEGRAM_BOT_TOKEN:-}" ] && [ -n "${TELEGRAM_CHAT_ID:-}" ] || exit 0

CURL=
for c in /usr/bin/curl /usr/sbin/curl; do
  [ -x "$c" ] && CURL=$c && break
done
[ -n "$CURL" ] || exit 0

AC=/sys/class/power_supply/AC/online
CAP=/sys/class/power_supply/BAT0/capacity
[ -r "$AC" ] && [ -r "$CAP" ] || exit 0
ONLINE=$(cat "$AC"); CAP=$(cat "$CAP")
case "$ONLINE" in 0|1) ;; *) exit 0 ;; esac
case "$CAP" in ''|*[!0-9]*) exit 0 ;; esac

# One event at a time; udev can fire AC and BAT0 together.
LOCK=/run/battery-notify.lock
if FLOCK=$(command -v flock 2>/dev/null); then
  exec 9>"$LOCK" 2>/dev/null || exit 0
  "$FLOCK" -n 9 2>/dev/null || exit 0
fi

ST=/run/battery-notify.state
touch "$ST" 2>/dev/null || exit 0
. "$ST"   # LAST_ONLINE, SENT_LOW, SENT_CRIT

msg() {
  "$CURL" -fsS -m 10 -X POST "https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/sendMessage" \
    --data-urlencode "chat_id=${TELEGRAM_CHAT_ID}" --data-urlencode "text=$1" >/dev/null 2>&1 || true
}

if [ "$ONLINE" = 1 ]; then
  [ "${LAST_ONLINE:-0}" = 1 ] || msg "🔌 On AC."
  printf 'LAST_ONLINE=1\nSENT_LOW=0\nSENT_CRIT=0\n' > "$ST"
  exit 0
fi

[ "${LAST_ONLINE:-1}" = 1 ] && msg "⚡ On battery, ${CAP}%."
if [ "$CAP" -le 5 ]; then
  [ "${SENT_CRIT:-0}" = 0 ] && {
    msg "🪫 ${CAP}% — hibernating soon."
    printf 'LAST_ONLINE=0\nSENT_LOW=1\nSENT_CRIT=1\n' > "$ST"
  }
elif [ "$CAP" -le 20 ]; then
  [ "${SENT_LOW:-0}" = 0 ] && {
    msg "🔋 Battery ${CAP}%."
    printf 'LAST_ONLINE=0\nSENT_LOW=1\nSENT_CRIT=0\n' > "$ST"
  }
else
  printf 'LAST_ONLINE=0\n' > "$ST"
fi
exit 0
EOF
  chmod +x "${HOME}/.local/bin/battery-notify"
# udev can fire before /home is mounted; keep the executable on the root fs.
sudo install -Dm755 "${HOME}/.local/bin/battery-notify" /usr/local/bin/battery-notify

  # 3. Fire on every power supply event.
  sudo tee /etc/udev/rules.d/99-battery-notify.rules >/dev/null <<EOF
# Telegram ping on AC/battery changes (AFK server mode).
SUBSYSTEM=="power_supply", KERNEL=="AC|BAT0", ACTION=="add|change", RUN+="/usr/local/bin/battery-notify"
EOF
  sudo udevadm control --reload-rules
  sudo udevadm trigger --subsystem-match=power_supply

  # 4. Env file skeleton — fill once after Hermes Telegram setup, keep secret.
  if [ ! -f /etc/battery-notify.env ]; then
    sudo tee /etc/battery-notify.env >/dev/null <<'EOF'
# Copy from ~/.hermes/.env after Hermes Telegram setup:
#   TELEGRAM_BOT_TOKEN=<bot token>
#   TELEGRAM_CHAT_ID=<your id, the value of TELEGRAM_ALLOWED_USERS>
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
EOF
    sudo chmod 600 /etc/battery-notify.env
  fi

  echo "  → logind lid change needs: sudo systemctl restart systemd-logind (or reboot)"
}

stow_link() {
  rm -rf "${HOME}/.profile" "${HOME}/.bash*" || true
  mkdir -p "${HOME}/.config"
  if ! stow -d "${HOME}/.dotfiles" -t "${HOME}" -R .; then
    echo "Stow conflict: move the conflicting files aside and rerun." >&2
    return 1
  fi
}

configure_fstab() {
  local uuid="2eacdb10-9d3c-4557-900c-28fbf40281e7"

  if ! blkid -U "${uuid}" >/dev/null 2>&1; then
    echo "Skipping /mnt/vol-1: UUID ${uuid} is not present on this system"
    return 0
  fi

  if grep -q "${uuid}" /etc/fstab; then
    echo "fstab entry already exists"
  else
    sudo sed -i 's/compress=zstd:1/compress-force=zstd:2,ssd,discard=async,space_cache=v2/' /etc/fstab
    sudo mkdir -p "/mnt/vol-1"
    sudo chown $USER:$USER "/mnt/vol-1"
    echo "UUID=${uuid} /mnt/vol-1 btrfs defaults,noatime,compress-force=zstd:2,ssd,discard=async,space_cache=v2 0 0" | sudo tee -a /etc/fstab
    sudo systemctl daemon-reload
    sudo mount -av || true
  fi
  [ -d /mnt/vol-1/workspace ] && ln -sfn /mnt/vol-1/workspace "$HOME/workspace" || true
  [ -d /mnt/vol-1/Phone ] && ln -sfn /mnt/vol-1/Phone "$HOME/Phone" || true
}

# Nightly Hermes backup: stop (graceful, SQLite flush) → tar → start.
# Root units because the bind mount is root-owned under rootful Docker.
configure_hermes_backup() {
  echo "Configuring nightly Hermes backup (03:00, keep 14)"

  sudo mkdir -p /var/backups/hermes

  sudo tee /usr/local/bin/hermes-backup >/dev/null <<EOF
#!/bin/bash
# Installed by bootstrap.sh — nightly stop→tar→start of the Hermes volume.
set -uo pipefail
HDIR="${HOME}"
[ -d "\$HDIR/.hermes" ] || exit 0
RUNNING=\$(docker inspect -f '{{.State.Running}}' hermes 2>/dev/null || echo false)
[ "\$RUNNING" = true ] && docker stop -t 60 hermes >/dev/null
tar -czf "/var/backups/hermes/hermes-\$(date +%F).tar.gz" -C "\$HDIR" .hermes
RC=\$?
[ "\$RUNNING" = true ] && docker start hermes >/dev/null
cd /var/backups/hermes && ls -1t hermes-*.tar.gz | tail -n +15 | xargs -r rm -f
exit \$RC
EOF
  sudo chmod +x /usr/local/bin/hermes-backup

  sudo tee /etc/systemd/system/hermes-backup.service >/dev/null <<'EOF'
[Unit]
Description=Nightly Hermes volume backup (stop, tar, start)
Requires=docker.service
After=docker.service

[Service]
Type=oneshot
ExecStart=/usr/local/bin/hermes-backup
EOF

  sudo tee /etc/systemd/system/hermes-backup.timer >/dev/null <<'EOF'
[Unit]
Description=Nightly Hermes backup at 03:00

[Timer]
OnCalendar=*-*-* 03:00:00
Persistent=true

[Install]
WantedBy=timers.target
EOF

  sudo systemctl daemon-reload
  sudo systemctl enable --now hermes-backup.timer
}

# Hermes deploy: compose stack in the repo + launcher script.
# Compose file is tracked (stacks/hermes/compose.yaml); secrets live in the
# gitignored stacks/hermes/hermes.env; data in ~/.hermes (nightly backup timer).
configure_hermes_stack() {
  echo "Configuring Hermes compose stack"

  mkdir -p "${HOME}/.dotfiles/stacks/hermes"
  if [ ! -f "${HOME}/.dotfiles/stacks/hermes/hermes.env" ]; then
    cat > "${HOME}/.dotfiles/stacks/hermes/hermes.env" <<'EOF'
# Hermes container environment — GITIGNORED. Fill in, never commit.
# Leave keys commented until you have a real value: an uncommented but empty
# value would shadow the volume's /opt/data/.env (container env wins).

# OpenCode Go — create at opencode.ai/console → Account → Personal API keys
#OPENCODE_GO_API_KEY=oc_sk_...

# Optional knobs:
#HERMES_DASHBOARD=1
EOF
  fi

  cat > "${HOME}/.local/bin/hermes-stack" <<'EOF'
#!/usr/bin/env bash
# hermes-stack - manage the Hermes Agent gateway (dotfiles compose stack).
#
#   hermes-stack up | ps | logs | restart | stop | down
#
# Compose: ~/.dotfiles/stacks/hermes/compose.yaml (tracked)
# Secrets: ~/.dotfiles/stacks/hermes/hermes.env (gitignored)
# Data:    ~/.hermes (mounted at /opt/data; root-owned by the container)
set -euo pipefail

COMPOSE_FILE="${HERMES_COMPOSE:-$HOME/.dotfiles/stacks/hermes/compose.yaml}"
[ -f "$COMPOSE_FILE" ] || { echo "hermes-stack: missing $COMPOSE_FILE" >&2; exit 1; }
PROJECT_DIR="$(dirname "$COMPOSE_FILE")"

compose() {
  docker compose --project-directory "$PROJECT_DIR" -f "$COMPOSE_FILE" "$@"
}

case "${1:-up}" in
  up)      compose up -d ;;
  ps)      compose ps ;;
  logs)    compose logs -f --tail 100 ;;
  restart) compose restart ;;
  stop)    compose stop ;;
  down)    compose down ;;
  *) echo "usage: hermes-stack [up|ps|logs|restart|stop|down]" >&2; exit 2 ;;
esac
EOF
  chmod +x "${HOME}/.local/bin/hermes-stack"
}

# Main execution flow
clone_dotfiles
install_os_deps
install_aur_deps
install_python_deps
install_zap
configure_user_shell
configure_font
configure_theme
configure_gsettings
configure_default_apps
stow_link
configure_login
configure_power_tweaks
configure_afk_server
configure_hermes_backup
configure_docker
configure_firecrawl
configure_headroom_stack
configure_systemd_services
configure_power_key
configure_io_scheduler
general_system_tweaks
configure_fstab
