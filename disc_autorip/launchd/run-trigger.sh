#!/bin/sh
# Disc Autorip: what the background job (LaunchAgent) runs on a Mac when Disc Autorip isn't the app.
# Based on Dale's run_autorip_launchd.sh (2026-12-17).
#
# macOS Local Network privacy can keep Python, and every program Python starts, off the local network when launchd
# runs it in the background, so Home Assistant notifications fail with "No route to host". Programs started from
# this /bin/sh script are allowed. So autorip queues its Home Assistant notifications in state/ha_spool
# (AUTORIP_HA_SPOOL) and ha-sender.sh, started here beside it (not by it), delivers them with /usr/bin/curl.
#
# usage: run-trigger.sh LAUNCHER... --trigger      (the data folder comes from DISC_AUTORIP_HOME)
D="${DISC_AUTORIP_HOME:?DISC_AUTORIP_HOME is not set}"
HERE=$(cd "$(dirname "$0")" && pwd)
SPOOL="$D/state/ha_spool"
mkdir -p "$SPOOL"
export AUTORIP_HA_SPOOL="$SPOOL"
"$@" &
APID=$!
/bin/sh "$HERE/ha-sender.sh" "$SPOOL" "$APID" &
trap 'kill "$APID" 2>/dev/null' TERM INT HUP
wait "$APID"
RC=$?
# Let the sender deliver anything queued just before autorip finished (launchd ends what's left when the job exits).
wait
exit $RC
