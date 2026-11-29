#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
DEST="${OPENCOMPUTER_OUTPUT:-build/opencomputer-native}"
mkdir -p "$(dirname "$DEST")"
SDK="$(xcrun --sdk macosx --show-sdk-path)"
ARCH="${OPENCOMPUTER_ARCH:-$(uname -m)}"
xcrun --sdk macosx swiftc -O -sdk "$SDK" -target "${ARCH}-apple-macos14.0" native/*.swift -o "$DEST.new" -framework AppKit -framework ApplicationServices -framework ScreenCaptureKit -framework Vision
codesign --force --sign - --identifier cc.opencomputer.helper "$DEST.new"
# Swap in one step so helpers that are already running keep their old binary.
mv -f "$DEST.new" "$DEST"
