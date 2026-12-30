#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# PTC SmartVoice Auto-PA — Portable Lightweight Master Installer (Armbian/Debian 12)
# - Armbian-safe 256MB ZRAM compressed swap (skips if /dev/zram* already active)
# - Conditional Always-On Wi-Fi (autoconnect, powersave OFF, no AP, 30s Watchdog)
# - Lean ARMv7 install via requirements-master-lite.txt + piwheels.org
# - Headless systemd auto-start (no login required, DISPATCH_ONLY=true)
# - Preserves existing .env secrets unless --force-env is passed
# - Board-neutral Tailscale Funnel (wss://ptc-master.<tailnet>.ts.net:443 -> :8000)
# ==============================================================================

NODE_TOKEN=""
WIFI_SSID=""
WIFI_PASS=""
WIFI_IFACE="wlan0"
TS_AUTHKEY=""
TS_HOSTNAME="ptc-master"
APP_DIR="/opt/orangepi-pa"
ADMIN_USER="admin"
ADMIN_PASS=""
PA_API_KEY=""
SAMPLE_RATE="22050"
ZRAM_MB="256"
FORCE_ENV="false"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --token)
      NODE_TOKEN="$2"
      shift 2
      ;;
    --wifi-ssid)
      WIFI_SSID="$2"
      shift 2
      ;;
    --wifi-pass)
      WIFI_PASS="$2"
      shift 2
      ;;
    --wifi-iface)
      WIFI_IFACE="$2"
      shift 2
      ;;
    --ts-authkey)
      TS_AUTHKEY="$2"
      shift 2
      ;;
    --ts-hostname)
      TS_HOSTNAME="$2"
      shift 2
      ;;
    --app-dir)
      APP_DIR="$2"
      shift 2
      ;;
    --admin-user)
      ADMIN_USER="$2"
      shift 2
      ;;
    --admin-pass)
      ADMIN_PASS="$2"
      shift 2
      ;;
    --api-key)
      PA_API_KEY="$2"
      shift 2
      ;;
    --sample-rate)
      SAMPLE_RATE="$2"
      shift 2
      ;;
    --zram-mb)
      ZRAM_MB="$2"
      shift 2
      ;;
    --force-env)
      FORCE_ENV="true"
      shift 1
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 1
      ;;
  esac
done

if [[ -z "$NODE_TOKEN" && ! -f "${APP_DIR}/.env" ]]; then
  echo "Usage: sudo bash install_master_lite.sh --token <NODE_TOKEN> [--wifi-ssid <SSID> --wifi-pass <PASS>] [--ts-authkey <KEY>] [--force-env]" >&2
  exit 1
fi

echo "[1/5] Configuring timezone (Asia/Bangkok) and freeing legacy services..."
timedatectl set-timezone Asia/Bangkok 2>/dev/null || true
# A new board starts with a wrong clock, and then every https download fails
timedatectl set-ntp true 2>/dev/null || true
for _ in $(seq 1 15); do [[ "$(date +%Y)" -ge 2026 ]] && break; sleep 2; done

# Stop & disable unused legacy services (frees ~180MB RAM on 512MB boards)
for legacy_svc in lightdm xrdp apache2 mariadb ptc-smartvoice-child.service; do
  systemctl disable --now "$legacy_svc" 2>/dev/null || true
done

# Detect if system Python >= 3.10 (Armbian 12/13) or legacy (< 3.10, e.g. Debian 9 Stretch)
USE_STANDALONE="false"
PY_BIN="$(command -v python3 || true)"
if [[ -z "$PY_BIN" ]] || ! "$PY_BIN" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
  USE_STANDALONE="true"
fi

if [[ "$USE_STANDALONE" == "true" ]]; then
  echo "  -> Legacy OS detected (Python < 3.10): installing Standalone Python 3.11.18 + Static FFmpeg 7.x..."
  if [[ ! -x /opt/python311/bin/python3.11 ]]; then
    mkdir -p /tmp/ptc_standalone
    curl -fL --retry 2 --connect-timeout 15 -o /tmp/ptc_standalone/py311.tar.gz \
      "https://github.com/astral-sh/python-build-standalone/releases/download/20261208/cpython-3.11.18+20261208-armv7-unknown-linux-gnueabihf-install_only_stripped.tar.gz"
    tar -xzf /tmp/ptc_standalone/py311.tar.gz -C /tmp/ptc_standalone
    rm -rf /opt/python311
    mv /tmp/ptc_standalone/python /opt/python311
    rm -rf /tmp/ptc_standalone
  fi
  PY_BIN="/opt/python311/bin/python3.11"

  if ! command -v ffmpeg >/dev/null 2>&1; then
    mkdir -p /tmp/ptc_ff
    curl -fL --retry 2 --connect-timeout 15 -o /tmp/ptc_ff/ffmpeg.tar.xz \
      "https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-armhf-static.tar.xz"
    tar -xJf /tmp/ptc_ff/ffmpeg.tar.xz --strip-components=1 -C /tmp/ptc_ff --wildcards '*/ffmpeg'
    install -m 0755 /tmp/ptc_ff/ffmpeg /usr/local/bin/ffmpeg
    rm -rf /tmp/ptc_ff
  fi
