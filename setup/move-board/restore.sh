# Runs on the new Pi as root: puts the data of a backup .zip in place, then checks that the system really answers.
# When it does not, the data that was there before is put back. Prints RESTORE_OK, RESTORE_UNDONE or RESTORE_FAILED.
set -Eeuo pipefail
umask 077
APP_DIR="${APP_DIR:-/opt/orangepi-pa}"
DATA_DIR="${DATA_DIR:-/var/lib/orangepi-pa}"
ZIP="${ZIP:-/tmp/ptc_master_restore.zip}"
SERVICE="${SERVICE:-ptc-smartvoice-master.service}"
HEALTH="${HEALTH:-http://127.0.0.1:8000/api/health}"
PY="${PY:-$APP_DIR/.venv/bin/python}"
STAGE=""
trap 'rm -rf "$STAGE" "$ZIP"' EXIT

healthy() {
  for _ in $(seq 1 "${HEALTH_TRIES:-45}"); do
    curl -fsS --max-time 2 "$HEALTH" >/dev/null 2>&1 && return 0
    sleep 2
  done
  return 1
}
put() { # put <folder with .env and pa_schedule.db>
  if [ -f "$1/.env" ]; then cp "$1/.env" "$APP_DIR/.env.new"; chmod 600 "$APP_DIR/.env.new"; mv "$APP_DIR/.env.new" "$APP_DIR/.env"; fi
  if [ -f "$1/pa_schedule.db" ]; then
    rm -f "$DATA_DIR/pa_schedule.db-wal" "$DATA_DIR/pa_schedule.db-shm"
    cp "$1/pa_schedule.db" "$DATA_DIR/pa_schedule.db"
  fi
}

if [ ! -f "$APP_DIR/app/api/main.py" ] || [ ! -x "$PY" ] || ! systemctl cat "$SERVICE" >/dev/null 2>&1; then
  echo "NOT_INSTALLED"
  exit 1
fi
STAGE="$(mktemp -d /tmp/ptc_rs_XXXXXX)"
"$PY" -c 'import sys,zipfile; zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])' "$ZIP" "$STAGE"

# Without its watcher the code page could not undo a bad change, so it stays off until tools/code_page_on.py turns it on here
if [ ! -d "${GUARD_DIR:-/usr/local/lib/ptc-code-guard}" ]; then sed -i '/^[[:space:]]*CODE_EDIT_PASSWORD_HASH[[:space:]]*=/d' "$STAGE/.env"; fi

OLD="$DATA_DIR/backups/before-restore-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$OLD"
undo() {
  trap - ERR
  put "$OLD" || true
  systemctl restart "$SERVICE" || true
  if healthy; then echo "RESTORE_UNDONE"; else echo "RESTORE_FAILED"; fi
  exit 1
}
trap undo ERR
systemctl stop "$SERVICE"
if [ -f "$APP_DIR/.env" ]; then cp "$APP_DIR/.env" "$OLD/.env"; fi
if [ -f "$DATA_DIR/pa_schedule.db" ]; then
  "$PY" -c 'import sqlite3,sys; a=sqlite3.connect(sys.argv[1]); b=sqlite3.connect(sys.argv[2]); a.backup(b); b.close(); a.close()' \
    "$DATA_DIR/pa_schedule.db" "$OLD/pa_schedule.db"
fi
put "$STAGE"
if [ -d "$STAGE/audio_presets" ]; then
  mkdir -p "$APP_DIR/audio_presets"
  cp -R "$STAGE/audio_presets/." "$APP_DIR/audio_presets/"
fi
systemctl start "$SERVICE"
healthy || undo
trap - ERR
echo "RESTORE_OK"
