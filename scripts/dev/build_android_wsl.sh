#!/usr/bin/env bash
# Build the BASIRA standalone release APK inside WSL Ubuntu. Native Android builds fail on this
# Windows PC (a space in the SDK path breaks clang's driver, and the codegen object paths exceed the
# Windows path limit); Linux has neither problem. Everything goes under ~/bbuild without sudo;
# re-running skips what is already installed. Run from Windows:
#
#   wsl -d Ubuntu -- bash "/mnt/c/Users/<you>/dev/basira-demo/scripts/dev/build_android_wsl.sh"
#
# Output: <repo>/dist/basira-android-<commit>.apk and its .sha256. Signed with the debug key.
set -euo pipefail
T=$HOME/bbuild
SDK=$T/sdk
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
SRC="$REPO/mobile"
# The Android SDK licence accepted in Android Studio on Windows (found via the Windows user profile).
WIN_LICENSES="${WIN_LICENSES:-$(wslpath "$(cmd.exe /c 'echo %LOCALAPPDATA%' 2>/dev/null | tr -d '\r')")/Android/Sdk/licenses}"
mkdir -p "$T/dl"
cd "$T/dl"

if [ ! -x "$T/jdk/bin/java" ]; then
    echo "== JDK 17 (Temurin)"
    curl -fsSL -o jdk.tgz 'https://api.adoptium.net/v3/binary/latest/17/ga/linux/x64/jdk/hotspot/normal/eclipse'
    mkdir -p "$T/jdk" && tar xzf jdk.tgz -C "$T/jdk" --strip-components=1
fi
if [ ! -x "$T/node/bin/node" ]; then
    echo "== Node 22"
    curl -fsSLO https://nodejs.org/dist/v22.19.0/node-v22.19.0-linux-x64.tar.xz
    mkdir -p "$T/node" && tar xJf node-v22.19.0-linux-x64.tar.xz -C "$T/node" --strip-components=1
fi
export JAVA_HOME=$T/jdk
export PATH=$T/jdk/bin:$T/node/bin:$SDK/cmdline-tools/latest/bin:$PATH
export ANDROID_HOME=$SDK ANDROID_SDK_ROOT=$SDK
java -version 2>&1 | head -1
node -v

if [ ! -f "$SDK/cmdline-tools/latest/.v19" ]; then
    echo "== Android command-line tools"
    # 13114758 = v19.0, the classic sdkmanager. Newer ones hand over to an interactive "Android CLI".
    zip=commandlinetools-linux-13114758_latest.zip
    [ -f "$zip" ] || curl -fsSLO "https://dl.google.com/android/repository/$zip"
    rm -rf "$SDK/cmdline-tools" && mkdir -p "$SDK/cmdline-tools"
    python3 -m zipfile -e "$zip" "$SDK/cmdline-tools/"
    mv "$SDK/cmdline-tools/cmdline-tools" "$SDK/cmdline-tools/latest"
    chmod +x "$SDK/cmdline-tools/latest/bin/"*
    touch "$SDK/cmdline-tools/latest/.v19"
fi
# The licence the user already accepted in Android Studio on Windows; no other licence is accepted here.
mkdir -p "$SDK/licenses" && cp "$WIN_LICENSES"/* "$SDK/licenses/"
echo "== SDK packages"
sdkmanager --sdk_root="$SDK" "platform-tools" "platforms;android-37.0" "build-tools;37.0.0" \
    "ndk;27.1.12297006" "cmake;3.22.1" </dev/null | grep -vE '^\[|^$' | tail -5

echo "== App sources"
rm -rf "$T/app" && mkdir -p "$T/app"
(cd "$SRC" && tar --exclude=node_modules --exclude=.expo --exclude=android --exclude=ios -cf - .) | (cd "$T/app" && tar xf -)
cd "$T/app"
npm ci --no-audit --no-fund 2>&1 | tail -1
CI=1 npx expo prebuild --platform android --no-install 2>&1 | tail -1
sed -i 's/^networkTimeout=.*/networkTimeout=300000/' android/gradle/wrapper/gradle-wrapper.properties   # slow downloads
echo "sdk.dir=$SDK" > android/local.properties

echo "== Gradle release build"
cd android
./gradlew assembleRelease -PreactNativeArchitectures=arm64-v8a,x86_64 --no-daemon -q 2>&1 \
    | grep -vE '^w: |warning:|^\s*$' | tail -30
ls -la app/build/outputs/apk/release/
# A worktree made on Windows has a .git file with a Windows path, which Linux git cannot follow:
# ask Windows git for the commit then.
wingit() { "/mnt/c/Program Files/Git/cmd/git.exe" -C "$(wslpath -w "$REPO")" "$@" 2>/dev/null | tr -d '\r'; }
REV=$(git -C "$REPO" rev-parse --short HEAD 2>/dev/null || wingit rev-parse --short HEAD || true)
DIRTY=$(git -C "$REPO" status --porcelain -- mobile 2>/dev/null || wingit status --porcelain -- mobile || true)
REV=${REV:-unknown}
[ -z "$DIRTY" ] || REV="$REV+dirty"
mkdir -p "$REPO/dist"
OUT="$REPO/dist/basira-android-$REV.apk"
cp app/build/outputs/apk/release/app-release.apk "$OUT"
(cd "$REPO/dist" && sha256sum "$(basename "$OUT")" | tee "$(basename "$OUT").sha256")
echo "BUILD-OK $OUT"