else
  export DEBIAN_FRONTEND=noninteractive
  # A new system updates itself on the first start and holds the package lock meanwhile
  apt-get -o DPkg::Lock::Timeout=600 update -qq
  apt-get -o DPkg::Lock::Timeout=600 install -y -qq python3 python3-venv python3-pip ffmpeg curl sqlite3 >/dev/null
  apt-get -o DPkg::Lock::Timeout=600 install -y -qq wireless-tools iw >/dev/null || true
fi

if ! command -v ffmpeg >/dev/null 2>&1; then
  echo "ERROR: ffmpeg failed to install" >&2
  exit 1
fi

echo "[2/5] Configuring ZRAM ${ZRAM_MB}MB compressed swap (Armbian-safe)..."
cat >/usr/local/bin/ptc-zram-setup.sh <<EOF
#!/usr/bin/env bash
set -euo pipefail
ZRAM_BYTES=\$(( ${ZRAM_MB} * 1024 * 1024 ))
# Skip if Armbian or another service already configured any /dev/zram* swap
if swapon --show=NAME 2>/dev/null | grep -q '/dev/zram'; then
  exit 0
fi
modprobe zram num_devices=1 || true
if [[ ! -b /dev/zram0 ]]; then
  exit 0
fi
swapoff /dev/zram0 2>/dev/null || true
echo 1 > /sys/block/zram0/reset 2>/dev/null || true
if grep -qw lz4 /sys/block/zram0/comp_algorithm 2>/dev/null; then
  echo lz4 > /sys/block/zram0/comp_algorithm || true
elif grep -qw lzo /sys/block/zram0/comp_algorithm 2>/dev/null; then
  echo lzo > /sys/block/zram0/comp_algorithm || true
fi
echo "\${ZRAM_BYTES}" > /sys/block/zram0/disksize
mkswap /dev/zram0 >/dev/null
swapon -p 100 /dev/zram0
EOF
chmod +x /usr/local/bin/ptc-zram-setup.sh

cat >/etc/systemd/system/ptc-zram.service <<'EOF'
[Unit]
Description=PTC SmartVoice ZRAM 256MB Swap
After=local-fs.target

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/local/bin/ptc-zram-setup.sh

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable --now ptc-zram.service || true

echo "[3/5] Configuring Always-On Wi-Fi (conditional on ${WIFI_IFACE})..."
if ip link show "${WIFI_IFACE}" >/dev/null 2>&1; then
  for ap_svc in hostapd create_ap dnsmasq-ap; do
    systemctl disable --now "$ap_svc" 2>/dev/null || true
  done

  mkdir -p /etc/NetworkManager/conf.d
  cat >/etc/NetworkManager/conf.d/99-ptc-wifi-powersave-off.conf <<'EOF'
[connection]
wifi.powersave = 2
EOF

  iwconfig "${WIFI_IFACE}" power off 2>/dev/null || true
  iw dev "${WIFI_IFACE}" set power_save off 2>/dev/null || true

  if [[ -n "$WIFI_SSID" ]]; then
    if command -v nmcli >/dev/null 2>&1 && systemctl is-active --quiet NetworkManager 2>/dev/null; then
      CONN_NAME="ptc-wifi-always-on"
      nmcli con delete "$CONN_NAME" >/dev/null 2>&1 || true
      if [[ -n "$WIFI_PASS" ]]; then
        nmcli con add type wifi ifname "${WIFI_IFACE}" con-name "$CONN_NAME" ssid "$WIFI_SSID" \
          802-11-wireless.mode infrastructure \
          wifi-sec.key-mgmt wpa-psk wifi-sec.psk "$WIFI_PASS" \
          connection.permissions "" \
          connection.autoconnect yes \
          connection.autoconnect-priority 100 \
          connection.autoconnect-retries 0 \
          802-11-wireless.powersave 2 >/dev/null
      else
        nmcli con add type wifi ifname "${WIFI_IFACE}" con-name "$CONN_NAME" ssid "$WIFI_SSID" \
          802-11-wireless.mode infrastructure \
          connection.permissions "" \
          connection.autoconnect yes \
          connection.autoconnect-priority 100 \
          connection.autoconnect-retries 0 \
          802-11-wireless.powersave 2 >/dev/null
      fi
      nmcli con up "$CONN_NAME" >/dev/null 2>&1 || true
    else
      mkdir -p /etc/wpa_supplicant /etc/network/interfaces.d
      cat >/etc/wpa_supplicant/wpa_supplicant.conf <<EOF
