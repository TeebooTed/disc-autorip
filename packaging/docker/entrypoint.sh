#!/bin/sh
# disc-autorip container start.
#   docker run ... ghcr.io/OWNER/disc-autorip              -> autorip --serve
#   docker run ... ghcr.io/OWNER/disc-autorip --check      -> autorip --check (any autorip option)
#   docker run ... ghcr.io/OWNER/disc-autorip sh           -> a shell
# With PUID (and PGID) set, it runs as that user, so files in the library belong to you rather than root. The
# drive's and /dev/fuse's groups are added to that user, whatever their numbers are on this host.
set -eu
DATA="${DISC_AUTORIP_HOME:-/data}"
case "${1:-}" in -*|"") set -- autorip "$@" ;; esac

if [ "$(id -u)" = 0 ] && [ -n "${PUID:-}" ]; then
  PGID="${PGID:-$PUID}"
  case "$PUID$PGID" in *[!0-9]*) echo "PUID and PGID must be numbers (got PUID=$PUID PGID=$PGID)" >&2; exit 2 ;; esac
  if [ "$PUID" != 0 ]; then
    groups="$PGID"
    for d in /dev/sr* /dev/sg* /dev/fuse; do
      [ -e "$d" ] || continue
      g="$(stat -c %g "$d")"
      case ",$groups," in *",$g,"*) ;; *) groups="$groups,$g" ;; esac
    done
    getent group "$PGID" >/dev/null 2>&1 || groupadd -o -g "$PGID" autorip
    getent passwd "$PUID" >/dev/null 2>&1 || useradd -o -u "$PUID" -g "$PGID" -d "$HOME" -M -s /usr/sbin/nologin autorip
    mkdir -p "$DATA" "$HOME"
    # The data folder is ours: hand it over (not the library, which you mounted with its own owner).
    find "$DATA" "$HOME" -xdev \( ! -user "$PUID" -o ! -group "$PGID" \) -exec chown -h "$PUID:$PGID" {} +
    # Capabilities dropped; setuid fusermount (tier 3's disc-image mount) still works.
    exec setpriv --reuid="$PUID" --regid="$PGID" --groups="$groups" --inh-caps=-all "$@"
  fi
fi
mkdir -p "$DATA" "$HOME"
exec "$@"
