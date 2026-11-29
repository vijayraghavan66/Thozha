#!/bin/bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../../.." && pwd)"
APP="${THOZHA_FIXTURE_APP:-/tmp/ThozhaNativeControlFixture.app}"
mkdir -p "$APP/Contents/MacOS"
cat > "$APP/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleExecutable</key><string>ThozhaNativeControlFixture</string>
<key>CFBundleIdentifier</key><string>com.thozha.fixture</string>
<key>CFBundleName</key><string>Thozha Native Control Fixture</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>ThozhaBackgroundAXSafe</key><true/>
<key>LSMinimumSystemVersion</key><string>14.0</string>
<key>NSHighResolutionCapable</key><true/>
</dict></plist>
PLIST
SDK="$(xcrun --sdk macosx --show-sdk-path)"
xcrun --sdk macosx swiftc -sdk "$SDK" -target "$(uname -m)-apple-macos14.0" \
  "$ROOT/openjarvis/tests/native_mac_fixture/main.swift" -o "$APP/Contents/MacOS/ThozhaNativeControlFixture" -framework AppKit
codesign --force --sign - --identifier com.thozha.fixture "$APP"
echo "$APP"
