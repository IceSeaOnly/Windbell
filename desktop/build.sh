#!/bin/bash
set -eu
cd "$(dirname "$0")/.."
app="风铃.app/Contents"
scratch="$(mktemp -d)"
trap 'rm -rf "$scratch"' EXIT
mkdir -p "$app/MacOS" "$app/Resources" "$scratch/Chime.iconset" extension/art
swift desktop/Brand/Icons.swift desktop/Brand/chime-master.png extension/art "$scratch/Chime.iconset"
iconutil -c icns "$scratch/Chime.iconset" -o "$app/Resources/Chime.icns"
cp extension/art/chime.png "$app/Resources/ChimeMark.png"
cp desktop/Info.plist "$app/Info.plist"
swiftc -target "$(uname -m)-apple-macosx13.0" -O -framework SwiftUI -framework AppKit -lsqlite3 desktop/TraceQuiet.swift -o "$app/MacOS/风铃"
codesign --force --sign - --identifier local.tracequiet.desktop 风铃.app
