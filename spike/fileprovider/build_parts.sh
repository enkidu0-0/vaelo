#!/bin/bash
# Builds the two native pieces with only the free command-line tools (no Xcode, no Apple account):
#   <OUT>/VaeloFPExt.appex   the Finder extension (signed ad-hoc with its sandbox + app-group entitlements)
#   <OUT>/vaelo-fp-host      the helper the app runs to register the drive (signed with the app-group entitlement)
# Usage: build_parts.sh <host-bundle-id> <extension-bundle-id> <app-group> <out-dir> [app-display-name]
#   e.g. app.vaelo  app.vaelo.fp  group.app.vaelo  /tmp/out          (the extension's id MUST start with the host app's id)
# tools/build_app.py calls this and puts the results inside the .app; build.sh is the older stand-alone spike installer.
set -euo pipefail
HOST_ID=$1; EXT_ID=$2; GROUP=$3; OUT=$4; APPNAME=${5:-Vaelo}
cd "$(dirname "$0")"; ROOT=../..; SDK=$(xcrun --show-sdk-path); X=$OUT/VaeloFPExt.appex
rm -rf "$OUT"; mkdir -p "$X"/Contents/MacOS "$X"/Contents/Resources
swiftc -sdk "$SDK" -target arm64-apple-macos13 -module-name VaeloFPExt -parse-as-library -application-extension -O \
  -framework FileProvider -Xlinker -e -Xlinker _NSExtensionMain Extension.swift -o "$X"/Contents/MacOS/VaeloFPExt
swiftc -sdk "$SDK" -target arm64-apple-macos13 -module-name VaeloFPHost -O -framework FileProvider FpHost.swift -o "$OUT/vaelo-fp-host"
cp "$ROOT"/design/assets/AppIcon.icns "$X"/Contents/Resources/
for B in uploading:UploadBadge failed:FailedBadge; do                           # Finder badges: still uploading / couldn't upload
  PNG="$ROOT/design/assets/badge-${B%%:*}-1024.png"; ICNS="${B##*:}"
  mkdir -p "$OUT/badge.iconset"
  for sz in 16 32 64 128 256 512; do
    sips -z $sz $sz "$PNG" --out "$OUT/badge.iconset/icon_${sz}x${sz}.png" >/dev/null
    sips -z $((sz*2)) $((sz*2)) "$PNG" --out "$OUT/badge.iconset/icon_${sz}x${sz}@2x.png" >/dev/null
  done
  iconutil -c icns "$OUT/badge.iconset" -o "$X/Contents/Resources/$ICNS.icns"; rm -rf "$OUT/badge.iconset"
done
cp "$ROOT"/design/symbol/Assets.car "$X"/Contents/Resources/                      # our sidebar logo (compiled by .github/workflows/symbol.yml)
COMMON="<key>CFBundleInfoDictionaryVersion</key><string>6.0</string><key>CFBundleDevelopmentRegion</key><string>en</string><key>CFBundleSupportedPlatforms</key><array><string>MacOSX</string></array><key>DTPlatformName</key><string>macosx</string><key>DTSDKName</key><string>macosx13.3</string><key>CFBundleShortVersionString</key><string>0.1</string><key>CFBundleVersion</key><string>1</string><key>LSMinimumSystemVersion</key><string>13.0</string><key>CFBundleName</key><string>$APPNAME</string><key>CFBundleDisplayName</key><string>$APPNAME</string><key>CFBundleIconFile</key><string>AppIcon</string>"
HEAD='<?xml version="1.0" encoding="UTF-8"?><!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd"><plist version="1.0"><dict>'
echo "$HEAD$COMMON<key>CFBundleIdentifier</key><string>$EXT_ID</string><key>CFBundleExecutable</key><string>VaeloFPExt</string><key>CFBundlePackageType</key><string>XPC!</string><key>CFBundleIcons</key><dict><key>CFBundlePrimaryIcon</key><dict><key>CFBundleSymbolName</key><string>vaelo</string></dict></dict><key>NSExtension</key><dict><key>NSExtensionPointIdentifier</key><string>com.apple.fileprovider-nonui</string><key>NSExtensionPrincipalClass</key><string>FileProviderExtension</string><key>NSExtensionFileProviderSupportsEnumeration</key><true/><key>NSExtensionFileProviderDocumentGroup</key><string>$GROUP</string><key>NSExtensionFileProviderActions</key><array><dict><key>NSExtensionFileProviderActionIdentifier</key><string>app.vaelo.versions</string><key>NSExtensionFileProviderActionName</key><string>Previous Versions…</string><key>NSExtensionFileProviderActionActivationRule</key><string>fileproviderItems.@count == 1 AND SUBQUERY ( fileproviderItems, \$fileproviderItem, \$fileproviderItem.userInfo.hasVersions == YES ).@count == 1</string></dict></array><key>NSFileProviderDecorations</key><array><dict><key>Identifier</key><string>app.vaelo.fpspike.ext.uploading</string><key>BadgeImageType</key><string>app.vaelo.badge.uploading</string><key>Category</key><string>Badge</string><key>Label</key><string>Uploading to Telegram</string></dict><dict><key>Identifier</key><string>app.vaelo.fpspike.ext.failed</string><key>BadgeImageType</key><string>app.vaelo.badge.failed</string><key>Category</key><string>Badge</string><key>Label</key><string>Couldn't upload</string></dict></array></dict><key>UTExportedTypeDeclarations</key><array><dict><key>UTTypeIdentifier</key><string>app.vaelo.badge.uploading</string><key>UTTypeDescription</key><string>Uploading to Telegram</string><key>UTTypeConformsTo</key><array><string>com.apple.icon-decoration.badge</string></array><key>UTTypeIconFile</key><string>UploadBadge.icns</string></dict><dict><key>UTTypeIdentifier</key><string>app.vaelo.badge.failed</string><key>UTTypeDescription</key><string>Couldn't upload</string><key>UTTypeConformsTo</key><array><string>com.apple.icon-decoration.badge</string></array><key>UTTypeIconFile</key><string>FailedBadge.icns</string></dict></array></dict></plist>" > "$X/Contents/Info.plist"
# entitlements: the extension is sandboxed (it may only reach the engine's socket); the host only needs the shared app group
EXT_ENT="$OUT/ext.entitlements"; APP_ENT="$OUT/app.entitlements"
sed "s/group.app.vaelo.fpspike/$GROUP/g" ext.entitlements > "$EXT_ENT"
cat > "$APP_ENT" <<ENT
<?xml version="1.0" encoding="UTF-8"?><!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict><key>com.apple.security.application-groups</key><array><string>$GROUP</string></array></dict></plist>
ENT
codesign --force --sign - --entitlements "$EXT_ENT" --options runtime "$X"
codesign --force --sign - --entitlements "$APP_ENT" "$OUT/vaelo-fp-host"
echo "built $X and $OUT/vaelo-fp-host (host $HOST_ID, extension $EXT_ID, group $GROUP)"
