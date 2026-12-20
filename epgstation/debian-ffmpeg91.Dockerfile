# EPGStation v2.10.0 + FFmpeg 9.1 (VAAPI + QSV/libvpl) - parallel verification build
FROM l3tnun/epgstation:v2.10.0-debian AS builder

ENV FFMPEG_VERSION=9.1
ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && \
    apt-get -y install --no-install-recommends \
      make gcc g++ git automake autoconf build-essential pkg-config texinfo \
      curl ca-certificates xz-utils nasm yasm cmake \
      libass-dev libfreetype6-dev libsdl1.2-dev libtheora-dev libtool \
      libva-dev libdrm-dev libvpl-dev libvdpau-dev libvorbis-dev \
      libxcb1-dev libxcb-shm0-dev libxcb-xfixes0-dev zlib1g-dev \
      libx264-dev libx265-dev libnuma-dev libmp3lame-dev libopus-dev \
      libvpx-dev libaribb24-dev && \
    rm -rf /var/lib/apt/lists/*

# fdk-aac (nonfree, same as existing build)
RUN git clone --depth 1 https://github.com/mstorsjo/fdk-aac.git /tmp/fdk-aac && \
    cd /tmp/fdk-aac && \
    cmake -B build -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX=/usr/local && \
    cmake --build build -j"$(nproc)" && \
    cmake --install build && \
    ldconfig

RUN mkdir /tmp/ffmpeg_sources && \
    cd /tmp/ffmpeg_sources && \
    curl -fsSL https://ffmpeg.org/releases/ffmpeg-${FFMPEG_VERSION}.tar.xz | tar -xJ --strip-components=1 && \
    ./configure \
      --prefix=/usr/local \
      --disable-shared \
      --pkg-config-flags=--static \
      --enable-gpl \
      --enable-version3 \
      --enable-nonfree \
      --disable-debug \
      --disable-doc \
      --enable-vaapi \
      --enable-libvpl \
      --enable-libdrm \
      --enable-libass \
      --enable-libfreetype \
      --enable-libmp3lame \
      --enable-libopus \
      --enable-libtheora \
      --enable-libvorbis \
      --enable-libvpx \
      --enable-libx264 \
      --enable-libx265 \
      \
      --enable-libaribb24 \
      --enable-libfdk-aac && \
    make -j"$(nproc)" && \
    make install

FROM l3tnun/epgstation:v2.10.0-debian

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && \
    apt-get -y install --no-install-recommends \
      ca-certificates curl jq vainfo \
      intel-media-va-driver libva2 libva-drm2 libva-x11-2 libdrm2 libvpl2 \
      libass9 libfreetype6 libmp3lame0 libopus0 libtheora0 libvorbis0a libvorbisenc2 \
      libvpx7 libx264-164 libx265-199 libaribb24-0 \
      libasound2 libvdpau1 libxcb-shm0 libxcb-xfixes0 libxcb-shape0 && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists/*

COPY --from=builder /usr/local/bin/ffmpeg /usr/local/bin/ffmpeg
COPY --from=builder /usr/local/bin/ffprobe /usr/local/bin/ffprobe
COPY --from=builder /usr/local/lib/libfdk-aac.so* /usr/local/lib/
RUN ldconfig && ffmpeg -hide_banner -version | head -1
