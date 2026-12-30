#!/bin/bash
# Downloads the Android SDK (emulator + system image) and creates the AVD.
set -e
ROOT=${SID_ROOT:-/app}
export ANDROID_HOME=${ANDROID_HOME:-$ROOT/sdk}
export ANDROID_SDK_ROOT=${ANDROID_SDK_ROOT:-$ANDROID_HOME}
export ANDROID_AVD_HOME=${ANDROID_AVD_HOME:-$ROOT/avd}
[ "$(uname)" = Linux ] && [ "$ROOT" = /app ] && export HOME=/app/data

case $(uname)-$(uname -m) in
  Darwin-arm64) ABI=arm64-v8a ;;
  Darwin-x86_64|Linux-x86_64) ABI=x86_64 ;;
  Linux-arm64|Linux-aarch64)
    echo "Linux ARM64 is not supported: Android does not publish a Linux ARM64 emulator" >&2
    exit 1
    ;;
  *) echo "unsupported platform: $(uname)-$(uname -m)" >&2; exit 1 ;;
esac
IMG=${SID_ANDROID_IMAGE:-system-images;android-35;google_apis_playstore;$ABI}

java_works() {
  command -v java >/dev/null 2>&1 && java -version >/dev/null 2>&1
}

if ! java_works; then
  if [ -x /usr/libexec/java_home ]; then
    JAVA_HOME=$(/usr/libexec/java_home 2>/dev/null || true)
    [ -n "$JAVA_HOME" ] && export JAVA_HOME PATH="$JAVA_HOME/bin:$PATH"
  fi
  if ! java_works; then
    for j in /opt/homebrew/opt/openjdk@21 /opt/homebrew/opt/openjdk /usr/local/opt/openjdk@21 /usr/local/opt/openjdk; do
      if [ -x "$j/bin/java" ]; then
        export JAVA_HOME=$j PATH="$j/bin:$PATH"
        java_works && break
      fi
    done
  fi
fi
if ! java_works; then
  echo "Java is required for the Android SDK tools" >&2
  exit 1
fi

SM=$ANDROID_HOME/cmdline-tools/latest/bin/sdkmanager
if [ ! -x "$SM" ]; then
  case $(uname)-$(uname -m) in
    Darwin-arm64) TOOLS_OS=mac_arm64 ;;
    Darwin-x86_64) TOOLS_OS=mac_x86_64 ;;
    Linux-x86_64) TOOLS_OS=linux ;;
    *) echo "unsupported OS/architecture: $(uname)-$(uname -m)" >&2; exit 1 ;;
  esac
  f=$(curl -s https://dl.google.com/android/repository/repository2-3.xml | grep -o "commandlinetools-$TOOLS_OS-[0-9][0-9]*_latest.zip" | sort -t- -k3 -n | tail -1)
  if [ -z "$f" ]; then
    echo "Android command line tools archive not found for $TOOLS_OS" >&2
    exit 1
  fi
  mkdir -p "$ROOT/data/dl" "$ANDROID_HOME/cmdline-tools"
  curl -sSfo "$ROOT/data/dl/$f" "https://dl.google.com/android/repository/$f"
  unzip -qo "$ROOT/data/dl/$f" -d "$ROOT/data/dl" && mv "$ROOT/data/dl/cmdline-tools" "$ANDROID_HOME/cmdline-tools/latest"
fi
yes | "$SM" --licenses >/dev/null
"$SM" --install platform-tools emulator "$IMG" >/dev/null
[ -d "$ANDROID_AVD_HOME/sid.avd" ] || echo no | "$ANDROID_HOME/cmdline-tools/latest/bin/avdmanager" create avd -n sid -k "$IMG" -d pixel_6
C=$ANDROID_AVD_HOME/sid.avd/config.ini
for kv in hw.lcd.width=720 hw.lcd.height=1600 hw.lcd.density=280 hw.ramSize=4096 hw.cpu.ncore=8 disk.dataPartition.size=16G hw.keyboard=yes showDeviceFrame=no skin.name=720x1600 skin.path=_no_skin; do
  k=${kv%%=*}; sed -i.bak "/^$k *=/d" "$C"; rm -f "$C.bak"; echo "$kv" >> "$C"
done
echo SDK ready
