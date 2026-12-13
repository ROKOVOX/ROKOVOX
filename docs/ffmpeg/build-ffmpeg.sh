#!/usr/bin/env bash
# Run from an isolated MSYS2 UCRT64 directory with the two source archives.
set -euo pipefail

[[ ${MSYSTEM:-} == UCRT64 ]]
export LC_ALL=C TZ=UTC SOURCE_DATE_EPOCH=1795132800
printf '%s\n' \
  '1a4d394ae63d190a526cd052eb4415c156b5c5e2df37efab41a7de0b8fde2433  ffmpeg-9.1.tar.xz' \
  'af050313ee63bc18b35b2e064e5dce05b276aaf6d1aa2b8a82ced1fe2f8028e9  rubberband-4.0.0.tar.bz2' |
  sha256sum --check

for path in ffmpeg-9.1 rubberband-4.0.0 rb-build prefix; do
  [[ ! -e $path ]] || { printf 'Already exists: %s\n' "$path" >&2; exit 1; }
done
tar -xf ffmpeg-9.1.tar.xz
tar -xf rubberband-4.0.0.tar.bz2
prefix="$(pwd)/prefix"
pacman -Q > toolchain-versions.txt
gcc --version >> toolchain-versions.txt
nasm -v >> toolchain-versions.txt

meson setup rb-build rubberband-4.0.0 --prefix "$prefix" --libdir lib \
  --buildtype release --default-library static -Dfft=builtin -Dresampler=builtin \
  -Dcmdline=disabled -Dladspa=disabled -Dlv2=disabled -Dvamp=disabled \
  -Djni=disabled -Dtests=disabled
meson compile -C rb-build -j "${BUILD_JOBS:-4}"
meson install -C rb-build

export PKG_CONFIG_LIBDIR="$(cygpath -am "$prefix/lib/pkgconfig")"
unset PKG_CONFIG_PATH
cd ffmpeg-9.1
./configure --prefix="$prefix" --target-os=mingw32 --arch=x86_64 \
  --enable-static --disable-shared --disable-autodetect --enable-gpl \
  --enable-version3 --enable-librubberband --disable-network --disable-hwaccels \
  --disable-ffplay --disable-ffprobe --disable-doc --disable-debug \
  --disable-devices --enable-indev=dshow \
  --disable-protocols --enable-protocol=file,pipe \
  --disable-demuxers --enable-demuxer=mov,matroska,avi,mpegts,rawvideo,pcm_s16le,wav \
  --disable-decoders --enable-decoder=h264,hevc,av1,vp8,vp9,mpeg1video,mpeg2video,mpeg4,mjpeg,prores,dnxhd,rawvideo,pcm_s16le \
  --disable-encoders --enable-encoder=rawvideo,pcm_f32le \
  --disable-muxers --enable-muxer=rawvideo,pcm_f32le \
  --disable-filters --enable-filter=scale,fps,crop,rubberband,format,aformat,aresample,null,anull,trim,atrim,transpose,rotate,hflip,vflip \
  --pkg-config-flags=--static --extra-ldflags="-static -static-libgcc -static-libstdc++"
make -j"${BUILD_JOBS:-4}" ffmpeg.exe
