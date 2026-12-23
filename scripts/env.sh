#!/usr/bin/env bash
set -euo pipefail

export EMSDK_QUIET=1
source /workspace/emsdk/emsdk_env.sh

export FG_WORKSPACE="/workspace"
export FG_SRC="${FG_WORKSPACE}/src"
export FG_BUILD="${FG_WORKSPACE}/build"
export FG_INSTALL="${FG_WORKSPACE}/install"
export FG_JOBS="${FG_JOBS:-$(nproc)}"

# Common flags shared across ALL Emscripten-compiled libraries & FlightGear
# -pthread: SharedArrayBuffer threading (requires COOP/COEP headers in browser)
# -fwasm-exceptions: native WebAssembly exception handling (fast & compact)
# Put -O2 -DNDEBUG in *_RELEASE so CMake try_compile checks don't invoke wasm-opt -O2
export FG_BASE_FLAGS="-pthread -fwasm-exceptions"
export FG_RELEASE_FLAGS="-O2 -DNDEBUG"
export FG_COMMON_FLAGS="${FG_BASE_FLAGS} ${FG_RELEASE_FLAGS}"

export FG_CMAKE_COMMON_ARGS=(
  "-G" "Ninja"
  "-DCMAKE_BUILD_TYPE=Release"
  "-DCMAKE_INSTALL_PREFIX=${FG_INSTALL}"
  "-DCMAKE_PREFIX_PATH=${FG_INSTALL}"
  "-DCMAKE_FIND_ROOT_PATH=${FG_INSTALL}"
  "-DCMAKE_FIND_ROOT_PATH_MODE_LIBRARY=BOTH"
  "-DCMAKE_FIND_ROOT_PATH_MODE_INCLUDE=BOTH"
  "-DCMAKE_FIND_ROOT_PATH_MODE_PACKAGE=BOTH"
  "-DCMAKE_POLICY_VERSION_MINIMUM=3.5"
  "-DCMAKE_C_FLAGS=${FG_BASE_FLAGS}"
  "-DCMAKE_CXX_FLAGS=${FG_BASE_FLAGS}"
  "-DCMAKE_C_FLAGS_RELEASE=${FG_RELEASE_FLAGS}"
  "-DCMAKE_CXX_FLAGS_RELEASE=${FG_RELEASE_FLAGS}"
  "-DCMAKE_EXE_LINKER_FLAGS=${FG_BASE_FLAGS}"
  "-DCMAKE_SHARED_LINKER_FLAGS=${FG_BASE_FLAGS}"
  "-DBUILD_SHARED_LIBS=OFF"
)

mkdir -p "${FG_SRC}" "${FG_BUILD}" "${FG_INSTALL}"
