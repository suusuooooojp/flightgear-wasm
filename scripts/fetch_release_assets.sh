#!/usr/bin/env bash
set -euo pipefail

# Fetches prebuilt fgfs.wasm, fgfs.js, and web/fgdata/ from GitHub Releases
# during Render (or local clean-clone) builds without overwriting git-tracked UI files.
REPO="${FG_GITHUB_REPO:-suusuooooojp/flightgear-wasm}"
TAG="${FG_RELEASE_TAG:-v2024.2.0-wasm-m35}"
ASSET="${FG_RELEASE_ASSET:-flightgear-wasm-m35.tar.gz}"
BASE_URL="https://github.com/${REPO}/releases/download/${TAG}"

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
WEB_DIR="${ROOT_DIR}/web"

if [[ -f "${WEB_DIR}/fgfs.wasm" && -f "${WEB_DIR}/fgfs.js" && -f "${WEB_DIR}/fgdata/navdata_2024_2.cache.gz" && -d "${WEB_DIR}/fgdata/Scenery/Objects/w130n30/w123n37" ]]; then
  echo "[fetch] Runtime assets already present in ${WEB_DIR}; skipping download."
  exit 0
fi

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "${TMP_DIR}"' EXIT

echo "[fetch] Downloading ${ASSET} from ${BASE_URL} ..."
curl -fsSL -o "${TMP_DIR}/${ASSET}" "${BASE_URL}/${ASSET}"
curl -fsSL -o "${TMP_DIR}/${ASSET}.sha256" "${BASE_URL}/${ASSET}.sha256"

echo "[fetch] Verifying SHA-256 ..."
(cd "${TMP_DIR}" && sha256sum -c "${ASSET}.sha256")

echo "[fetch] Extracting fgfs.js, fgfs.wasm, and web/fgdata/ into ${ROOT_DIR} ..."
tar -xzf "${TMP_DIR}/${ASSET}" -C "${ROOT_DIR}" web/fgfs.js web/fgfs.wasm web/fgdata

if [[ -d "${WEB_DIR}/overrides" ]]; then
  echo "[fetch] Applying ${WEB_DIR}/overrides/* into ${WEB_DIR}/fgdata/ ..."
  cp -rf "${WEB_DIR}/overrides/"* "${WEB_DIR}/fgdata/"
fi

echo "[fetch] Done. Ready to serve ${WEB_DIR}."
ls -lh "${WEB_DIR}/fgfs.js" "${WEB_DIR}/fgfs.wasm"
