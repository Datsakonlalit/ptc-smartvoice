#!/usr/bin/env bash
# ติดตั้งบอร์ดลูก Pi (Orange Pi / Raspberry Pi) — หน้าเว็บสร้างคำสั่งนี้ให้ที่ ตั้งค่า > เพิ่มบอร์ดใหม่
#   curl -fsSL <MASTER>/api/devices/install.sh | sudo bash -s -- --master <MASTER> --code <CODE>
set -euo pipefail

MASTER="" CODE="" PIN="" APP_DIR="/opt/orangepi-pa-child"
ENV_FILE="/etc/ptc-smartvoice-child.env"
SERVICE="ptc-smartvoice-child.service"

fail() { echo "ผิดพลาด: $*" >&2; exit 1; }

while [[ $# -gt 0 ]]; do
  [[ $# -ge 2 ]] || fail "ตัวเลือก $1 ไม่มีค่า"
  case "$1" in
    --master) MASTER="${2%/}" ;;
    --code) CODE="$2" ;;
    --pin) PIN="$2" ;;
    *) fail "ไม่รู้จักตัวเลือก $1" ;;
  esac
  shift 2
done

[[ -n "$MASTER" && -n "$CODE" ]] || fail "ต้องระบุ --master และ --code"
[[ "$MASTER" =~ ^https?://[A-Za-z0-9.:-]+$ ]] || fail "ที่อยู่เครื่องแม่ไม่ถูกต้อง: $MASTER"
[[ $EUID -eq 0 ]] || fail "ต้องรันด้วย sudo"
if systemctl is-enabled --quiet ptc-smartvoice-master 2>/dev/null; then
  fail "บอร์ดนี้เป็นเครื่องแม่อยู่แล้ว จะติดตั้งเป็นบอร์ดลูกทับไม่ได้"
fi

echo "[1/4] ตรวจโปรแกรมที่ต้องใช้"
MISSING=()
command -v python3 >/dev/null || MISSING+=(python3)
command -v aplay >/dev/null || MISSING+=(alsa-utils)
if (( ${#MISSING[@]} )); then
  apt-get update -qq
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "${MISSING[@]}"
fi

echo "[2/4] ดาวน์โหลดโปรแกรมบอร์ดลูก"
mkdir -p "$APP_DIR/audio_cache"
curl -fsSL --max-time 30 "$MASTER/api/devices/agent.py" -o "$APP_DIR/child_agent_lite.py.new"
python3 -m py_compile "$APP_DIR/child_agent_lite.py.new" || fail "ไฟล์โปรแกรมที่ดาวน์โหลดมาไม่สมบูรณ์"
mv "$APP_DIR/child_agent_lite.py.new" "$APP_DIR/child_agent_lite.py"

echo "[3/4] จับคู่กับเครื่องแม่"
if [[ -z "$PIN" ]]; then
  if grep -qi "raspberry" /proc/device-tree/model 2>/dev/null; then PIN="GPIO17"; else PIN="PA20"; fi
fi
PYTHONIOENCODING=utf-8 python3 "$APP_DIR/child_agent_lite.py" --pair "$MASTER" "$CODE" --env "$ENV_FILE" --pin "$PIN" --cache "$APP_DIR/audio_cache"

echo "[4/4] ตั้งให้ทำงานเองทุกครั้งที่เปิดเครื่อง"
if [[ -d /etc/NetworkManager ]]; then
  mkdir -p /etc/NetworkManager/conf.d
  printf '[connection]\nwifi.powersave = 2\n' >/etc/NetworkManager/conf.d/ptc-wifi-powersave-off.conf
fi
cat >"/etc/systemd/system/$SERVICE" <<EOF
[Unit]
Description=PTC SmartVoice Auto-PA Child Edge Agent
After=network-online.target
Wants=network-online.target
StartLimitIntervalSec=0

[Service]
Type=simple
WorkingDirectory=$APP_DIR
EnvironmentFile=$ENV_FILE
ExecStart=/usr/bin/env python3 $APP_DIR/child_agent_lite.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable --quiet "$SERVICE"
systemctl restart "$SERVICE"
sleep 3
systemctl is-active --quiet "$SERVICE" || { journalctl -u "$SERVICE" -n 20 --no-pager >&2; fail "โปรแกรมบอร์ดลูกเริ่มทำงานไม่ได้"; }
echo "เสร็จแล้ว: บอร์ดนี้จะขึ้นที่หน้าเว็บ ตั้งค่า > บอร์ดลำโพงและโซนประกาศ"
