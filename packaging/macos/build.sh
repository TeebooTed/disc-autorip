#!/bin/bash
# Build disc-autorip.app with its own Python, sign it with a Developer ID, notarize it, and package it as a .dmg.
#
#   packaging/macos/build.sh VERSION [ARCH]        ARCH: arm64 (default) or x86_64
#
# Needs a Mac with Xcode or the command-line tools (swiftc, clang, codesign, hdiutil, xcrun).
#
# Signing and notarization (leave SIGN_IDENTITY empty for an unsigned local build, ad-hoc signed so it runs here):
#   SIGN_IDENTITY   "Developer ID Application: Your Name (TEAMID)", in your keychain
#   NOTARY_PROFILE  a profile saved with `xcrun notarytool store-credentials`, or instead
#   NOTARY_KEY, NOTARY_KEY_ID, NOTARY_ISSUER   an App Store Connect API key (.p8 path, key id, issuer id)
#   BUNDLE_ID       default io.github.disc-autorip
#   UPDATES_REPO    owner/name whose GitHub releases the app checks for updates (default TeebooTed/disc-autorip)
#
# Output: dist/disc-autorip-VERSION-ARCH.dmg and its .sha256
set -euo pipefail

VERSION="${1:?usage: build.sh VERSION [arm64|x86_64]}"
ARCH="${2:-arm64}"
BUNDLE_ID="${BUNDLE_ID:-io.github.disc-autorip}"
SIGN_IDENTITY="${SIGN_IDENTITY:-}"
UPDATES_REPO="${UPDATES_REPO:-TeebooTed/disc-autorip}"

# The macOS SDK, given to every compiler below: the Command Line Tools' swiftc can't find it on its own.
SDKROOT="${SDKROOT:-$(xcrun --sdk macosx --show-sdk-path 2>/dev/null || true)}"
if [ -z "$SDKROOT" ] || [ ! -d "$SDKROOT" ]; then
  echo "The macOS SDK wasn't found. Run  xcode-select --install  (or  sudo xcode-select --reset ) and try again." >&2
  exit 1
fi
export SDKROOT

# Python from python-build-standalone (relocatable CPython builds). Pinned with checksums from the release's SHA256SUMS.
PBS_TAG=20241016
PY_VERSION=3.12.7
case "$ARCH" in
  arm64)  PBS_ARCH=aarch64; PBS_SHA=4c18852bf9c1a11b56f21bcf0df1946f7e98ee43e9e4c0c5374b2b3765cf9508 ;;
  x86_64) PBS_ARCH=x86_64;  PBS_SHA=60c5271e7edc3c2ab47440b7abf4ed50fbc693880b474f74f05768f5b657045a ;;
  *) echo "ARCH must be arm64 or x86_64" >&2; exit 2 ;;
esac
PBS_FILE="cpython-${PY_VERSION}+${PBS_TAG}-${PBS_ARCH}-apple-darwin-install_only.tar.gz"
PBS_URL="https://github.com/astral-sh/python-build-standalone/releases/download/${PBS_TAG}/${PBS_FILE}"

# GNU ddrescue (recovery tier 3), built from source and shipped with its license and source code (GPL-2.0-or-later).
# Checksum as in Homebrew's formula for 1.30.
DDR_VERSION=1.30
DDR_SHA=2264622d309d6c87a1cfc19148292b8859a688e9bc02d4702f5cd4f288745542
DDR_FILE="ddrescue-${DDR_VERSION}.tar.lz"
DDR_URL="https://ftpmirror.gnu.org/ddrescue/${DDR_FILE}"

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
HERE="$ROOT/packaging/macos"
BUILD="$ROOT/build/macos-$ARCH"
APP="$BUILD/disc-autorip.app"
DIST="$ROOT/dist"
DMG="$DIST/disc-autorip-$VERSION-$ARCH.dmg"

rm -rf "$BUILD"; mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources/app/tools" "$DIST"

