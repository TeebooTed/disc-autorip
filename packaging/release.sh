#!/bin/bash
# Cut a release and update the Homebrew formula.
#   packaging/release.sh 1.0.1 [owner/repo] [path to your homebrew-tap clone]
# 1. Checks that disc_autorip/config.py's __version__ matches, and that the working tree is clean.
# 2. Tags v<version> and pushes the tag (GitHub then serves the source tarball).
# 3. Downloads that tarball, computes its SHA-256, and writes Formula/disc-autorip.rb into the tap.
# Then commit and push the tap. Users install with:  brew install <owner>/tap/disc-autorip
set -euo pipefail
v="${1:?usage: packaging/release.sh VERSION [owner/repo] [tap-dir]}"
repo="${2:-TeebooTed/disc-autorip}"
tap="${3:-../homebrew-tap}"
cd "$(dirname "$0")/.."

grep -q "^__version__ = \"$v\"" disc_autorip/config.py || { echo "disc_autorip/config.py says $(grep '^__version__' disc_autorip/config.py); update it to \"$v\" first."; exit 1; }
[ -z "$(git status --porcelain)" ] || { echo "Commit or stash your changes first."; exit 1; }
[ -d "$tap/.git" ] || { echo "No tap clone at $tap. Create github.com/${repo%%/*}/homebrew-tap and clone it there."; exit 1; }

git tag -a "v$v" -m "disc-autorip $v"
git push origin "v$v"

url="https://github.com/$repo/archive/refs/tags/v$v.tar.gz"
echo "Waiting for $url ..."
for i in $(seq 30); do curl -fsI "$url" >/dev/null 2>&1 && break; sleep 2; done
sha=$(curl -fsSL "$url" | shasum -a 256 | cut -d' ' -f1)

mkdir -p "$tap/Formula"
sed -e "s|@VERSION@|$v|g" -e "s|@URL@|$url|g" -e "s|@SHA256@|$sha|g" -e "s|@REPO@|$repo|g" \
    packaging/homebrew/disc-autorip.rb.in | grep -v "^# Homebrew formula template\|^# and writes the result" > "$tap/Formula/disc-autorip.rb"
echo "Wrote $tap/Formula/disc-autorip.rb (sha256 $sha)."
echo "Next: cd $tap && brew audit --strict --formula Formula/disc-autorip.rb && git commit -am 'disc-autorip $v' && git push"
