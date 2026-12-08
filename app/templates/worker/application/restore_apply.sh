#!/bin/sh
set -eu

PLACEMENT_DIR="${PLACEMENT_DIR}"
ARCHIVED_VOLUME_ID="${ARCHIVED_VOLUME_ID}"
VOLUME_ID="${VOLUME_ID}"
VOLUMES_DIR="$PLACEMENT_DIR/volumes"
VOLUME_DIR="$VOLUMES_DIR/$VOLUME_ID"
RUN_DIR="${RUN_DIR}"
SOURCE_DIR="$RUN_DIR/unpacked/$ARCHIVED_VOLUME_ID"

cleanup() {
  rm -rf "$RUN_DIR"
}

trap cleanup EXIT
trap 'exit 1' INT TERM

if [ ! -d "$SOURCE_DIR" ]; then
  echo "Staged backup directory is missing" >&2
  exit 1
fi

# The folder stays, so a running container's bind mount sees the files put back.
mkdir -p "$VOLUME_DIR"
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
  docker exec -i -e "${COMMAND_MARKER}" "${RUNTIME_NAME}" sh -s < "$RUN_DIR/command" || {
    echo "The restore command failed with exit code $?" >&2
    exit 1
  }
fi
