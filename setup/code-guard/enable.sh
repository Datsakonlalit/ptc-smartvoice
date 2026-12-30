#!/usr/bin/env bash
# Runs on the Pi as root.
#   printf '%s\n' "$HASH" | bash enable.sh    turn the code page on; the only input is the password hash
#   bash enable.sh --off                      turn it off again
# Prints "== ..." steps, then CODE_EDIT_ON, CODE_EDIT_OFF or CODE_EDIT_FAILED.
set -Eeuo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
APP_DIR="${APP_DIR:-/opt/orangepi-pa}"
DATA_DIR="${DATA_DIR:-/var/lib/orangepi-pa}"
SERVICE="${SERVICE:-ptc-smartvoice-master}"
PY="${PY:-$APP_DIR/.venv/bin/python}"
LIB_DIR="${LIB_DIR:-/usr/local/lib/ptc-code-guard}"
UNIT_DIR="${UNIT_DIR:-/etc/systemd/system}"
HEALTH="${HEALTH:-http://127.0.0.1:8000/api/health}"
DROP_IN="$UNIT_DIR/$SERVICE.service.d/code-guard.conf"
WATCH_UNIT="$UNIT_DIR/ptc-code-guard-watch.service"
PENDING="$DATA_DIR/code-edit/pending.json"
ENV_BACKUP=""

say() { echo "== $*"; }
fail() { echo "$*"; echo "CODE_EDIT_FAILED"; exit 1; }
healthy() {
  for _ in $(seq 1 "${HEALTH_TRIES:-45}"); do
    curl -fsS --max-time 2 "$HEALTH" >/dev/null 2>&1 && return 0
    sleep 2
  done
  return 1
}

wait_for_publish() {
  for _ in $(seq 1 75); do
    [ -e "$PENDING" ] || return 0
    sleep 2
  done
  fail "มีการแก้โค้ดที่ยังเปิดใช้ไม่เสร็จ ลองใหม่อีกครั้งในอีกสักครู่"
}

# write_env [hash]: replace or remove one line of .env and keep all the others byte for byte.
write_env() {
  CODE_HASH="${1:-}" "$PY" - "$APP_DIR/.env" <<'PY'
import hashlib, hmac, os, re, sys

path, stored = sys.argv[1], os.environ.get("CODE_HASH", "")
with open(path, "rb") as handle:
    lines = handle.read().splitlines(keepends=True)
kept = [line for line in lines if not re.match(rb"\s*CODE_EDIT_PASSWORD_HASH\s*=", line)]
if stored:
    _, rounds, salt, digest = stored.split("$")
    for line in lines:
        key, _, value = line.decode("utf-8", "replace").strip().partition("=")
        login = value.strip().strip("'\"")
        if key.strip() == "ADMIN_PASSWORD" and login:
            same = hashlib.pbkdf2_hmac("sha256", login.encode(), salt.encode(), int(rounds)).hex()
            if hmac.compare_digest(same, digest):
                sys.exit("รหัสหน้าแก้โค้ดต้องไม่ซ้ำกับรหัสเข้าสู่ระบบ")
    if kept and not kept[-1].endswith(b"\n"):
        kept[-1] += b"\n"
    # Single quotes: systemd, the program and a shell all read the $ signs literally.
    kept.append(f"CODE_EDIT_PASSWORD_HASH='{stored}'\n".encode())
info = os.stat(path)
tmp = path + ".code-edit"
fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "wb") as handle:
    handle.write(b"".join(kept))
    handle.flush()
    os.fsync(handle.fileno())
os.chmod(tmp, 0o600)
if hasattr(os, "chown"):
    os.chown(tmp, info.st_uid, info.st_gid)
os.replace(tmp, path)
PY
}