ctrl_interface=DIR=/var/run/wpa_supplicant GROUP=netdev
update_config=1
country=TH

network={
    ssid="${WIFI_SSID}"
    psk="${WIFI_PASS}"
    scan_ssid=1
    priority=100
}
EOF
      chmod 600 /etc/wpa_supplicant/wpa_supplicant.conf
      cat >/etc/network/interfaces.d/99-ptc-wifi <<EOF
allow-hotplug ${WIFI_IFACE}
auto ${WIFI_IFACE}
iface ${WIFI_IFACE} inet dhcp
    wpa-conf /etc/wpa_supplicant/wpa_supplicant.conf
    wireless-power off
EOF
      wpa_cli -i "${WIFI_IFACE}" reconfigure 2>/dev/null || true
    fi
  fi

  if systemctl is-active --quiet NetworkManager 2>/dev/null; then
    systemctl reload NetworkManager 2>/dev/null || true
  fi

  cat >/usr/local/bin/ptc-wifi-watchdog.sh <<EOF
#!/usr/bin/env bash
IFACE="${WIFI_IFACE}"
iwconfig "\$IFACE" power off 2>/dev/null || true
iw dev "\$IFACE" set power_save off 2>/dev/null || true

GW="\$(ip route show default dev "\$IFACE" 2>/dev/null | awk 'NR==1{print \$3}')"
if [[ -n "\$GW" ]] && ping -c 1 -W 2 "\$GW" >/dev/null 2>&1; then
  exit 0
fi

logger -t ptc-wifi-watchdog "Wi-Fi link/gateway check failed on \$IFACE; attempting reconnect"
if command -v nmcli >/dev/null 2>&1 && systemctl is-active --quiet NetworkManager 2>/dev/null; then
  nmcli radio wifi on 2>/dev/null || true
  nmcli dev set "\$IFACE" autoconnect yes 2>/dev/null || true
  nmcli con up ptc-wifi-always-on 2>/dev/null || nmcli dev connect "\$IFACE" 2>/dev/null || true
else
  wpa_cli -i "\$IFACE" reconnect 2>/dev/null || true
  ifdown "\$IFACE" 2>/dev/null || true
  ifup "\$IFACE" 2>/dev/null || true
fi
EOF
  chmod +x /usr/local/bin/ptc-wifi-watchdog.sh

  cat >/etc/systemd/system/ptc-wifi-watchdog.service <<'EOF'
[Unit]
Description=PTC SmartVoice Always-On Wi-Fi Watchdog
After=network.target

[Service]
Type=oneshot
ExecStart=/usr/local/bin/ptc-wifi-watchdog.sh
EOF

  cat >/etc/systemd/system/ptc-wifi-watchdog.timer <<'EOF'
[Unit]
Description=Run PTC SmartVoice Wi-Fi Watchdog every 30s

[Timer]
OnBootSec=30s
OnUnitActiveSec=30s
AccuracySec=5s

[Install]
WantedBy=timers.target
EOF

  systemctl daemon-reload
  systemctl enable --now ptc-wifi-watchdog.timer
else
  echo "  -> Interface ${WIFI_IFACE} not present (wired/Ethernet host); skipping Wi-Fi watchdog."
fi

echo "[4/5] Configuring PTC SmartVoice Lightweight Master (${APP_DIR})..."
mkdir -p "${APP_DIR}" /var/lib/orangepi-pa/audio_cache

if [[ ! -d "${APP_DIR}/.venv" ]]; then
  "$PY_BIN" -m venv "${APP_DIR}/.venv"
fi

REQ_FILE="${APP_DIR}/requirements-master-lite.txt"
if [[ ! -f "$REQ_FILE" ]]; then
  REQ_FILE="${APP_DIR}/requirements.txt"
fi
if [[ -f "$REQ_FILE" ]]; then
  "${APP_DIR}/.venv/bin/pip" install --no-cache-dir -q \
    --extra-index-url https://www.piwheels.org/simple \
    -r "$REQ_FILE"
  if [[ "$USE_STANDALONE" == "true" ]]; then
    # Ensure GLIBC 2.17-compatible manylinux2014_armv7l wheel for Debian 9 Stretch
    "${APP_DIR}/.venv/bin/pip" install --no-cache-dir -q --force-reinstall --no-deps \
      --index-url https://pypi.org/simple --only-binary=:all: pydantic-core
  fi
