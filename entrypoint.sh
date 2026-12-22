#!/bin/sh
set -e

# Honour DATA_DIR (e.g. /data when run as a Home Assistant app); default unchanged.
DATA_DIR="${DATA_DIR:-/app/data}"

# Only for a DATA_DIR that is not a mount point: a missing bind-mount folder on the host
# is Docker's business (Synology DSM refuses to start the container), not ours.
mkdir -p "$DATA_DIR" 2>/dev/null || true

# PUID / PGID: run the application as a host user instead of uid/gid 1000. On a NAS
# (Synology DSM) the shared folders are governed by ACLs that only grant access to NAS
# users, so the data folder stays unwritable to uid 1000 whoever owns it.
is_id() { case "$1" in '' | *[!0-9]*) return 1 ;; *) return 0 ;; esac; }
if [ -n "${PUID:-}" ] || [ -n "${PGID:-}" ]; then
  PUID="${PUID:-1000}"
  PGID="${PGID:-1000}"
  if ! is_id "$PUID" || ! is_id "$PGID" || [ "$PUID" -eq 0 ]; then
    echo "[ERROR] PUID and PGID must be numeric ids, and PUID cannot be 0 (got PUID=$PUID, PGID=$PGID)." >&2
    exit 1
  fi
  if [ "$(id -g appuser)" != "$PGID" ]; then groupmod -o -g "$PGID" appuser; fi
  # usermod also re-owns the home directory, where gunicorn keeps its control socket.
  if [ "$(id -u appuser)" != "$PUID" ]; then usermod -o -u "$PUID" appuser; fi
fi
APP_IDS="$(id -u appuser):$(id -g appuser)"

echo "[INFO] Fixing permissions on mounted volumes (running as uid:gid $APP_IDS)..."
chown -R appuser:appuser "$DATA_DIR" || true

# When the chown above could not take effect (NAS ACLs, root squash on a network share,
# a read-only mount), the application would crash at import with a Python traceback and
# the restart policy would loop on it: say what is wrong instead, once, in plain words.
# The application keeps only its primary group (PGID): a NAS user who reaches the folder
# through a secondary group (Synology: administrators, 101) is refused until PGID names it.
if ! probe_error="$(setpriv --reuid=appuser --regid=appuser --init-groups -- \
    sh -c 'probe="$1/.write_test_$$" && : > "$probe" && rm -f "$probe"' sh "$DATA_DIR" 2>&1)"; then
  echo "[ERROR] The data directory $DATA_DIR does not exist or is not writable by the" >&2
  echo "[ERROR] application user (uid:gid $APP_IDS), and the container could not fix it." >&2
  echo "[ERROR] Reason: $probe_error" >&2
  echo "[ERROR] Either run the application as a host user who can write to that folder:" >&2
  echo "[ERROR]   set PUID and PGID in the container's environment (the output of 'id' on the host);" >&2
  echo "[ERROR]   PGID must be a group the folder's access rights let write (on a Synology NAS," >&2
  echo "[ERROR]   'sudo synoacltool -get data' lists them: often 101, administrators)," >&2
  echo "[ERROR] or give the folder to uid:gid $APP_IDS on the host, e.g.:" >&2
  echo "[ERROR]   mkdir -p ./data && sudo chown -R $APP_IDS ./data" >&2
  echo "[ERROR] See https://docs.myastroboard.org/TROUBLESHOOTING.html#the-container-restarts-in-a-loop" >&2
  exit 1
fi

echo "[INFO] Cleaning temporary files in $DATA_DIR..."
# Keep persisted caches/status across restarts.
# Only remove transient lock/trigger files.
find "$DATA_DIR" -type f \( \
  -name "*.lock" -o \
  -name "scheduler_trigger" \
\) -delete || true

# Migration for v1.2.x.
# Remove legacy flat SkyTonight JSON files left at the top level by pre-v1.2 runs;
# per-location results now live in subdirectories and must survive restarts.
find "$DATA_DIR/skytonight/calculations" -maxdepth 1 -type f -name "*.json" -delete 2>/dev/null || true
find "$DATA_DIR/skytonight/outputs" -maxdepth 1 -type f -name "*.json" -delete 2>/dev/null || true

echo "[INFO] Starting application as non-root user"
# setpriv switches user and then *becomes* the command, so gunicorn receives the stop
# signal itself and shuts down cleanly (exit code 0). `su` stayed as the parent,
# caught SIGTERM, killed gunicorn and exited with an error code - which Home
# Assistant reports as the app having failed. HOME is what su used to set: gunicorn
# keeps its control socket there.
export HOME=/home/appuser USER=appuser LOGNAME=appuser
exec setpriv --reuid=appuser --regid=appuser --init-groups -- "$@"
