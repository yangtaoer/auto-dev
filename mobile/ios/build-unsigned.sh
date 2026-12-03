#!/bin/sh
set -eu

project_dir=$(CDPATH='' cd -- "$(dirname "$0")" && pwd -P)
output_dir=${1:-"$PWD/dist"}
stage=$(mktemp -d "${TMPDIR:-/tmp}/autodev-ios.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT

xcodebuild -project "$project_dir/AutoDev.xcodeproj" -scheme AutoDev \
    -configuration Release -sdk iphoneos -destination 'generic/platform=iOS' \
    -derivedDataPath "$stage/derived" \
    CODE_SIGNING_ALLOWED=NO CODE_SIGNING_REQUIRED=NO CODE_SIGN_IDENTITY= build

app="$stage/derived/Build/Products/Release-iphoneos/AutoDev.app"
marketing=$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' "$app/Info.plist")
build=$(/usr/libexec/PlistBuddy -c 'Print :CFBundleVersion' "$app/Info.plist")
name="AutoDev-${marketing%.*}-Beta.$build-iOS-unsigned.ipa"
mkdir -p "$stage/Payload" "$output_dir"
/usr/bin/ditto "$app" "$stage/Payload/AutoDev.app"
/usr/bin/ditto -c -k --norsrc --keepParent "$stage/Payload" "$stage/$name"
mv "$stage/$name" "$output_dir/$name"
printf '%s\n' "$output_dir/$name"
