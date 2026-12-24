#!/usr/bin/env bash
# Check, build and sign the Android app on this computer, and publish it as a GitHub release.
#
#   tools/release_android.sh              # build and sign into android/dist, publish nothing
#   tools/release_android.sh --publish    # the same, then tag the commit and create the release
#
# The signing details come from android/keystore.properties, or from the file in
# BIFLOK_SIGNING_FILE (default ~/.local/share/biflok-android-signing/keystore.properties).
# See "Release signing" in android/README.md. The script never prints them.
set -euo pipefail
cd "$(dirname "$0")/.."

# The published app's certificate. A phone refuses an update signed with any other key.
certificate="${BIFLOK_ANDROID_CERTIFICATE:-247ffe0bcf85e58ccba8355540ae732e849cf6c11891249b0edf8406d350b11c}"
signing="${BIFLOK_SIGNING_FILE:-$HOME/.local/share/biflok-android-signing/keystore.properties}"
publish=0
case "${1:-}" in
  "") ;;
  --publish) publish=1 ;;
  *) echo "Unknown option: $1" >&2; exit 2 ;;
esac
stop() { echo "$*" >&2; exit 1; }

version="$(sed -n 's/^VERSION_NAME=//p' android/version.properties | tr -d '\r' | head -n1)"
[ -n "$version" ] || stop "VERSION_NAME is missing from android/version.properties."
tag="android-v$version"
notes="$(awk -v heading="## $version" '
  $0 == heading || index($0, heading " ") == 1 { inside=1; next }
  inside && /^##[[:space:]]/ { exit }
  inside { print }' android/CHANGELOG.md)"
[ -n "${notes//[[:space:]]/}" ] || stop "android/CHANGELOG.md has no section for $version."

if [ "$publish" = 1 ]; then
  [ -z "$(git status --porcelain)" ] || stop "Commit or remove the changes in this checkout first."
  git fetch -q origin main
  git merge-base --is-ancestor HEAD origin/main || stop "This commit is not on main yet."
  [ -z "$(git ls-remote origin "refs/tags/$tag")" ] || stop "$tag exists already. Raise VERSION_NAME first."
  gh auth status >/dev/null 2>&1 || stop "Sign in with gh auth login first."
fi

properties=android/keystore.properties
if [ ! -e "$properties" ]; then
  [ -f "$signing" ] || stop "No signing details: neither $properties nor $signing exists."
  ln -s "$signing" "$properties"
  trap 'rm -f "$properties"' EXIT
fi

export ANDROID_HOME="${ANDROID_HOME:-${ANDROID_SDK_ROOT:-$HOME/Android/Sdk}}"
apksigner="$(find "$ANDROID_HOME/build-tools" -type f -name apksigner 2>/dev/null | sort -V | tail -n1)"
[ -n "$apksigner" ] || stop "No apksigner under $ANDROID_HOME/build-tools."

(cd android && ./gradlew --console=plain -q ktlintCheck lintDebug testDebugUnitTest assembleRelease)

apk=android/app/build/outputs/apk/release/app-release.apk
[ -f "$apk" ] || stop "No signed APK came out; look at the signing details."
signed="$("$apksigner" verify --print-certs "$apk" | sed -n 's/.*certificate SHA-256 digest: //p' | sort -u)"
[ "$signed" = "$certificate" ] ||
  stop "Signed with another key ($signed). Phones with the app would refuse this update."

mkdir -p android/dist
cp "$apk" "android/dist/biflok-$version.apk"
(cd android/dist && sha256sum "biflok-$version.apk" | tee "biflok-$version.apk.sha256")
echo "Signed with the published app's key: android/dist/biflok-$version.apk"
[ "$publish" = 1 ] || exit 0

git tag "$tag"
git push -q origin "refs/tags/$tag"
gh release create "$tag" --verify-tag --title "$tag" --notes "$notes" \
  "android/dist/biflok-$version.apk" "android/dist/biflok-$version.apk.sha256"