fi

if [[ ! -f "${APP_DIR}/.env" || "$FORCE_ENV" == "true" ]]; then
  if [[ -z "$PA_API_KEY" ]]; then
    PA_API_KEY="$("$PY_BIN" -c 'import secrets; print(secrets.token_hex(24))')"
  fi
  if [[ -z "$ADMIN_PASS" ]]; then
    ADMIN_PASS="Ptc-$("$PY_BIN" -c 'import secrets; print(secrets.token_hex(6))')"
  fi
  SESSION_SECRET="$("$PY_BIN" -c 'import secrets; print(secrets.token_hex(24))')"

  cat >"${APP_DIR}/.env" <<EOF
NODE_ROLE=master
DISPATCH_ONLY=true
TTS_MAX_CONCURRENCY=1
NODE_AUDIO_SAMPLE_RATE=${SAMPLE_RATE}
NODE_TOKEN=${NODE_TOKEN}
PA_API_KEY=${PA_API_KEY}
ADMIN_USERNAME=${ADMIN_USER}
ADMIN_PASSWORD=${ADMIN_PASS}
SESSION_SECRET=${SESSION_SECRET}
TAILSCALE_HOSTNAME=${TS_HOSTNAME}
EOF
  chmod 600 "${APP_DIR}/.env"
else
  echo "  -> Preserving existing ${APP_DIR}/.env (pass --force-env to overwrite)"
fi

cat >/etc/systemd/system/ptc-smartvoice-master.service <<EOF
[Unit]
Description=PTC SmartVoice Auto-PA Lightweight Master
After=network-online.target ptc-zram.service
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=${APP_DIR}
EnvironmentFile=${APP_DIR}/.env
ExecStart=${APP_DIR}/.venv/bin/python -m uvicorn app.api.main:app --host 0.0.0.0 --port 8000 --workers 1 --no-access-log
ExecStopPost=/bin/sh -c 'if [ -n "\${RELAY_GPIO_PIN:-}" ] && command -v gpio-ctrl >/dev/null 2>&1; then gpio-ctrl "\${RELAY_GPIO_PIN}" off 2>/dev/null || true; fi'
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable --now ptc-smartvoice-master.service

# Some systems come with a firewall that blocks the web page and the speaker boards
if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q '^Status: active'; then
  ufw allow 22/tcp >/dev/null || true
  ufw allow 8000/tcp >/dev/null || true
fi

echo "[5/5] Configuring Tailscale Funnel (:443 -> :8000)..."
if ! command -v tailscale >/dev/null 2>&1; then
  # The college works without the internet link, so a failure here must not fail the installation
  curl -fsSL https://tailscale.com/install.sh | sh || echo "TAILSCALE_SKIPPED"
fi
if command -v tailscale >/dev/null 2>&1; then
  systemctl enable --now tailscaled || true
  if [[ -n "$TS_AUTHKEY" ]]; then
    tailscale up --authkey="${TS_AUTHKEY}" --hostname="${TS_HOSTNAME}" || echo "TAILSCALE_SKIPPED"
  fi
  timeout 10 tailscale funnel --bg 8000 </dev/null || true
  TS_DNS="$(tailscale status --json 2>/dev/null | "$PY_BIN" -c 'import json,sys; d=json.load(sys.stdin); print((d.get("Self") or {}).get("DNSName","").rstrip("."))' 2>/dev/null || true)"
  if [[ -n "$TS_DNS" ]]; then
    echo "FUNNEL_URL=https://${TS_DNS}"
  fi
fi

if [[ -f "${APP_DIR}/.env" ]]; then
  echo "============================================================"
  echo "  PTC SmartVoice Master Credentials (${APP_DIR}/.env)"
  echo "============================================================"
  for k in ADMIN_USERNAME ADMIN_PASSWORD PA_API_KEY NODE_TOKEN; do
    val="$(grep -m1 "^${k}=" "${APP_DIR}/.env" | cut -d= -f2- || true)"
    if [[ -n "$val" ]]; then
      if [[ "$k" == "ADMIN_USERNAME" ]]; then
        echo "${k}=${val}"
      else
        echo "${k}=[REDACTED]"
      fi
    else
      echo "${k}=[EMPTY]"
    fi
  done
  echo "============================================================"
fi

echo "MASTER_LITE_OK"
