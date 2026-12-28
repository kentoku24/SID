#!/bin/bash
export HOME=/home/sid DISPLAY=:0 LANG=C.UTF-8 XDG_RUNTIME_DIR=/tmp/runtime
getent passwd $(id -u) >/dev/null || echo "sid:x:$(id -u):$(id -g):SID:$HOME:/bin/bash" >> /etc/passwd
mkdir -p $XDG_RUNTIME_DIR $HOME/Desktop && chmod 700 $XDG_RUNTIME_DIR
rm -f /tmp/.X0-lock /tmp/.X11-unix/X0
Xvfb :0 -screen 0 1280x800x24 -nolisten tcp &
XPID=$!
for i in $(seq 50); do xdpyinfo >/dev/null 2>&1 && break; sleep 0.2; done
[ -f $HOME/Desktop/blender.desktop ] || install -m 755 /usr/share/applications/blender.desktop $HOME/Desktop/
eval $(dbus-launch --sh-syntax)  # one session bus for the desktop and for everything pcd.py starts
startxfce4 > /tmp/xfce.log 2>&1 &
sleep 4
xset s off -dpms 2>/dev/null
python3 -u /opt/sid/pcd.py &
wait -n $XPID $!
exit 1
