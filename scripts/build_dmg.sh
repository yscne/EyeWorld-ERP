#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
ROOT="$(pwd)"
PY="$ROOT/runtime/venv/bin/python"
ARCH="$(uname -m)"

echo "==> Checking PyInstaller in runtime/venv"
if ! "$PY" -c "import PyInstaller" >/dev/null 2>&1; then
  "$ROOT/runtime/venv/bin/pip" install pyinstaller
fi

echo "==> Generating macOS .icns icon from silvan-logo.svg"
mkdir -p "$ROOT/build/AppIcon.iconset"
if command -v magick >/dev/null 2>&1; then
  magick -background none "$ROOT/optiflow/static/silvan-logo.svg" -resize 1024x1024 "$ROOT/build/icon_1024.png"
  for sz in 16 32 128 256 512; do
    sips -z "$sz" "$sz" "$ROOT/build/icon_1024.png" --out "$ROOT/build/AppIcon.iconset/icon_${sz}x${sz}.png" >/dev/null
    sz2=$((sz * 2))
    sips -z "$sz2" "$sz2" "$ROOT/build/icon_1024.png" --out "$ROOT/build/AppIcon.iconset/icon_${sz}x${sz}@2x.png" >/dev/null
  done
  iconutil -c icns "$ROOT/build/AppIcon.iconset" -o "$ROOT/build/silvan-logo.icns"
fi

echo "==> Building OptiFlow.app via PyInstaller"
"$ROOT/runtime/venv/bin/pyinstaller" optiflow.spec --clean --noconfirm

echo "==> Packaging .dmg with /Applications shortcut"
STAGE="$ROOT/build/dmg_stage"
rm -rf "$STAGE"
mkdir -p "$STAGE"
cp -R "$ROOT/dist/OptiFlow.app" "$STAGE/OptiFlow.app"
ln -s /Applications "$STAGE/Applications"

DMG_NAME="Silvan-Eye-World-macOS-${ARCH}.dmg"
hdiutil create -volname "Silvan Eye World" -srcfolder "$STAGE" -ov -format UDZO "$ROOT/dist/$DMG_NAME"
rm -rf "$STAGE"

echo "==> Done: $ROOT/dist/$DMG_NAME"
ls -lh "$ROOT/dist/$DMG_NAME"
