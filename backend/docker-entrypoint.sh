#!/bin/sh
# Starts as root only to apply PUID/PGID, then drops to that user for good.
# If the container is started with --user, it runs as that user unchanged.
set -eu

umask "${UMASK:-002}"

if [ "$(id -u)" = "0" ]; then
  PUID="${PUID:-99}"
  PGID="${PGID:-100}"
  case "$PUID$PGID" in
    *[!0-9]*) echo "PUID and PGID must be numbers" >&2; exit 1 ;;
  esac
  if [ "$PUID" = "0" ]; then
    echo "Refusing to run as root (PUID=0). Set PUID to a normal user." >&2
    exit 1
  fi
  groupmod -o -g "$PGID" mediamaster
  usermod -o -u "$PUID" -g "$PGID" mediamaster
  # Only /config is ever chowned. /data (the media) is never touched here.
  if [ "$(stat -c %u:%g /config)" != "$PUID:$PGID" ]; then
    chown -R "$PUID:$PGID" /config
  fi
  # Phase 9: when the GPU is passed in (--device /dev/dri:/dev/dri), the app's user joins the
  # render device's group so Compress can use Intel Quick Sync; nothing else changes.
  EXTRA_GROUPS=""
  for dev in /dev/dri/renderD*; do
    [ -e "$dev" ] || continue
    gid="$(stat -c %g "$dev")"
    case ",$EXTRA_GROUPS," in *",$gid,"*) ;; *) EXTRA_GROUPS="${EXTRA_GROUPS:+$EXTRA_GROUPS,}$gid" ;; esac
  done
  if [ -n "$EXTRA_GROUPS" ]; then
    exec setpriv --reuid="$PUID" --regid="$PGID" --groups="$PGID,$EXTRA_GROUPS" -- "$@"
  fi
  exec setpriv --reuid="$PUID" --regid="$PGID" --init-groups -- "$@"
fi

exec "$@"
