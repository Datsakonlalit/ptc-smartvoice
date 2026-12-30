#!/usr/bin/env bash
# รันบน Pi เครื่องแม่: สำรองของเดิม เปลี่ยน app/ และ static/ แล้วเปิดใหม่ ถ้าเปิดไม่ขึ้นจะย้อนกลับเอง
# ไม่แตะ .env ฐานข้อมูล และไฟล์เสียงเดิม
# -E: ให้การย้อนกลับทำงานแม้คำสั่งในฟังก์ชันพลาด เช่น พื้นที่เต็มระหว่างคัดลอก
set -Eeuo pipefail

NEW="$(cd "$(dirname "$0")" && pwd)"
APP_DIR="${APP_DIR:-/opt/orangepi-pa}"
DATA_DIR="${DATA_DIR:-/var/lib/orangepi-pa}"
SERVICE="${SERVICE:-ptc-smartvoice-master}"
HEALTH="http://127.0.0.1:8000/api/health"
PY="${PY:-$APP_DIR/.venv/bin/python}"
BACKUP="$DATA_DIR/backups/$(date +%Y%m%d-%H%M%S)"

say() { echo "== $*"; }
healthy() {
  for _ in $(seq 1 45); do
    curl -fsS --max-time 2 "$HEALTH" >/dev/null 2>&1 && return 0
    sleep 2
  done
  return 1
}

[ -d "$APP_DIR/app" ] && [ -d "$APP_DIR/static" ] || { echo "ไม่พบโปรแกรมเดิมที่ $APP_DIR"; exit 1; }
[ -x "$PY" ] || { echo "ไม่พบ Python ที่ $PY"; exit 1; }

# สองงานพร้อมกันจะเขียนทับกัน เช่น กดอัปเดตซ้ำจากอีกเครื่อง
if command -v flock >/dev/null 2>&1; then
  exec 9>"$DATA_DIR/.update.lock"
  flock -n 9 || { echo "มีการอัปเดตอีกงานทำอยู่บน Pi รอให้เสร็จก่อน"; exit 1; }
fi

say "สเปก Pi"
{ tr -d '\0' </proc/device-tree/model; echo; } 2>/dev/null || true
uname -m; "$PY" --version; free -m | sed -n 1,2p; df -h "$DATA_DIR" | tail -1

free_mb="$(df -Pm "$DATA_DIR" | awk 'NR==2{print $4}')"
[ "$free_mb" -ge 200 ] || { echo "พื้นที่เหลือ ${free_mb} MB ไม่พอสำหรับสำรอง"; exit 1; }

# The code page has its own rollback. Let it finish first, and keep it from publishing during this update.
CODE_DIR="$DATA_DIR/code-edit"
CODE_GUARD=/usr/local/lib/ptc-code-guard/guard.py
if [ -d "$CODE_DIR" ]; then
  trap 'rm -f "$CODE_DIR/update-in-progress"' EXIT
  touch "$CODE_DIR/update-in-progress"
  if [ -e "$CODE_DIR/pending.json" ]; then
    say "รอหน้าแก้ไขโค้ดเปิดใช้รุ่นล่าสุดให้เสร็จก่อน"
    for _ in $(seq 1 75); do [ -e "$CODE_DIR/pending.json" ] || break; sleep 2; done
    if [ -e "$CODE_DIR/pending.json" ] && [ -f "$CODE_GUARD" ]; then
      "$PY" -I "$CODE_GUARD" settle --root "$APP_DIR" --data "$CODE_DIR"
    fi
    rm -f "$CODE_DIR/pending.json"
  fi
fi

say "สำรองของเดิมไว้ที่ $BACKUP"
mkdir -p "$BACKUP"; chmod 700 "$BACKUP"
cp -a "$APP_DIR/app" "$APP_DIR/static" "$BACKUP/"
if [ -f "$APP_DIR/.env" ]; then cp -a "$APP_DIR/.env" "$BACKUP/.env"; fi
if [ -f "$DATA_DIR/pa_schedule.db" ]; then
  "$PY" -c 'import sqlite3,sys; a=sqlite3.connect(sys.argv[1]); b=sqlite3.connect(sys.argv[2]); a.backup(b); b.close(); a.close()' \
    "$DATA_DIR/pa_schedule.db" "$BACKUP/pa_schedule.db"
fi

say "ตรวจโค้ดใหม่ก่อนติดตั้ง"
"$PY" -m compileall -q "$NEW/app"

swap() { # swap <folder that holds app and static>
  for part in app static; do
    rm -rf "$APP_DIR/$part.new"
    cp -a "$1/$part" "$APP_DIR/$part.new"
    rm -rf "${APP_DIR:?}/$part"
    mv "$APP_DIR/$part.new" "$APP_DIR/$part"
  done
}
restore() {
  trap - ERR
  say "มีปัญหา กำลังย้อนกลับเป็นของเดิม"
  swap "$BACKUP"
  systemctl restart "$SERVICE"
  if healthy; then echo "UPDATE_ROLLED_BACK"; else echo "UPDATE_FAILED_NEEDS_HELP สำรองอยู่ที่ $BACKUP"; fi
  exit 1
}
trap restore ERR

say "ติดตั้งและเปิดใหม่"
swap "$NEW"
chown -R root:root "$APP_DIR/app" "$APP_DIR/static" 2>/dev/null || true
systemctl restart "$SERVICE"
sleep 2
healthy || restore
trap - ERR

say "ให้ Pi จำ Wi-Fi ที่ใช้อยู่และต่อเองทุกครั้ง"
if command -v nmcli >/dev/null 2>&1; then
  wifi="$(nmcli -t -f UUID,TYPE con show --active | awk -F: '$2 ~ /wireless/{print $1; exit}')"
  if [ -n "$wifi" ]; then
    nmcli con mod "$wifi" connection.autoconnect yes connection.autoconnect-priority 100 \
      connection.autoconnect-retries 0 802-11-wireless.powersave 2 || echo "ตั้งค่า Wi-Fi ไม่สำเร็จ"
    nmcli -t -f 802-11-wireless.ssid,connection.autoconnect con show "$wifi" || true
  else
    echo "Pi ไม่ได้ต่อ Wi-Fi ผ่าน NetworkManager"
  fi
elif [ -f /etc/wpa_supplicant/wpa_supplicant.conf ]; then
  grep -E '^[[:space:]]*ssid=' /etc/wpa_supplicant/wpa_supplicant.conf || true
fi
ip -4 -o addr show scope global 2>/dev/null | awk '{print $2, $4}' || true

curl -fsS --max-time 5 "$HEALTH" | cut -c1-160; echo
echo "UPDATE_OK สำรองอยู่ที่ $BACKUP"
