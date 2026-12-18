#!/bin/sh
# Starts the image the way a user would and checks it end to end, without a drive:
#   packaging/docker/smoke-test.sh IMAGE
# runs as PUID 1000, seeds config.ini, sets the MakeMKV key, serves the settings screen behind a password,
# reports healthy, and stops within a few seconds of `docker stop`.
set -eu
IMAGE="$1"; NAME="dar-smoke-$$"; PORT="${PORT:-18765}"
LIB="$(mktemp -d)"; JAR="$(mktemp)"; VOL="$NAME-data"
cleanup() { docker rm -f "$NAME" >/dev/null 2>&1 || true; docker volume rm "$VOL" >/dev/null 2>&1 || true
            rm -rf "$LIB" "$JAR" 2>/dev/null || sudo rm -rf "$LIB" "$JAR" 2>/dev/null || true; }
trap cleanup EXIT
fail() { echo "FAIL: $*" >&2; docker logs "$NAME" 2>&1 | tail -30 >&2; exit 1; }
chmod 777 "$LIB"
KEY="T-smoketest0123456789abcdefghijklmnopqrstuvwxyz"
docker run -d --name "$NAME" -e PUID=1000 -e PGID=1000 -e MAKEMKV_KEY="$KEY" \
  -v "$VOL":/data -v "$LIB":/library -p "127.0.0.1:$PORT:8765" "$IMAGE" >/dev/null
for i in $(seq 60); do curl -fs -o /dev/null "http://127.0.0.1:$PORT/" && break; sleep 1; done
curl -fs "http://127.0.0.1:$PORT/" | grep -q "Sign in" || fail "no sign-in page"
test "$(curl -s -o /dev/null -w '%{http_code}' -X POST -H 'X-Token: x' "http://127.0.0.1:$PORT/api/action")" = 403 \
  || fail "API answered without a session"
PW="$(docker exec "$NAME" cat /data/secrets/ui-password)"
docker logs "$NAME" 2>&1 | grep -q "settings password: $PW" || fail "password not in the log"
test "$(curl -s -o /dev/null -w '%{http_code}' --data-urlencode "password=$PW" -c "$JAR" "http://127.0.0.1:$PORT/login")" = 303 \
  || fail "sign-in refused"
TOKEN="$(curl -fs -b "$JAR" "http://127.0.0.1:$PORT/" | sed -n 's/.*const TOKEN = "\([^"]*\)".*/\1/p')"
test -n "$TOKEN" || fail "no token after sign-in"
curl -fs -b "$JAR" -H "X-Token: $TOKEN" "http://127.0.0.1:$PORT/api/state" > /dev/null || fail "state API"
docker exec "$NAME" sh -c 'test "$(stat -c %u /data/config.ini)" = 1000' || fail "config.ini not owned by PUID"
docker exec "$NAME" grep -q "library_folder = /library" /data/config.ini || fail "config.ini not seeded"
docker exec "$NAME" grep -q "app_Key = \"$KEY\"" /data/home/.MakeMKV/settings.conf || fail "MakeMKV key not set"
docker exec "$NAME" sh -c 'ps -o user= -p "$(cat /data/state/serve.pid)"' | grep -qv root || fail "running as root"
docker exec "$NAME" grep -q 'app_UpdateEnable = "0"' /data/home/.MakeMKV/settings.conf || fail "MakeMKV update check left on"
docker exec "$NAME" autorip --check --json | grep -q "No key in MakeMKV" && fail "the setup check doesn't see the MakeMKV key"
# The smoke-test key is made up: MakeMKV itself must call it invalid, and the setup check must say so.
for i in $(seq 30); do docker exec "$NAME" autorip --check --json | grep -q "MakeMKV says the key is invalid" && break; sleep 1; done
docker exec "$NAME" autorip --check --json | grep -q "MakeMKV says the key is invalid" || fail "a key MakeMKV refuses isn't reported"
docker exec "$NAME" sh -c 'HOME=/tmp makemkvcon -r --cache=1 info disc:9999' | grep -m1 '^MSG:1005' || fail "makemkvcon didn't start"
for i in $(seq 40); do [ "$(docker inspect -f '{{.State.Health.Status}}' "$NAME")" = healthy ] && break; sleep 2; done
[ "$(docker inspect -f '{{.State.Health.Status}}' "$NAME")" = healthy ] || fail "not healthy"
start=$(date +%s); docker stop "$NAME" >/dev/null; took=$(( $(date +%s) - start ))
[ "$took" -lt 15 ] || fail "docker stop took ${took}s"
[ "$(docker inspect -f '{{.State.ExitCode}}' "$NAME")" = 0 ] || fail "exit code $(docker inspect -f '{{.State.ExitCode}}' "$NAME")"
echo "smoke test passed"
