# The virtual PC: an XFCE desktop on Xvfb with Blender and Firefox. Software rendering (Mesa llvmpipe).
FROM ubuntu:24.04
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl xz-utils \
 && install -d /etc/apt/keyrings \
 && curl -fsSL https://packages.mozilla.org/apt/repo-signing-key.gpg -o /etc/apt/keyrings/mozilla.asc \
 && echo "deb [signed-by=/etc/apt/keyrings/mozilla.asc] https://packages.mozilla.org/apt mozilla main" > /etc/apt/sources.list.d/mozilla.list \
 && printf 'Package: *\nPin: origin packages.mozilla.org\nPin-Priority: 1000\n' > /etc/apt/preferences.d/mozilla \
 && apt-get update && apt-get install -y --no-install-recommends \
    xvfb xfce4 xfce4-terminal mousepad ristretto dbus-x11 xdotool xclip wmctrl x11-utils \
    $( [ "$(dpkg --print-architecture)" = amd64 ] && echo firefox ) \
    fonts-noto-cjk fonts-noto-color-emoji python3 python3-aiohttp python3-pil \
    libgl1 libegl1 libgl1-mesa-dri libxi6 libxxf86vm1 libxfixes3 libxrender1 libxkbcommon0 libsm6 libice6 \
 && rm -rf /var/lib/apt/lists/*
ARG BLENDER=4.5.18
ARG FIREFOX=162.0.2
RUN if [ "$(dpkg --print-architecture)" = amd64 ]; then \
      curl -fsSL https://download.blender.org/release/Blender4.5/blender-$BLENDER-linux-x64.tar.xz | tar -xJ -C /opt \
      && mv /opt/blender-$BLENDER-linux-x64 /opt/blender && ln -s /opt/blender/blender /usr/local/bin/blender; \
    else \
      apt-get update && apt-get install -y --no-install-recommends blender && rm -rf /var/lib/apt/lists/* \
      && curl -fsSL https://releases.mozilla.org/pub/firefox/releases/$FIREFOX/linux-aarch64/en-US/firefox-$FIREFOX.tar.xz | tar -xJ -C /opt \
      && ln -s /opt/firefox/firefox /usr/local/bin/firefox; \
    fi
# the container runs as the host user's uid, which needs a passwd entry
RUN chmod 666 /etc/passwd
COPY start.sh pcd.py blender_bridge.py /opt/sid/
COPY blender.desktop /usr/share/applications/blender.desktop
CMD ["/opt/sid/start.sh"]
