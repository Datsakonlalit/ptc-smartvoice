#!/usr/bin/env bash
set -euo pipefail

ZONE=""
MASTER=""
TOKEN=""
PIN="PA20"
MODE="tailscale"
APP_DIR="/opt/orangepi-pa"
CACHE_MB="500"
TS_AUTHKEY=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --zone)
      ZONE="$2"
      shift 2
      ;;
    --master)
      MASTER="$2"
      shift 2
      ;;
    --token)
      TOKEN="$2"
      shift 2
      ;;
    --pin)
      PIN="$2"
      shift 2
      ;;
    --mode)
      MODE="$2"
      shift 2
      ;;
    --app-dir)
      APP_DIR="$2"
      shift 2
      ;;
    --cache-mb)
      CACHE_MB="$2"
      shift 2
      ;;
    --ts-authkey)
      TS_AUTHKEY="$2"
      shift 2
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 1
      ;;
  esac
done

if [[ -z "$ZONE" || -z "$MASTER" || -z "$TOKEN" ]]; then
  echo "Usage: sudo bash install_child.sh --zone <ZONE> --master <MASTER_IP> --token <NODE_TOKEN> [--pin PA20] [--ts-authkey <KEY>]" >&2
  exit 1
fi

NODE_ID="$(echo "$ZONE" | tr '[:upper:]' '[:lower:]' | tr -cs 'a-z0-9' '-' | sed 's/^-//;s/-$//')"
if [[ -z "$NODE_ID" ]]; then
  NODE_ID="zone-1"
fi

timedatectl set-timezone Asia/Bangkok || true

SVC_USER="${SUDO_USER:-root}"
SUDOERS_TMP="$(mktemp /tmp/ptc-sudoers-XXXXXX)"
cat >"$SUDOERS_TMP" <<EOF
${SVC_USER} ALL=(root) NOPASSWD: /usr/bin/date, /bin/date, /usr/sbin/hwclock, /sbin/hwclock
EOF
chmod 440 "$SUDOERS_TMP"
if command -v visudo >/dev/null 2>&1; then
  if ! visudo -cf "$SUDOERS_TMP"; then
    rm -f "$SUDOERS_TMP"
    exit 1
  fi
fi
mv "$SUDOERS_TMP" /etc/sudoers.d/ptc-smartvoice-time

HTTP_DATE="$(curl -fsI --connect-timeout 5 --max-time 10 https://www.google.com 2>/dev/null | grep -i '^date:' | head -n 1 | sed 's/^[Dd][Aa][Tt][Ee]:[[:space:]]*//' | tr -d '\r')"
if [[ -n "$HTTP_DATE" ]]; then
  date -s "$HTTP_DATE" || true
  hwclock -w || true
fi

mkdir -p /etc/NetworkManager/conf.d
cat >/etc/NetworkManager/conf.d/default-wifi-powersave-on.conf <<'EOF'
[connection]
wifi.powersave = 2
EOF

if systemctl is-active --quiet NetworkManager 2>/dev/null; then
  systemctl reload NetworkManager || systemctl restart NetworkManager || true
fi

if [[ "$MODE" == "tailscale" ]]; then
  if ! command -v tailscale >/dev/null 2>&1; then
    curl -fsSL https://tailscale.com/install.sh | sh
  fi
  systemctl enable --now tailscaled || true

  if [[ -n "$TS_AUTHKEY" ]]; then
    tailscale up --authkey="${TS_AUTHKEY}" --hostname="ptc-${NODE_ID}" || true
  elif command -v tailscale >/dev/null 2>&1; then
    tailscale status >/dev/null 2>&1 || tailscale up --hostname="ptc-${NODE_ID}" || true
  fi
fi

CLEAN_HOST="$(echo "$MASTER" | sed 's#^https\?://##; s#^wss\?://##; s#/.*$##')"
if [[ "$MODE" == "funnel" ]]; then
  MASTER_WS_URL="wss://${CLEAN_HOST}/ws/node/${NODE_ID}"
else
  MASTER_WS_URL="ws://${CLEAN_HOST}:8000/ws/node/${NODE_ID}"
fi

cat >/etc/ptc-smartvoice-child.env <<EOF
NODE_ROLE=child
NODE_ID=${NODE_ID}
NODE_NAME=${ZONE}
MASTER_WS_URL=${MASTER_WS_URL}
NODE_TOKEN=${TOKEN}
RELAY_GPIO_PIN=${PIN}
CHILD_CACHE_MAX_MB=${CACHE_MB}
EOF
chmod 600 /etc/ptc-smartvoice-child.env

mkdir -p "${APP_DIR}" "${APP_DIR}/audio_cache"
if [[ -f /tmp/ptc_child_agent_lite.py ]]; then
  sed -i 's/\r$//' /tmp/ptc_child_agent_lite.py || true
  cp /tmp/ptc_child_agent_lite.py "${APP_DIR}/child_agent_lite.py"
  chmod +x "${APP_DIR}/child_agent_lite.py"
fi

if [[ -f "${APP_DIR}/child_agent_lite.py" ]]; then
  AGENT_EXEC="/usr/bin/python3 ${APP_DIR}/child_agent_lite.py"
else
  AGENT_EXEC="/usr/bin/python3 -m app.services.child_agent"
fi

mkdir -p /etc/systemd/journald.conf.d
cat >/etc/systemd/journald.conf.d/ptc-size.conf <<'EOF'
[Journal]
SystemMaxUse=50M
EOF

cat >/etc/systemd/system/ptc-smartvoice-child.service <<EOF
[Unit]
Description=PTC SmartVoice Auto-PA Child Edge Agent
After=network-online.target tailscaled.service
Wants=network-online.target
StartLimitIntervalSec=0

[Service]
Type=simple
WorkingDirectory=${APP_DIR}
EnvironmentFile=/etc/ptc-smartvoice-child.env
ExecStart=${AGENT_EXEC}
ExecStopPost=/bin/sh -c 'if [ -n "\${RELAY_GPIO_PIN:-}" ] && command -v gpio-ctrl >/dev/null 2>&1; then gpio-ctrl "\${RELAY_GPIO_PIN}" off 2>/dev/null || true; fi'
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable ptc-smartvoice-child.service
systemctl restart ptc-smartvoice-child.service

echo "PTC SmartVoice Child Node configured: ${NODE_ID} (${ZONE}) -> ${MASTER_WS_URL} [PIN=${PIN}]"
