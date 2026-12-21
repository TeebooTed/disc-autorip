#!/bin/sh
# Rebuild ui/dashboard.css from ui/dashboard.src.css with the Tailwind CLI. Needs Node.js, and only to change the
# dashboard's look: the built file is committed, so running disc-autorip needs neither Node nor the internet.
#   tools/build-dashboard-css.sh
set -eu
cd "$(dirname "$0")/.."
TAILWIND_VERSION=4.3.5
work=$(mktemp -d); trap 'rm -rf "$work"' EXIT
npm install --silent --no-audit --no-fund --prefix "$work" "tailwindcss@$TAILWIND_VERSION" "@tailwindcss/cli@$TAILWIND_VERSION"
cp ui/dashboard.src.css ui/dashboard.html "$work/"
"$work/node_modules/.bin/tailwindcss" -i "$work/dashboard.src.css" -o "$work/dashboard.css" --minify
{ printf '/* Built from dashboard.src.css by tools/build-dashboard-css.sh (Tailwind CSS %s). Do not edit. */\n' \
    "$TAILWIND_VERSION"; cat "$work/dashboard.css"; } > ui/dashboard.css
echo "ui/dashboard.css: $(wc -c < ui/dashboard.css) bytes"
