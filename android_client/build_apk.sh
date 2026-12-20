#!/usr/bin/env bash
set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
WIN_CLIENT_DIR="$SCRIPT_DIR"
WIN_OUT_APK="$REPO_DIR/EinkMonitor.apk"
APP_DIR="${BUILD_WORK_DIR:-$HOME/eink-monitor-client}"
BUILD_DIR="$APP_DIR/build"
ANDROID_JAR="${ANDROID_JAR:-/usr/lib/android-sdk/platforms/android-23/android.jar}"

mkdir -p "$APP_DIR/src/com/eink/monitor" "$APP_DIR/res/drawable"
if [ -f "$WIN_CLIENT_DIR/AndroidManifest.xml" ]; then
  tr -d '\r' < "$WIN_CLIENT_DIR/AndroidManifest.xml" > "$APP_DIR/AndroidManifest.xml"
fi
if [ -d "$WIN_CLIENT_DIR/src/com/eink/monitor" ]; then
  rm -f "$APP_DIR/src/com/eink/monitor/"*.java
  for f in "$WIN_CLIENT_DIR/src/com/eink/monitor/"*.java; do
    [ -f "$f" ] || continue
    tr -d '\r' < "$f" > "$APP_DIR/src/com/eink/monitor/$(basename "$f")"
  done
fi

rm -rf "$BUILD_DIR"
mkdir -p "$BUILD_DIR/gen" "$BUILD_DIR/obj" "$APP_DIR/res/drawable"

python3 - <<'PY'
import os
from PIL import Image, ImageDraw
img = Image.new("RGBA", (72, 72), (255, 255, 255, 255))
d = ImageDraw.Draw(img)
# Minimal monochrome wireless second-monitor icon
d.rounded_rectangle([6, 10, 65, 50], radius=6, outline=(0, 0, 0, 255), width=4)
d.line([24, 58, 47, 58], fill=(0, 0, 0, 255), width=4)
d.line([36, 50, 36, 58], fill=(0, 0, 0, 255), width=4)
# Stylized page-turn lines inside display
d.line([16, 22, 54, 22], fill=(0, 0, 0, 255), width=3)
d.line([16, 30, 48, 30], fill=(0, 0, 0, 255), width=3)
d.line([16, 38, 40, 38], fill=(0, 0, 0, 255), width=3)
img.save(os.path.expanduser("~/eink-monitor-client/res/drawable/ic_launcher.png"))
PY

aapt package -f -m \
  -J "$BUILD_DIR/gen" \
  -M "$APP_DIR/AndroidManifest.xml" \
  -S "$APP_DIR/res" \
  -I "$ANDROID_JAR"

javac -encoding UTF-8 -source 1.7 -target 1.7 \
  -bootclasspath "$ANDROID_JAR" \
  -d "$BUILD_DIR/obj" \
  "$BUILD_DIR/gen/com/eink/monitor/R.java" \
  "$APP_DIR/src/com/eink/monitor/"*.java

dalvik-exchange --dex --output="$BUILD_DIR/classes.dex" "$BUILD_DIR/obj"

aapt package -f \
  -M "$APP_DIR/AndroidManifest.xml" \
  -S "$APP_DIR/res" \
  -I "$ANDROID_JAR" \
  -F "$BUILD_DIR/unsigned.apk"

(cd "$BUILD_DIR" && aapt add unsigned.apk classes.dex)
zipalign -f 4 "$BUILD_DIR/unsigned.apk" "$BUILD_DIR/aligned.apk"

KEYSTORE="$HOME/eink-desktop/debug.keystore"
if [ ! -f "$KEYSTORE" ]; then
  mkdir -p "$HOME/eink-desktop"
  keytool -genkeypair -v -keystore "$KEYSTORE" \
    -storepass android -keypass android -alias eink \
    -keyalg RSA -keysize 2048 -validity 10000 \
    -dname "CN=EinkMonitor,O=Local,C=CN" >/dev/null 2>&1
fi

apksigner sign \
  --ks "$KEYSTORE" \
  --ks-pass pass:android \
  --key-pass pass:android \
  --ks-key-alias eink \
  --v1-signing-enabled true \
  --v2-signing-enabled false \
  --out "$APP_DIR/EinkMonitor.apk" \
  "$BUILD_DIR/aligned.apk"

if [ -d "$(dirname "$WIN_OUT_APK")" ]; then
  cp -f "$APP_DIR/EinkMonitor.apk" "$WIN_OUT_APK"
  ls -lh "$WIN_OUT_APK"
fi
ls -lh "$APP_DIR/EinkMonitor.apk"
echo "EINK_MONITOR_APK_SUCCESS"
