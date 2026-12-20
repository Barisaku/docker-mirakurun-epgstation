# EPGStation v2.10.0 + FFmpeg 9.1 + Intel media driver 24.1 (Arc A310 VAAPI fix)
FROM l3tnun/epgstation:v2.10.0-debian AS builder
ENV FFMPEG_VERSION=9.1
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get -y install --no-install-recommends \
      make gcc g++ git automake autoconf build-essential pkg-config texinfo \
      curl ca-certificates xz-utils nasm yasm cmake meson ninja-build \
      libass-dev libfreetype6-dev libsdl1.2-dev libtheora-dev libtool \
      libdrm-dev libvpl-dev libvdpau-dev libvorbis-dev \
      libxcb1-dev libxcb-shm0-dev libxcb-xfixes0-dev zlib1g-dev \
      libx264-dev libx265-dev libnuma-dev libmp3lame-dev libopus-dev \
      libvpx-dev libaribb24-dev && rm -rf /var/lib/apt/lists/*
# libva 2.20.0
RUN git clone --depth 1 -b 2.20.0 https://github.com/intel/libva.git /tmp/libva && \
    cd /tmp/libva && meson setup build --prefix=/usr/local -Ddriverdir=/usr/local/lib/dri && \
    ninja -C build && ninja -C build install && ldconfig
# gmmlib 22.3.20
RUN git clone --depth 1 -b intel-gmmlib-22.3.20 https://github.com/intel/gmmlib.git /tmp/gmmlib && \
    cmake -S /tmp/gmmlib -B /tmp/gmmlib/build -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX=/usr/local && \
    cmake --build /tmp/gmmlib/build -j"$(nproc)" && cmake --install /tmp/gmmlib/build && ldconfig
# intel-media-driver 24.1.0
RUN git clone --depth 1 -b intel-media-24.1.0 https://github.com/intel/media-driver.git /tmp/media-driver && \
    cmake -S /tmp/media-driver -B /tmp/media-driver/build -DCMAKE_BUILD_TYPE=Release \
      -DCMAKE_INSTALL_PREFIX=/usr/local -DLIBVA_DRIVERS_PATH=/usr/local/lib/dri \
      -DENABLE_NONFREE_KERNELS=ON -DBUILD_CMRTLIB=OFF && \
    cmake --build /tmp/media-driver/build -j"$(nproc)" && cmake --install /tmp/media-driver/build && ldconfig
# fdk-aac
RUN git clone --depth 1 https://github.com/mstorsjo/fdk-aac.git /tmp/fdk-aac && \
    cmake -S /tmp/fdk-aac -B /tmp/fdk-aac/build -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX=/usr/local && \
    cmake --build /tmp/fdk-aac/build -j"$(nproc)" && cmake --install /tmp/fdk-aac/build && ldconfig
RUN mkdir /tmp/ffmpeg_sources && cd /tmp/ffmpeg_sources && \
    curl -fsSL https://ffmpeg.org/releases/ffmpeg-${FFMPEG_VERSION}.tar.xz | tar -xJ --strip-components=1 && \
    PKG_CONFIG_PATH=/usr/local/lib/pkgconfig:$PKG_CONFIG_PATH ./configure \
      --prefix=/usr/local --disable-shared --pkg-config-flags=--static \
      --enable-gpl --enable-version3 --enable-nonfree --disable-debug --disable-doc \
      --enable-vaapi --enable-libvpl --enable-libdrm --enable-libass --enable-libfreetype \
      --enable-libmp3lame --enable-libopus --enable-libtheora --enable-libvorbis \
      --enable-libvpx --enable-libx264 --enable-libx265 --enable-libaribb24 --enable-libfdk-aac && \
    make -j"$(nproc)" && make install

FROM l3tnun/epgstation:v2.10.0-debian
ENV DEBIAN_FRONTEND=noninteractive
ENV LIBVA_DRIVERS_PATH=/usr/local/lib/dri
RUN apt-get update && apt-get -y install --no-install-recommends \
      ca-certificates curl jq vainfo python3 python3-numpy python3-pil \
      libdrm2 libvpl2 \
      libass9 libfreetype6 libmp3lame0 libopus0 libtheora0 libvorbis0a libvorbisenc2 \
      libvpx7 libx264-164 libx265-199 libaribb24-0 \
      libasound2 libvdpau1 libxcb-shm0 libxcb-xfixes0 libxcb-shape0 && \
    apt-get clean && rm -rf /var/lib/apt/lists/*
COPY --from=builder /usr/local/bin/ffmpeg /usr/local/bin/ffmpeg
COPY --from=builder /usr/local/bin/ffprobe /usr/local/bin/ffprobe
COPY --from=builder /usr/local/lib/ /usr/local/lib/
RUN ldconfig && ffmpeg -hide_banner -version | head -1 && ls /usr/local/lib/dri/