install_guard() {
  mkdir -p "$LIB_DIR" "$(dirname "$DROP_IN")" "$DATA_DIR/code-edit"
  chmod 700 "$DATA_DIR/code-edit"
  tr -d '\r' <"$HERE/guard.py" >"$LIB_DIR/guard.py.new"
  chmod 755 "$LIB_DIR/guard.py.new"
  mv -f "$LIB_DIR/guard.py.new" "$LIB_DIR/guard.py"
  local args="--root $APP_DIR --data $DATA_DIR/code-edit --service $SERVICE"
  # "-" ignores a failing guard and timeout(1) ends a stuck one, so the service always starts.
  cat >"$DROP_IN" <<EOF
[Service]
ExecStartPre=-$(command -v timeout) 40 $PY -I $LIB_DIR/guard.py start $args
TimeoutStopSec=20
EOF
  cat >"$WATCH_UNIT" <<EOF
[Unit]
Description=PTC SmartVoice code page: roll back a version that hangs

[Service]
Type=simple
ExecStart=$PY -I $LIB_DIR/guard.py watch $args
EOF
}

remove_guard() {
  rm -f "$DROP_IN" "$WATCH_UNIT" "$LIB_DIR/guard.py"
  rmdir "$LIB_DIR" "$(dirname "$DROP_IN")" 2>/dev/null || true
}

undo() {
  trap - ERR
  say "มีปัญหา กำลังคืนค่าเดิม"
  if [ -n "$ENV_BACKUP" ]; then mv -f "$ENV_BACKUP" "$APP_DIR/.env"; fi
  if [ "$HAD_GUARD" = no ]; then remove_guard; fi
  systemctl daemon-reload || true
  systemctl restart "$SERVICE" || true
  fail "เปิดหน้าแก้ไขโค้ดไม่สำเร็จ ค่าเดิมถูกใส่กลับแล้ว"
}

[ -f "$APP_DIR/.env" ] && [ -x "$PY" ] || fail "ไม่พบโปรแกรมที่ $APP_DIR"
HAD_GUARD=no
if [ -f "$DROP_IN" ]; then HAD_GUARD=yes; fi

if [ "${1:-}" = "--off" ]; then
  say "ปิดหน้าแก้ไขโค้ด"
  wait_for_publish
  write_env
  remove_guard
  systemctl daemon-reload
  say "เปิดโปรแกรมใหม่"
  systemctl restart "$SERVICE"
  sleep "${SETTLE:-2}"
  healthy || fail "โปรแกรมยังไม่ตอบ กรุณารอสักครู่แล้วตรวจอีกครั้ง"
  echo "CODE_EDIT_OFF"
  exit 0
fi

HASH=""
IFS= read -r HASH || true
HASH="${HASH%$'\r'}"
[[ "$HASH" =~ ^pbkdf2_sha256\$([0-9]{6,7})\$[A-Za-z0-9._-]{8,64}\$[0-9a-f]{64}$ ]] || fail "รหัสที่ส่งมาผิดรูปแบบ"
rounds="${BASH_REMATCH[1]}"
[ "$((10#$rounds))" -ge 200000 ] && [ "$((10#$rounds))" -le 5000000 ] || fail "รหัสที่ส่งมาเข้ารหัสไม่แข็งแรงพอ"
[ -d "$APP_DIR/app/codeedit" ] && [ -f "$APP_DIR/static/code/index.html" ] || fail "โปรแกรมบน Pi ยังเป็นรุ่นเก่า กรุณาอัปเดตโปรแกรมก่อน"

wait_for_publish
say "บันทึกรหัสหน้าแก้โค้ด"
ENV_BACKUP="$(mktemp "$APP_DIR/.env.backup.XXXXXX")"
cp -p "$APP_DIR/.env" "$ENV_BACKUP"
chmod 600 "$ENV_BACKUP"
write_env "$HASH" || { rm -f "$ENV_BACKUP"; fail "บันทึกรหัสไม่สำเร็จ"; }
trap undo ERR

say "ติดตั้งตัวป้องกันที่ย้อนกลับให้เอง"
install_guard
systemctl daemon-reload

say "เปิดโปรแกรมใหม่"
systemctl restart "$SERVICE"
sleep "${SETTLE:-2}"
say "ตรวจว่าโปรแกรมทำงาน"
healthy || undo
trap - ERR
rm -f "$ENV_BACKUP"
echo "CODE_EDIT_ON"
