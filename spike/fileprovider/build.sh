#!/bin/bash
# Build + install the Vaelo File Provider SPIKE with only the free command-line tools (no Xcode, no Apple account).
# Result: /Applications/Vaelo.app (host app) with VaeloFPExt.appex inside; running the host registers a drive named "Vaelo".
# Afterwards turn it on once: System Settings > General > Login Items & Extensions > File Providers > Vaelo.
# `Vaelo.app/Contents/MacOS/VaeloFPSpike remove` removes the drive again. Re-registering (remove + add) resets the switch.
set -euo pipefail
cd "$(dirname "$0")"; ROOT=../..; SDK=$(xcrun --show-sdk-path); A=build/VaeloFPSpike.app; X=$A/Contents/PlugIns/VaeloFPExt.appex
rm -rf build; mkdir -p $A/Contents/MacOS $A/Contents/Resources $X/Contents/MacOS $X/Contents/Resources
swiftc -sdk "$SDK" -target arm64-apple-macos13 -module-name VaeloFPExt -parse-as-library -application-extension -O \
  -framework FileProvider -Xlinker -e -Xlinker _NSExtensionMain Extension.swift -o $X/Contents/MacOS/VaeloFPExt
swiftc -sdk "$SDK" -target arm64-apple-macos13 -module-name VaeloFPSpike -O -framework FileProvider Host.swift -o $A/Contents/MacOS/VaeloFPSpike
cp $ROOT/design/assets/AppIcon.icns $A/Contents/Resources/; cp $ROOT/design/assets/AppIcon.icns $X/Contents/Resources/
# Our own sidebar symbol: design/symbol/Assets.car is compiled by .github/workflows/symbol.yml (Apple's actool on a free GitHub Mac).
# The "uploading" badge: a UTI that conforms to com.apple.icon-decoration.badge, with its icon in the extension (see Info.plist below).
mkdir -p build/badge.iconset
for sz in 16 32 64 128 256 512; do sips -z $sz $sz $ROOT/design/assets/badge-uploading-1024.png --out build/badge.iconset/icon_${sz}x${sz}.png >/dev/null; sips -z $((sz*2)) $((sz*2)) $ROOT/design/assets/badge-uploading-1024.png --out build/badge.iconset/icon_${sz}x${sz}@2x.png >/dev/null; done
iconutil -c icns build/badge.iconset -o $X/Contents/Resources/UploadBadge.icns
if [ -f $ROOT/design/symbol/Assets.car ]; then cp $ROOT/design/symbol/Assets.car $X/Contents/Resources/; SIDEBAR_SYMBOL=${SIDEBAR_SYMBOL:-vaelo}; fi
COMMON='<key>CFBundleInfoDictionaryVersion</key><string>6.0</string><key>CFBundleDevelopmentRegion</key><string>en</string><key>CFBundleSupportedPlatforms</key><array><string>MacOSX</string></array><key>DTPlatformName</key><string>macosx</string><key>DTSDKName</key><string>macosx13.3</string><key>CFBundleShortVersionString</key><string>0.1</string><key>CFBundleVersion</key><string>1</string><key>LSMinimumSystemVersion</key><string>13.0</string><key>CFBundleName</key><string>Vaelo</string><key>CFBundleDisplayName</key><string>Vaelo</string><key>CFBundleIconFile</key><string>AppIcon</string>'
HEAD='<?xml version="1.0" encoding="UTF-8"?><!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd"><plist version="1.0"><dict>'
echo "$HEAD$COMMON<key>CFBundleIdentifier</key><string>app.vaelo.fpspike</string><key>CFBundleExecutable</key><string>VaeloFPSpike</string><key>CFBundlePackageType</key><string>APPL</string><key>NSPrincipalClass</key><string>NSApplication</string><key>LSUIElement</key><true/></dict></plist>" > $A/Contents/Info.plist
echo "$HEAD$COMMON<key>CFBundleIdentifier</key><string>app.vaelo.fpspike.ext</string><key>CFBundleExecutable</key><string>VaeloFPExt</string><key>CFBundlePackageType</key><string>XPC!</string><key>CFBundleIcons</key><dict><key>CFBundlePrimaryIcon</key><dict><key>CFBundleSymbolName</key><string>${SIDEBAR_SYMBOL:-cloud.fill}</string></dict></dict><key>NSExtension</key><dict><key>NSExtensionPointIdentifier</key><string>com.apple.fileprovider-nonui</string><key>NSExtensionPrincipalClass</key><string>FileProviderExtension</string><key>NSExtensionFileProviderSupportsEnumeration</key><true/><key>NSExtensionFileProviderDocumentGroup</key><string>group.app.vaelo.fpspike</string><key>NSFileProviderDecorations</key><array><dict><key>Identifier</key><string>app.vaelo.fpspike.ext.uploading</string><key>BadgeImageType</key><string>app.vaelo.badge.uploading</string><key>Category</key><string>Badge</string><key>Label</key><string>Uploading to Telegram</string></dict></array></dict><key>UTExportedTypeDeclarations</key><array><dict><key>UTTypeIdentifier</key><string>app.vaelo.badge.uploading</string><key>UTTypeDescription</key><string>Uploading to Telegram</string><key>UTTypeConformsTo</key><array><string>com.apple.icon-decoration.badge</string></array><key>UTTypeIconFile</key><string>UploadBadge.icns</string></dict></array></dict></plist>" > $X/Contents/Info.plist
codesign --force --sign - --entitlements ext.entitlements --options runtime $X
codesign --force --sign - --entitlements app.entitlements --options runtime $A
codesign --verify --deep --strict $A
# A rebuild must NOT remove the domain: removing + re-adding resets the user's on/off switch. Set FORCE_REREGISTER=1 to do it anyway.
if [ "${FORCE_REREGISTER:-0}" = "1" ] && [ -x /Applications/Vaelo.app/Contents/MacOS/VaeloFPSpike ]; then /Applications/Vaelo.app/Contents/MacOS/VaeloFPSpike remove || true; fi
pkill -f VaeloFPExt || true; sleep 1                      # the running extension picks up the new code on its next launch
rm -rf /Applications/Vaelo.app; cp -R $A /Applications/Vaelo.app
/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f -R /Applications/Vaelo.app
pluginkit -a /Applications/Vaelo.app/Contents/PlugIns/VaeloFPExt.appex; sleep 2
/Applications/Vaelo.app/Contents/MacOS/VaeloFPSpike
echo "done. Now switch it on once in System Settings > Login Items & Extensions > File Providers."
