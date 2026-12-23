#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/env.sh"

SG_SRC="${FG_SRC}/simgear"
SG_BUILD="${FG_BUILD}/simgear"
EM_SYSROOT="/workspace/emsdk/upstream/emscripten/cache/sysroot"

mkdir -p "${SG_BUILD}"

emcmake cmake -S "${SG_SRC}" -B "${SG_BUILD}" \
  -G Ninja \
  -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_INSTALL_PREFIX="${FG_INSTALL}" \
  -DCMAKE_PREFIX_PATH="${FG_INSTALL}" \
  -DCMAKE_FIND_ROOT_PATH="${FG_INSTALL}" \
  -DCMAKE_FIND_ROOT_PATH_MODE_LIBRARY=BOTH \
  -DCMAKE_FIND_ROOT_PATH_MODE_INCLUDE=BOTH \
  -DCMAKE_FIND_ROOT_PATH_MODE_PACKAGE=BOTH \
  -DCMAKE_POLICY_VERSION_MINIMUM=3.5 \
  -DCMAKE_C_FLAGS="${FG_BASE_FLAGS} -DXML_DEV_URANDOM" \
  -DCMAKE_CXX_FLAGS="${FG_BASE_FLAGS} -I${EM_SYSROOT}/include/AL -Wno-deprecated-declarations -Wno-inconsistent-missing-override" \
  -DCMAKE_C_FLAGS_RELEASE="${FG_RELEASE_FLAGS}" \
  -DCMAKE_CXX_FLAGS_RELEASE="${FG_RELEASE_FLAGS}" \
  -DCMAKE_EXE_LINKER_FLAGS="${FG_BASE_FLAGS}" \
  -DSIMGEAR_SHARED=OFF \
  -DBUILD_SHARED_LIBS=OFF \
  -DSIMGEAR_HEADLESS=OFF \
  -DENABLE_PANGO=OFF \
  -DENABLE_SIMD=OFF \
  -DENABLE_TESTS=OFF \
  -DENABLE_GDAL=OFF \
  -DENABLE_CYCLONE=OFF \
  -DENABLE_VIDEO_RECORD=OFF \
  -DENABLE_PKGUTIL=OFF \
  -DENABLE_PRECOMPILED_HEADERS=OFF \
  -DENABLE_SOUND=ON \
  -DUSE_AEONWAVE=OFF \
  -DUSE_OPENALSOFT=OFF \
  -DOPENAL_INCLUDE_DIR="${EM_SYSROOT}/include/AL" \
  -DOPENAL_LIBRARY="openal" \
  -DOPENGL_INCLUDE_DIR="${EM_SYSROOT}/include" \
  -DOPENGL_gl_LIBRARY="GL" \
  -DEGL_INCLUDE_DIR="${EM_SYSROOT}/include" \
  -DEGL_LIBRARY="EGL" \
  -DZLIB_ROOT="${FG_INSTALL}" \
  -DZLIB_INCLUDE_DIR="${FG_INSTALL}/include" \
  -DZLIB_LIBRARY="${FG_INSTALL}/lib/libz.a" \
  -DLIBLZMA_INCLUDE_DIR="${FG_INSTALL}/include" \
  -DLIBLZMA_LIBRARY="${FG_INSTALL}/lib/liblzma.a" \
  -DCURL_INCLUDE_DIR="${FG_INSTALL}/include" \
  -DCURL_LIBRARY="${FG_INSTALL}/lib/libcurl.a" \
  -DFREETYPE_INCLUDE_DIRS="${FG_INSTALL}/include/freetype2" \
  -DFREETYPE_LIBRARY="${FG_INSTALL}/lib/libfreetype.a" \
  -DOSG_DIR="${FG_INSTALL}" \
  -DOSG_INCLUDE_DIR="${FG_INSTALL}/include" \
  -DOSG_LIBRARY="${FG_INSTALL}/lib/libosg.a" \
  -DOSGDB_LIBRARY="${FG_INSTALL}/lib/libosgDB.a" \
  -DOSGGA_LIBRARY="${FG_INSTALL}/lib/libosgGA.a" \
  -DOSGPARTICLE_LIBRARY="${FG_INSTALL}/lib/libosgParticle.a" \
  -DOSGSIM_LIBRARY="${FG_INSTALL}/lib/libosgSim.a" \
  -DOSGTERRAIN_LIBRARY="${FG_INSTALL}/lib/libosgTerrain.a" \
  -DOSGTEXT_LIBRARY="${FG_INSTALL}/lib/libosgText.a" \
  -DOSGUTIL_LIBRARY="${FG_INSTALL}/lib/libosgUtil.a" \
  -DOSGVIEWER_LIBRARY="${FG_INSTALL}/lib/libosgViewer.a" \
  -DOPENTHREADS_LIBRARY="${FG_INSTALL}/lib/libOpenThreads.a"

cmake --build "${SG_BUILD}" --parallel "${FG_JOBS}"
cmake --install "${SG_BUILD}"
touch "${FG_BUILD}/.stamp_simgear"
echo "=== DONE SimGear ==="
ls -la "${FG_INSTALL}/lib/libSimGear"*
