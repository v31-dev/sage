#!/bin/sh
set -eu

RUN_DIR="${RUN_DIR}"
# Tailscale SSH ignores a new folder's mode, so lock RUN_DIR down; the build secrets in it were written private.
chmod 700 "$RUN_DIR"

cleanup() {
  rm -rf "$RUN_DIR"
}

trap cleanup EXIT
trap 'trap "" INT TERM; exit 1' INT TERM

${BUILD_COMMAND}
