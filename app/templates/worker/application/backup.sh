#!/bin/sh
set -eu

PLACEMENT_DIR="${PLACEMENT_DIR}"
VOLUME_ID="${VOLUME_ID}"
VOLUME_DIR="$PLACEMENT_DIR/volumes/$VOLUME_ID"
RUN_DIR="${RUN_DIR}"
# Tailscale SSH ignores a new folder's mode, so the secrets go in one that mktemp makes private.
TMP_DIR="$(mktemp -d "$RUN_DIR/work.XXXXXX")"

cleanup() {
  rm -rf "$RUN_DIR"
}

trap cleanup EXIT

if [ ! -d "$PLACEMENT_DIR" ]; then
  echo "Container directory not found: $PLACEMENT_DIR" >&2
  exit 1
fi

if [ ! -d "$VOLUME_DIR" ]; then
  echo "Volume directory not found: $VOLUME_DIR" >&2
  exit 1
fi

if ! command -v openssl >/dev/null 2>&1; then
  echo "openssl is required on worker for encrypted backups" >&2
  exit 1
fi

if ! command -v curl >/dev/null 2>&1; then
  echo "curl is required on worker for direct S3 uploads" >&2
  exit 1
fi

ARCHIVE_PATH="$TMP_DIR/${ARCHIVE_NAME}.tar.gz"
ENCRYPTED_PATH="$TMP_DIR/${ARCHIVE_NAME}.tar.gz.enc"
PASSPHRASE_PATH="$TMP_DIR/passphrase"
UPLOAD_CONFIG_PATH="$TMP_DIR/upload.curl"

cat <<'__SAGE_BACKUP_KEY__' > "$PASSPHRASE_PATH"
${ENCRYPTION_KEY}
__SAGE_BACKUP_KEY__

# The link is a curl config file, so it stays out of curl's command line (visible to ps).
cat <<'__SAGE_UPLOAD_URL__' > "$UPLOAD_CONFIG_PATH"
url = "${UPLOAD_URL}"
__SAGE_UPLOAD_URL__

# The volume's backup command, blank for none, runs in the running container first and writes into the volume. It is
# the shell's input, so it needs no quoting.
cat <<'__SAGE_BACKUP_COMMAND__' > "$TMP_DIR/command"
${BACKUP_COMMAND}
__SAGE_BACKUP_COMMAND__
if grep -q '[^[:space:]]' "$TMP_DIR/command"; then
  docker exec -i -e "${COMMAND_MARKER}" "${RUNTIME_NAME}" sh -s < "$TMP_DIR/command" || {
    echo "The backup command failed with exit code $?" >&2
    exit 1
  }
fi

tar -C "$PLACEMENT_DIR/volumes" -czf "$ARCHIVE_PATH" "$VOLUME_ID"

openssl enc -aes-256-cbc -pbkdf2 -salt \
  -in "$ARCHIVE_PATH" \
  -out "$ENCRYPTED_PATH" \
  -pass file:"$PASSPHRASE_PATH"

# openssl enc has no integrity check, so append an HMAC-SHA256 of the ciphertext
# (encrypt-then-MAC). restore_stage.sh checks it before decrypting.
# The MAC key is derived from the passphrase over stdin, so the passphrase never appears
# in a command line.
MAC_KEY="$({ printf 'sage-archive-mac:'; cat "$PASSPHRASE_PATH"; } \
  | openssl dgst -sha256 -binary | od -An -tx1 | tr -d ' \n')"
openssl dgst -sha256 -mac HMAC -macopt hexkey:"$MAC_KEY" -binary \
  -out "$TMP_DIR/mac" "$ENCRYPTED_PATH"
cat "$TMP_DIR/mac" >> "$ENCRYPTED_PATH"

# Exit 75 (EX_TEMPFAIL) where trying again can work: no answer, or a server error.
HTTP_STATUS="$(
  curl \
    --silent \
    --show-error \
    --output "$TMP_DIR/upload_response" \
    --write-out "%{http_code}" \
    --request PUT \
    --header "Content-Type: application/octet-stream" \
    --upload-file "$ENCRYPTED_PATH" \
    --config "$UPLOAD_CONFIG_PATH"
)" || { echo "Upload failed: no answer from the store" >&2; exit 75; }

case "$HTTP_STATUS" in
  2*)
    ;;
  5*)
    echo "Upload failed with status $HTTP_STATUS" >&2
    cat "$TMP_DIR/upload_response" >&2 || true
    exit 75
    ;;
  *)
    echo "Upload failed with status $HTTP_STATUS" >&2
    cat "$TMP_DIR/upload_response" >&2 || true
    exit 1
    ;;
esac