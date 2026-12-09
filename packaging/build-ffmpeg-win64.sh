#!/usr/bin/env bash
set -euo pipefail

# Build only FFmpeg and the x264 encoder used by preview and clip export.
ffmpeg_rev=b017be31ff
x264_rev=0480cb05fa188d37ae87e8f4fd8f1aea3711f7ee
target=x86_64-w64-mingw32
output="$(realpath -m "${1:-dist/ffmpeg}")"
scratch="$(mktemp -d)"
trap 'rm -rf "$scratch"' EXIT
mkdir -p "$output/bin" "$output/source"
prefix="$scratch/prefix"
curl -fLsS --retry 2 "https://codeload.github.com/FFmpeg/FFmpeg/tar.gz/$ffmpeg_rev" -o "$output/source/ffmpeg.tar.gz"
curl -fLsS --retry 2 "https://codeload.github.com/mirror/x264/tar.gz/$x264_rev" -o "$output/source/x264.tar.gz"
mkdir "$scratch/x264" "$scratch/ffmpeg"
tar -xf "$output/source/x264.tar.gz" -C "$scratch/x264" --strip-components=1
tar -xf "$output/source/ffmpeg.tar.gz" -C "$scratch/ffmpeg" --strip-components=1
jobs="${BUILD_JOBS:-$(nproc)}"
(
  cd "$scratch/x264"
  ./configure --host="$target" --cross-prefix="$target-" --prefix="$prefix" \
    --enable-static --disable-cli --disable-asm --disable-lavf --disable-swscale
  make -j"$jobs"
  make install
)
(
  cd "$scratch/ffmpeg"
  PKG_CONFIG_LIBDIR="$prefix/lib/pkgconfig" ./configure \
    --arch=x86_64 --target-os=mingw32 --cross-prefix="$target-" \
    --enable-cross-compile --disable-autodetect --disable-debug \
    --disable-doc --disable-ffplay --disable-network --disable-x86asm \
    --enable-gpl --enable-libx264 --pkg-config=pkg-config --pkg-config-flags=--static \
    --extra-cflags="-I$prefix/include" --extra-ldflags="-L$prefix/lib" \
    --disable-shared --enable-static || { tail -n 100 ffbuild/config.log; exit 1; }
  make -j"$jobs" ffmpeg.exe ffprobe.exe
  cp ffmpeg.exe ffprobe.exe "$output/bin/"
  cp COPYING.GPLv2 "$output/source/FFmpeg-COPYING.GPLv2"
)
cp "$scratch/x264/COPYING" "$output/source/x264-COPYING"
cp "${BASH_SOURCE[0]}" "$output/source/build-ffmpeg-win64.sh"
(cd "$output" && sha256sum bin/* source/* > SHA256SUMS.txt)
