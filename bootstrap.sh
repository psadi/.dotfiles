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

install_mise_deps() {
  echo "Installing mise tools"
  (cd "${HOME}/.dotfiles/.config/mise" && mise install --yes)
}

install_os_deps() {
  if ! command -v jq &>/dev/null; then
    sudo pacman -Sy --noconfirm --needed "jq"
  fi

  local install_pkgs=$(jq -r '.pacman.install | unique | sort | join(" ")' < "${HOME}/.dotfiles/packages.json")

  sudo pacman -Syu --noconfirm --needed --quiet $install_pkgs
  install_mise_deps
  sudo pacman -Sc --noconfirm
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

  # Bluetooth config for reliable Xbox controller reconnects:
  # FastConnectable keeps page scan fast, JustWorksRepairing lets the
  # controller re-bond without manual removal if keys drift, and AutoEnable
  # powers the adapter at boot.
  local bt_conf=/etc/bluetooth/main.conf bt_changed=0
  ensure_bt_conf() {
    local key="$1" value="$2"
    if grep -qE "^[[:space:]]*${key}[[:space:]]*=[[:space:]]*${value}[[:space:]]*$" "${bt_conf}" 2>/dev/null; then
      return 0
    fi
    echo "Setting Bluetooth ${key} = ${value}"
    if grep -qE "^[[:space:]]*${key}[[:space:]]*=" "${bt_conf}" 2>/dev/null; then
      sudo sed -i -E "s|^[[:space:]]*${key}[[:space:]]*=.*|${key} = ${value}|" "${bt_conf}"
    else
      sudo sed -i "/^\[General\]/a ${key} = ${value}" "${bt_conf}"
    fi
    bt_changed=1
  }
  if [ -f "${bt_conf}" ]; then
    ensure_bt_conf FastConnectable true
    ensure_bt_conf JustWorksRepairing always
    ensure_bt_conf AutoEnable true
    if [ "${bt_changed}" -eq 1 ]; then
      sudo systemctl restart bluetooth || true
    fi
  fi
}

configure_docker() {
  echo "Configuring Docker"
  # Group membership lets the user talk to the daemon without sudo; it takes
  # effect on the next login.
  sudo usermod -aG docker "${USER}"

  # Containers are managed with docker compose and kept alive by their restart
  # policy, so there is no systemd user unit for them.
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
  # Nautilus: always show the editable location bar (Ctrl+L then Ctrl+C copies path)
  gsettings set org.gnome.nautilus.preferences always-use-location-entry true || true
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
  # CPU governor/EPP/platform profile are managed by power-profiles-daemon
  # via cpu-boost (AC: balanced, battery: power-saver); don't hardcode
  # powersave here or it overrides the AC profile after every bootstrap.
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

  # CPU boost + power profile by power source (AC: balanced, battery:
  # power-saver). Install to /usr/local/bin so udev does not depend on
  # $HOME being available during early boot.
  sudo install -Dm755 "${HOME}/.local/bin/cpu-boost" /usr/local/bin/cpu-boost
  sudo tee /etc/udev/rules.d/60-cpu-boost.rules >/dev/null <<'EOF'
# Apply AC/battery CPU boost + power profile on power source changes.
SUBSYSTEM=="power_supply", KERNEL=="AC", ACTION=="add|change", RUN+="/usr/local/bin/cpu-boost"
EOF
  sudo udevadm control --reload-rules
  sudo udevadm trigger --subsystem-match=power_supply

  # Re-apply the policy at boot after power-profiles-daemon is ready.
  sudo tee /etc/systemd/system/power-profile-auto.service >/dev/null <<'EOF'
[Unit]
Description=Auto-select power profile (AC balanced / battery power-saver)
After=power-profiles-daemon.service
Wants=power-profiles-daemon.service

[Service]
Type=oneshot
ExecStart=/usr/local/bin/cpu-boost
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
EOF
  sudo systemctl daemon-reload
  sudo systemctl enable --now power-profile-auto.service || true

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

  # Apply the current AC/battery policy immediately (AC: balanced,
  # battery: power-saver).
  sudo /usr/local/bin/cpu-boost || true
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

# Main execution flow
clone_dotfiles
install_os_deps
install_zap
configure_user_shell
configure_font
configure_theme
configure_gsettings
configure_default_apps
stow_link
# Render the active look (Kanagawa by default) into every app config.
if command -v look >/dev/null 2>&1; then
  look refresh --no-reload || echo "look refresh failed; continuing"
fi
configure_login
configure_power_tweaks
configure_afk_server
configure_docker
configure_systemd_services
configure_power_key
configure_io_scheduler
general_system_tweaks
configure_fstab