echo "== Python $PY_VERSION ($PBS_ARCH)"
CACHE="$ROOT/build/cache"; mkdir -p "$CACHE"
[ -f "$CACHE/$PBS_FILE" ] || curl -fL --retry 4 -o "$CACHE/$PBS_FILE" "$PBS_URL"
echo "$PBS_SHA  $CACHE/$PBS_FILE" | shasum -a 256 -c -
tar -xzf "$CACHE/$PBS_FILE" -C "$APP/Contents/Resources"          # -> Resources/python
PYLIB="$APP/Contents/Resources/python/lib/python${PY_VERSION%.*}"
# Only the standard library is used: drop what disc-autorip never loads.
rm -rf "$PYLIB/test" "$PYLIB/idlelib" "$PYLIB/tkinter" "$PYLIB/turtledemo" "$PYLIB/ensurepip" "$PYLIB/site-packages"/* \
       "$PYLIB"/lib-dynload/_tkinter* "$APP/Contents/Resources/python/lib"/{libtcl,libtk}* \
       "$APP/Contents/Resources/python/lib"/{tcl,tk,itcl,thread}* "$APP/Contents/Resources/python/include" \
       "$APP/Contents/Resources/python/share"
find "$APP/Contents/Resources/python" -name "__pycache__" -type d -prune -exec rm -rf {} +
"$APP/Contents/Resources/python/bin/python3" -c "import ssl, json, plistlib, http.server; print('python ok')" || \
  echo "(can't run the $ARCH Python on this Mac; skipped the smoke test)"

echo "== GNU ddrescue $DDR_VERSION"
[ -f "$CACHE/$DDR_FILE" ] || curl -fL --retry 4 -o "$CACHE/$DDR_FILE" "$DDR_URL" || \
  curl -fL --retry 4 -o "$CACHE/$DDR_FILE" "https://ftp.gnu.org/gnu/ddrescue/$DDR_FILE"
echo "$DDR_SHA  $CACHE/$DDR_FILE" | shasum -a 256 -c -
DDR_SRC="$BUILD/ddrescue-src"; mkdir -p "$DDR_SRC"
# .tar.lz: bsdtar reads lzip on recent macOS; otherwise use lzip (brew install lzip).
tar -xf "$CACHE/$DDR_FILE" -C "$DDR_SRC" 2>/dev/null || lzip -dc "$CACHE/$DDR_FILE" | tar -xf - -C "$DDR_SRC"
(cd "$DDR_SRC/ddrescue-$DDR_VERSION" && ./configure CXX=clang++ \
   CXXFLAGS="-O2 -arch $ARCH -mmacosx-version-min=11.0" LDFLAGS="-arch $ARCH -mmacosx-version-min=11.0" && make -j4)
mkdir -p "$APP/Contents/Resources/app/tools/bin" "$APP/Contents/Resources/licenses/ddrescue"
cp "$DDR_SRC/ddrescue-$DDR_VERSION/ddrescue" "$APP/Contents/Resources/app/tools/bin/ddrescue"
cp "$DDR_SRC/ddrescue-$DDR_VERSION/COPYING" "$APP/Contents/Resources/licenses/ddrescue/COPYING"
cp "$CACHE/$DDR_FILE" "$APP/Contents/Resources/licenses/ddrescue/"          # the corresponding source, as the GPL asks
cat > "$APP/Contents/Resources/licenses/README.txt" <<EOT
disc-autorip.app includes:
- CPython $PY_VERSION (python-build-standalone $PBS_TAG): Python Software Foundation License, see python/lib/python${PY_VERSION%.*}/LICENSE.txt
- GNU ddrescue $DDR_VERSION: GNU General Public License v2 or later, see ddrescue/COPYING.
  Its unmodified source code is ddrescue/$DDR_FILE, also at https://www.gnu.org/software/ddrescue/
MakeMKV, MKVToolNix and FFmpeg are not included.
EOT

echo "== disc-autorip files"
for f in autorip.py autorip_settings.py config.example.ini overrides.example.tsv LICENSE README.md; do
  cp "$ROOT/$f" "$APP/Contents/Resources/app/"
done
cp -R "$ROOT/ui" "$APP/Contents/Resources/app/ui"
cp -R "$ROOT/disc_autorip" "$APP/Contents/Resources/app/disc_autorip"
find "$APP/Contents/Resources/app" -name "__pycache__" -type d -prune -exec rm -rf {} +
cp "$ROOT/tools/hold_disc.c" "$APP/Contents/Resources/app/tools/"
xcrun clang -O2 -isysroot "$SDKROOT" -arch arm64 -arch x86_64 -mmacosx-version-min=11.0 -o "$APP/Contents/Resources/app/tools/hold_disc" \
  "$ROOT/tools/hold_disc.c" -framework DiskArbitration -framework CoreFoundation

echo "== the app (app/main.swift: the menu-bar app, the same source --build-app uses)"
xcrun swiftc -O -sdk "$SDKROOT" -target "$ARCH-apple-macos13.0" -o "$APP/Contents/MacOS/disc-autorip" "$ROOT/app/main.swift"
sed -e "s/__BUNDLE_ID__/$BUNDLE_ID/" -e "s/__VERSION__/$VERSION/" -e "s#__REPO__#$UPDATES_REPO#" \
  "$HERE/Info.plist" > "$APP/Contents/Info.plist"
# App icon from AppIcon.png (1024x1024, made from AppIcon.svg).
ICONSET="$BUILD/AppIcon.iconset"; mkdir -p "$ICONSET"
for s in 16 32 128 256 512; do
  sips -z $s $s "$HERE/AppIcon.png" --out "$ICONSET/icon_${s}x${s}.png" >/dev/null
  sips -z $((s * 2)) $((s * 2)) "$HERE/AppIcon.png" --out "$ICONSET/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$ICONSET" -o "$APP/Contents/Resources/AppIcon.icns"
printf 'APPL????' > "$APP/Contents/PkgInfo"

echo "== signing"
if [ -n "$SIGN_IDENTITY" ]; then
  SIGN=(codesign --force --timestamp --options runtime --sign "$SIGN_IDENTITY")
else
  echo "(no SIGN_IDENTITY: ad-hoc signing; this build can't be notarized or shared)"
  SIGN=(codesign --force --sign -)
fi
# Inside out: every Mach-O in the bundled Python, the helper, then the app itself.
while IFS= read -r -d '' f; do
  if file -b "$f" | grep -q "Mach-O"; then "${SIGN[@]}" --entitlements "$HERE/python.entitlements" "$f"; fi
done < <(find "$APP/Contents/Resources/python" -type f -print0)
"${SIGN[@]}" "$APP/Contents/Resources/app/tools/hold_disc"
"${SIGN[@]}" "$APP/Contents/Resources/app/tools/bin/ddrescue"
"${SIGN[@]}" "$APP"
codesign --verify --deep --strict --verbose=2 "$APP"

notarize() {
  [ -n "$SIGN_IDENTITY" ] || return 0
  if [ -n "${NOTARY_PROFILE:-}" ]; then
    xcrun notarytool submit "$1" --keychain-profile "$NOTARY_PROFILE" --wait
  elif [ -n "${NOTARY_KEY:-}" ]; then
    xcrun notarytool submit "$1" --key "$NOTARY_KEY" --key-id "$NOTARY_KEY_ID" --issuer "$NOTARY_ISSUER" --wait
  else
    echo "!! signed but NOT notarized: set NOTARY_PROFILE or NOTARY_KEY/NOTARY_KEY_ID/NOTARY_ISSUER" >&2; return 0
  fi
  xcrun stapler staple "$2"
}

echo "== notarizing the app"
ditto -c -k --keepParent "$APP" "$BUILD/disc-autorip.zip"
notarize "$BUILD/disc-autorip.zip" "$APP"

echo "== disk image"
STAGE="$BUILD/dmg"; mkdir -p "$STAGE"
ditto "$APP" "$STAGE/disc-autorip.app"
ln -s /Applications "$STAGE/Applications"
rm -f "$DMG"
hdiutil create -volname "disc-autorip" -srcfolder "$STAGE" -fs HFS+ -format UDZO -ov "$DMG"
[ -n "$SIGN_IDENTITY" ] && codesign --force --timestamp --sign "$SIGN_IDENTITY" "$DMG"
echo "== notarizing the disk image"
notarize "$DMG" "$DMG"
[ -n "$SIGN_IDENTITY" ] && spctl --assess --type open --context context:primary-signature --verbose "$DMG" || true

(cd "$DIST" && shasum -a 256 "$(basename "$DMG")" > "$(basename "$DMG").sha256")
echo "built $DMG"
