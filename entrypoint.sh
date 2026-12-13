#!/bin/sh
# Start as root only long enough to hand /config to the app user, then drop to it.
# PUID/PGID default to Unraid's nobody:users (99:100).
set -e
PUID="${PUID:-99}"
PGID="${PGID:-100}"
if [ "$(id -u)" = "0" ]; then
  mkdir -p "$DATA_DIR"
  chown -R "$PUID:$PGID" "$DATA_DIR"
  umask 0002
  exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups -- "$@"
fi
exec "$@"
