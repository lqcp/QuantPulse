#!/usr/bin/env bash
# Usage from repo root: bash ci/android-build.sh [output.apk]
# Linux, JDK 17, Python 3.10+, Android SDK platform 35 and Build Tools 35.0.0.
# Produces only an unsigned APK. No credentials or network access required.
set -euo pipefail
export LC_ALL=C.UTF-8 TZ=UTC
unset CLASSPATH JAVA_TOOL_OPTIONS JDK_JAVA_OPTIONS _JAVA_OPTIONS
if (( $# > 1 )); then echo 'Expected at most one output path' >&2; exit 2; fi
out=${1:-dist/QuantPulse-unsigned.apk}
root=$(cd -- "$(dirname -- "$0")/.." && pwd)
mobile="$root/numeric/mobile"
sdk=${ANDROID_HOME:-${ANDROID_SDK_ROOT:-}}
: "${sdk:?Set ANDROID_HOME to your Android SDK}"
tools="$sdk/build-tools/35.0.0"
jar="$sdk/platforms/android-35/android.jar"
for tool in aapt2 d8 zipalign; do
    [[ -x "$tools/$tool" ]] || { echo "Missing $tools/$tool" >&2; exit 2; }
done
[[ -f "$jar" ]] || { echo "Missing $jar" >&2; exit 2; }
python3 -B "$root/release15/render.py"

mkdir -p -- "$(dirname -- "$out")"
work=$(mktemp -d -- "$(dirname -- "$out")/.android-build.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
mkdir "$work/classes" "$work/dex"
javac -source 8 -target 8 -Xlint:-options -g:none -proc:none -encoding UTF-8 \
    -cp "$jar" -d "$work/classes" "$mobile"/android/*.java
mapfile -d '' -t classes < <(find "$work/classes" -type f -name '*.class' -print0 | sort -z)
(( ${#classes[@]} > 0 ))
"$tools/d8" --release --min-api 26 --lib "$jar" --output "$work/dex" "${classes[@]}"
"$tools/aapt2" compile --no-crunch --dir "$mobile/res" -o "$work/resources.zip"
"$tools/aapt2" link -I "$jar" --manifest "$mobile/AndroidManifest.xml" \
    -A "$mobile/assets" -o "$work/resources.apk" "$work/resources.zip"

apk="$work/unsigned.apk"
python3 -IB "$root/ci/validate_unsigned.py" "$work/resources.apk" "$work/dex" "$apk" "$tools/aapt2"
"$tools/zipalign" -c 4 "$apk"
mv -fT -- "$apk" "$out"
sha256sum -- "$out"
