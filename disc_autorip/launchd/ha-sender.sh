#!/bin/sh
# Disc Autorip: delivers queued Home Assistant notifications. Based on Dale's ha_sender.sh (2026-12-17).
# Started by run-trigger.sh beside autorip (see there for why). Each state/ha_spool/*.req file is written by
# disc_autorip/notify.py, one "key value" per line:
#   token_service ha-token        the keychain item holding the Home Assistant token
#   token_account ha              the older setup's item, tried when the first has none
#   post http://ha:8123/api/services/notify/mobile_app_x
#   body {"title": ...}            the JSON to post to the url just before it (one line)
# The token is read from the keychain here and given to curl on stdin, never on a command line or in a file.
# Delivered files are removed; ones that fail go to state/ha_spool_failed. Exits once autorip is gone and the
# queue is empty.
# usage: ha-sender.sh SPOOLDIR AUTORIP_PID
SPOOL="$1"; APID="$2"
D="${DISC_AUTORIP_HOME:-$(dirname "$(dirname "$SPOOL")")}"
LOG="$D/logs/autorip.log"
FAILED="$D/state/ha_spool_failed"
SECURITY="${DISC_AUTORIP_SECURITY:-/usr/bin/security}"
CURL="${DISC_AUTORIP_CURL:-/usr/bin/curl}"
mkdir -p "$D/logs"
logline() { echo "$(date '+%Y-%m-%d %H:%M:%S') $1" >> "$LOG"; }
fail() { mkdir -p "$FAILED"; mv "$1" "$FAILED/" 2>/dev/null || rm -f "$1"; }

token_for() {   # token_service token_account
  T=""
  [ -n "$1" ] && T=$("$SECURITY" find-generic-password -s "$1" -w 2>/dev/null)
  [ -z "$T" ] && [ -n "$2" ] && T=$("$SECURITY" find-generic-password -a "$2" -w 2>/dev/null)
}

post() {   # url body what -> 0 when HA answered 2xx
  ERR="$SPOOL/.curl-err.$$"
  code=$(printf 'header = "Authorization: Bearer %s"\n' "$T" | "$CURL" -sS -m 15 -o /dev/null -w '%{http_code}' -K - \
         -H "Content-Type: application/json" --data-binary "$2" "$1" 2>"$ERR")
  rc=$?
  case "$code" in
    2??) logline "HA $3 HTTP $code (sent by the Home Assistant sender)"; rm -f "$ERR"; return 0 ;;
  esac
  logline "HA $3 failed: sender curl exit $rc, HTTP ${code:-0}: $(head -c 160 "$ERR" 2>/dev/null)"
  rm -f "$ERR"; return 1
}

send_one() {
  f="$1"; svc=""; acct=""; url=""; ok=1; n=0
  T=""
  while IFS= read -r line || [ -n "$line" ]; do
    key=${line%% *}; value=${line#* }
    case "$key" in
      token_service) svc=$value ;;
      token_account) acct=$value ;;
      post) url=$value ;;
      body)
        [ -n "$T" ] || token_for "$svc" "$acct"
        if [ -z "$T" ]; then logline "HA notify skipped: no token in the keychain (save one in the settings screen)"; ok=0; break; fi
        what=notify; [ "$n" -gt 0 ] && what=chime
        post "$url" "$value" "$what" || { [ "$n" = 0 ] && ok=0; }
        n=$((n+1)) ;;
    esac
  done < "$f"
  T=""
  if [ "$ok" = 1 ] && [ "$n" -gt 0 ]; then rm -f "$f"; else fail "$f"; fi
}

idle=0
while :; do
  found=0
  for f in "$SPOOL"/*.req; do
    [ -f "$f" ] || continue
    found=1; send_one "$f"
  done
  if kill -0 "$APID" 2>/dev/null; then idle=0; else
    [ "$found" = 0 ] && idle=$((idle+1))
    [ "$idle" -ge 3 ] && exit 0
  fi
  sleep 1
done
