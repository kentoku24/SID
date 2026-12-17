FROM ubuntu:24.04
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl unzip openjdk-17-jre-headless python3 python3-pip \
    libpulse0 libnss3 libxcomposite1 libxcursor1 libxdamage1 libxi6 libxtst6 libasound2t64 \
    libx11-6 libx11-xcb1 libxext6 libxfixes3 libxrandr2 libxkbfile1 libgl1 libegl1 libdbus-1-3 \
    libfontconfig1 libdrm2 libxkbcommon0 libbsd0 libncurses6 \
 && rm -rf /var/lib/apt/lists/*
RUN pip install --break-system-packages --no-cache-dir aiohttp==3.* pillow grpcio grpcio-tools
WORKDIR /app
