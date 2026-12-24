#!/bin/sh
set -eu

PLACEMENT_DIR="${PLACEMENT_DIR}"
ARCHIVED_VOLUME_ID="${ARCHIVED_VOLUME_ID}"
VOLUME_ID="${VOLUME_ID}"
VOLUMES_DIR="$PLACEMENT_DIR/volumes"
VOLUME_DIR="$VOLUMES_DIR/$VOLUME_ID"
RUN_DIR="${RUN_DIR}"
SOURCE_DIR="$RUN_DIR/unpacked/$ARCHIVED_VOLUME_ID"

kill_volume_commands() {
  processes="$(docker top "${RUNTIME_NAME}" -eo pid 2>/dev/null)" || return 0
  killed=""
  for pid in $processes; do
    case "$pid" in
      ''|*[!0-9]*|0) continue ;;
    esac
    if grep -z '^SAGE_VOLUME_COMMAND=' "/proc/$pid/environ" >/dev/null 2>&1; then
      kill -KILL "$pid" 2>/dev/null || true
      killed="$killed $pid"
    fi
  done
  if [ -n "$killed" ]; then
    for try in 0 1 2 3; do
      alive=0
      for pid in $killed; do
        if [ -d "/proc/$pid" ] && ! grep -q '^State:[[:space:]]*Z' "/proc/$pid/status" 2>/dev/null; then
          alive=1
        fi
      done
      if [ "$alive" -eq 0 ]; then
        return 0
      fi
      if [ "$try" -lt 3 ]; then
        sleep 1
      fi
    done
    echo "Earlier volume command could not be stopped" >&2
    return 1
  fi
}

cleanup() {
  rm -rf "$RUN_DIR"
  kill_volume_commands || true
}

trap cleanup EXIT
trap 'trap "" INT TERM; exit 1' INT TERM

if [ ! -d "$SOURCE_DIR" ]; then
  echo "Staged backup directory is missing" >&2
  exit 1
fi

kill_volume_commands

# The folder stays, so a running container's bind mount sees the files put back.
mkdir -p "$VOLUME_DIR"

# From here on the container's data may be left incomplete, which Sage has to know however this ends: on the disk before
# the first file goes. Whole or not at all, so a full disk stops the restore with nothing touched.
printf '%s\n' "${INCIDENT}" > "$RUN_DIR/incident"
sync "$RUN_DIR/incident"
mv "$RUN_DIR/incident" "${INCIDENT_PATH}"
sync "$PLACEMENT_DIR"

find "$VOLUME_DIR" -mindepth 1 -maxdepth 1 -exec rm -rf {} +
find "$SOURCE_DIR" -mindepth 1 -maxdepth 1 -exec mv -t "$VOLUME_DIR" {} +
chown --reference="$SOURCE_DIR" "$VOLUME_DIR"
chmod --reference="$SOURCE_DIR" "$VOLUME_DIR"

# The volume's restore command, blank for none, then runs in the running container and reads the files put back. It is
# the shell's input, so it needs no quoting.
cat <<'__SAGE_RESTORE_COMMAND__' > "$RUN_DIR/command"
${RESTORE_COMMAND}
__SAGE_RESTORE_COMMAND__
if grep -q '[^[:space:]]' "$RUN_DIR/command"; then
  docker exec -i -e SAGE_VOLUME_COMMAND=1 "${RUNTIME_NAME}" sh -s < "$RUN_DIR/command" &
  exec_pid=$!
  status=0
  wait "$exec_pid" || status=$?
  if [ "$status" -ne 0 ]; then
    echo "The restore command failed with exit code $status" >&2
    exit 1
  fi
fi
