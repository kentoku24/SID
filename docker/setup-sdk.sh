#!/bin/bash
# Downloads the Android SDK (emulator + system image) into /app/sdk and creates the AVD.
set -e
export ANDROID_HOME=/app/sdk ANDROID_AVD_HOME=/app/avd HOME=/app/data
IMG="system-images;android-35;google_apis_playstore;x86_64"
SM=$ANDROID_HOME/cmdline-tools/latest/bin/sdkmanager
if [ ! -x $SM ]; then
  f=$(curl -s https://dl.google.com/android/repository/repository2-3.xml | grep -o 'commandlinetools-linux-[0-9]*_latest.zip' | sort -t- -k3 -n | tail -1)
  mkdir -p /app/data/dl $ANDROID_HOME/cmdline-tools
  curl -sSfo /app/data/dl/$f https://dl.google.com/android/repository/$f
  unzip -qo /app/data/dl/$f -d /app/data/dl && mv /app/data/dl/cmdline-tools $ANDROID_HOME/cmdline-tools/latest
fi
yes | $SM --licenses >/dev/null
$SM --install platform-tools emulator "$IMG" >/dev/null
[ -d $ANDROID_AVD_HOME/sid.avd ] || echo no | $ANDROID_HOME/cmdline-tools/latest/bin/avdmanager create avd -n sid -k "$IMG" -d pixel_6
C=$ANDROID_AVD_HOME/sid.avd/config.ini
for kv in hw.lcd.width=720 hw.lcd.height=1600 hw.lcd.density=280 hw.ramSize=4096 hw.cpu.ncore=8 disk.dataPartition.size=16G hw.keyboard=yes showDeviceFrame=no skin.name=720x1600 skin.path=_no_skin; do
  k=${kv%%=*}; sed -i "/^$k *=/d" $C; echo "$kv" >> $C
done
echo SDK ready
