#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/env.sh"

DEPS_SRC="${FG_SRC}/deps"
DEPS_BUILD="${FG_BUILD}/deps"
mkdir -p "${DEPS_SRC}" "${DEPS_BUILD}"

fetch_and_extract() {
  local name="$1"
  local url="$2"
  local dir="$3"
  if [ -d "${DEPS_SRC}/${dir}" ]; then
    echo ">>> [${name}] already extracted"
    return
  fi
  echo ">>> [${name}] downloading ${url}"
  local tarball="${DEPS_SRC}/${name}.tar.gz"
  curl -fsSL -o "${tarball}" "${url}"
  mkdir -p "${DEPS_SRC}/${dir}"
  tar -xzf "${tarball}" -C "${DEPS_SRC}/${dir}" --strip-components=1
  rm -f "${tarball}"
}

build_cmake_dep() {
  local name="$1"
  local srcdir="$2"
  shift 2
  local marker="${FG_BUILD}/.stamp_${name}"
  if [ -f "${marker}" ]; then
    echo ">>> [${name}] already built"
    return
  fi
  echo "=== Building ${name} ==="
  local bdir="${DEPS_BUILD}/${name}"
  rm -rf "${bdir}"
  mkdir -p "${bdir}"
  emcmake cmake -S "${srcdir}" -B "${bdir}" "${FG_CMAKE_COMMON_ARGS[@]}" "$@"
  cmake --build "${bdir}" --parallel "${FG_JOBS}"
  cmake --install "${bdir}"
  touch "${marker}"
  echo "=== Done ${name} ==="
}

# 1. zlib 1.3.1
fetch_and_extract "zlib" "https://github.com/madler/zlib/archive/refs/tags/v1.3.1.tar.gz" "zlib"
build_cmake_dep "zlib" "${DEPS_SRC}/zlib" \
  -DZLIB_BUILD_EXAMPLES=OFF

# 2. libpng 1.6.44
fetch_and_extract "libpng" "https://github.com/pnggroup/libpng/archive/refs/tags/v1.6.44.tar.gz" "libpng"
build_cmake_dep "libpng" "${DEPS_SRC}/libpng" \
  -DPNG_SHARED=OFF -DPNG_STATIC=ON -DPNG_TESTS=OFF -DPNG_TOOLS=OFF \
  -DPNG_ARM_NEON=off -DZLIB_ROOT="${FG_INSTALL}"

# 3. libjpeg-turbo 3.0.4
fetch_and_extract "libjpeg-turbo" "https://github.com/libjpeg-turbo/libjpeg-turbo/archive/refs/tags/3.0.4.tar.gz" "libjpeg-turbo"
build_cmake_dep "libjpeg-turbo" "${DEPS_SRC}/libjpeg-turbo" \
  -DENABLE_SHARED=OFF -DENABLE_STATIC=ON -DWITH_SIMD=OFF -DWITH_TURBOJPEG=OFF -DWITH_JAVA=OFF

# 4. freetype 2.13.3
fetch_and_extract "freetype" "https://download.savannah.gnu.org/releases/freetype/freetype-2.13.3.tar.gz" "freetype"
build_cmake_dep "freetype" "${DEPS_SRC}/freetype" \
  -DFT_DISABLE_BZIP2=ON -DFT_DISABLE_BROTLI=ON -DFT_DISABLE_HARFBUZZ=ON \
  -DFT_REQUIRE_ZLIB=ON -DFT_REQUIRE_PNG=ON

# 5. xz / liblzma 5.6.3
fetch_and_extract "xz" "https://github.com/tukaani-project/xz/releases/download/v5.6.3/xz-5.6.3.tar.gz" "xz"
build_cmake_dep "xz" "${DEPS_SRC}/xz" \
  -DBUILD_TESTING=OFF -DXZ_NLS=OFF -DXZ_TOOL_XZ=OFF -DXZ_TOOL_XZDEC=OFF \
  -DXZ_TOOL_LZMADEC=OFF -DXZ_TOOL_LZMAINFO=OFF -DXZ_DOXYGEN=OFF

# 6. nlohmann_json 3.11.3
fetch_and_extract "nlohmann_json" "https://github.com/nlohmann/json/archive/refs/tags/v3.11.3.tar.gz" "nlohmann_json"
build_cmake_dep "nlohmann_json" "${DEPS_SRC}/nlohmann_json" \
  -DJSON_BuildTests=OFF -DJSON_Install=ON

# 7. fmt 11.0.2
fetch_and_extract "fmt" "https://github.com/fmtlib/fmt/archive/refs/tags/11.0.2.tar.gz" "fmt"
build_cmake_dep "fmt" "${DEPS_SRC}/fmt" \
  -DFMT_TEST=OFF -DFMT_DOC=OFF

# 8. c-ares 1.34.3
fetch_and_extract "c-ares" "https://github.com/c-ares/c-ares/releases/download/v1.34.3/c-ares-1.34.3.tar.gz" "c-ares"
build_cmake_dep "c-ares" "${DEPS_SRC}/c-ares" \
  -DCARES_STATIC=ON -DCARES_SHARED=OFF -DCARES_BUILD_TESTS=OFF -DCARES_BUILD_TOOLS=OFF

# 9. curl 8.10.1 (minimal HTTP-only, no SSL/system libs for WASM)
fetch_and_extract "curl" "https://curl.se/download/curl-8.10.1.tar.gz" "curl"
build_cmake_dep "curl" "${DEPS_SRC}/curl" \
  -DBUILD_CURL_EXE=OFF -DBUILD_TESTING=OFF -DCURL_ENABLE_SSL=OFF \
  -DHTTP_ONLY=ON -DCURL_USE_LIBPSL=OFF -DCURL_USE_LIBSSH2=OFF \
  -DCURL_BROTLI=OFF -DCURL_ZSTD=OFF -DUSE_NGHTTP2=OFF -DUSE_LIBIDN2=OFF \
  -DCURL_DISABLE_LDAP=ON -DCURL_DISABLE_LDAPS=ON -DCURL_DISABLE_FTP=ON \
  -DCURL_DISABLE_TFTP=ON -DCURL_DISABLE_TELNET=ON -DCURL_DISABLE_DICT=ON \
  -DCURL_DISABLE_SMTP=ON -DCURL_DISABLE_POP3=ON -DCURL_DISABLE_IMAP=ON \
  -DCURL_DISABLE_RTSP=ON -DCURL_DISABLE_GOPHER=ON -DCURL_DISABLE_MQTT=ON \
  -DCURL_DISABLE_SMB=ON -DCURL_DISABLE_PROXY=OFF -DZLIB_ROOT="${FG_INSTALL}" \
  -DCURL_ZLIB=ON -DENABLE_UNIX_SOCKETS=OFF -DENABLE_IPV6=OFF -DENABLE_THREADED_RESOLVER=OFF

echo "=== All core dependencies built and installed to ${FG_INSTALL} ==="
ls -la "${FG_INSTALL}/lib"
