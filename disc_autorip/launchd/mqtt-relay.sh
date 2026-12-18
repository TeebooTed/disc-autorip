#!/bin/sh
# Disc Autorip: the Home Assistant (MQTT) bridge on a Mac, run by its own LaunchAgent (<label>.mqtt).
#
# macOS Local Network privacy can keep Python, and every program Python starts, off the local network when launchd
# runs it in the background. Apple's tools started from this /bin/sh script are allowed, so the connection to the
# broker is made here, by /usr/bin/nc (or /usr/bin/openssl for TLS), and the bridge (autorip --mqtt --relay)
# speaks MQTT to it through two named pipes. When the connection ends the script ends, and launchd starts it again
# a few seconds later; a change of broker settings is picked up the same way.
#
# usage: mqtt-relay.sh LAUNCHER...      (the data folder comes from DISC_AUTORIP_HOME)
D="${DISC_AUTORIP_HOME:?DISC_AUTORIP_HOME is not set}"
NC="${DISC_AUTORIP_NC:-/usr/bin/nc}"
OPENSSL="${DISC_AUTORIP_OPENSSL:-/usr/bin/openssl}"
EP=$("$@" --mqtt-endpoint)
if [ $? -ne 0 ] || [ -z "$EP" ]; then
  sleep "${DISC_AUTORIP_RELAY_IDLE:-600}"; exit 0       # MQTT is off or has no broker: look again later
fi
read -r H P TLS INSECURE <<END
$EP
END
DIR=$(mktemp -d "${TMPDIR:-/tmp}/disc-autorip-mqtt.XXXXXX") || exit 1
CONN=""; PY=""
cleanup() {
  [ -n "$PY" ] && kill "$PY" 2>/dev/null
  [ -n "$CONN" ] && kill "$CONN" 2>/dev/null
  rm -rf "$DIR"
}
trap cleanup EXIT
trap 'exit 0' TERM INT HUP
mkfifo "$DIR/up" "$DIR/down" || exit 1
if [ "$TLS" = 1 ]; then
  if [ "$INSECURE" = 1 ]; then
    "$OPENSSL" s_client -quiet -connect "$H:$P" -servername "$H" < "$DIR/up" > "$DIR/down" &
  else
    "$OPENSSL" s_client -quiet -verify_return_error -connect "$H:$P" -servername "$H" < "$DIR/up" > "$DIR/down" &
  fi
else
  "$NC" "$H" "$P" < "$DIR/up" > "$DIR/down" &
fi
CONN=$!
"$@" --mqtt --relay "$DIR/down" "$DIR/up" &
PY=$!
wait "$PY"
RC=$?
PY=""
exit $RC
