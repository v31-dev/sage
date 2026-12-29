#!/usr/bin/env bash
# Joins the tailnet once tailscaled runs, before the manager starts. Nothing works without the tailnet (the workers, the
# manager's DNS record), so a node that can't join stops the container.
set -euo pipefail

: "${TS_AUTH_KEY:?TS_AUTH_KEY must be set}"
: "${TS_NAME:?TS_NAME must be set}"
: "${ENCRYPTION_KEY:?ENCRYPTION_KEY must be set}"
: "${CLOUDFLARE_API_TOKEN:?CLOUDFLARE_API_TOKEN must be set}"
: "${DOMAIN:?DOMAIN must be set}"

# Sage's log line format, since Sage's own logger starts later.
fail() {
  printf '[%s] [CRITICAL] [%-19s] [] %s\n' "$(date '+%Y-%m-%d %H:%M:%S,%3N')" join_tailnet "$1" >&2
  exit 1
}

backend_state=""
for _ in $(seq 1 30); do
  backend_state=$(tailscale status --json 2>/dev/null \
    | python3 -c 'import json, sys; print(json.load(sys.stdin)["BackendState"])' 2>/dev/null) || true
  if [ -n "$backend_state" ] && [ "$backend_state" != "NoState" ]; then
    break
  fi
  sleep 1
done

# The auth key is only used when the node has no tailnet identity yet (first boot,
# lost state, or the machine was removed from the tailnet); on a restart of a node that is
# already logged in, a used or expired key is never looked at. The node's tags come from
# the key.
if [ "$backend_state" = "NeedsLogin" ]; then
  tailscale up --auth-key="$TS_AUTH_KEY" --hostname="$TS_NAME" --timeout=120s \
    || fail "Could not join the tailnet with TS_AUTH_KEY. Check that the key is valid, not expired and tagged, and that the machine doesn't wait for approval in the Tailscale admin console."
fi

tailnet_ip=""
for _ in $(seq 1 30); do
  tailnet_ip=$(tailscale ip -4 2>/dev/null) && [ -n "$tailnet_ip" ] && break
  sleep 1
done
[ -n "$tailnet_ip" ] \
  || fail "This node is not on the tailnet (state: ${backend_state:-unknown}). Check TS_AUTH_KEY, and that tailscaled can reach Tailscale."

# TS_NAME names the machine on every boot, so changing it renames the node — unless
# auto-generating the name is turned off for it in the Tailscale admin console.
tailscale set --hostname="$TS_NAME" \
  || echo "join_tailnet: could not set the tailnet machine name to TS_NAME" >&2
