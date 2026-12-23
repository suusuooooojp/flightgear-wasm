#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/env.sh"

WEB_DIR="/workspace/flightgear-wasm/web"
FGDATA_DIR="${WEB_DIR}/fgdata"
mkdir -p "${FGDATA_DIR}" "${FGDATA_DIR}/Nasal" "${FGDATA_DIR}/Aircraft" "${FGDATA_DIR}/Translations/default"

# Copy built Release WASM artifacts
cp -f "${FG_BUILD}/flightgear/src/Main/fgfs.js" "${WEB_DIR}/fgfs.js"
cp -f "${FG_BUILD}/flightgear/src/Main/fgfs.wasm" "${WEB_DIR}/fgfs.wasm"

# Create minimal FGData subset matching FlightGear 2024.2.0
cat > "${FGDATA_DIR}/version" << 'EOF'
2024.2.0
EOF

cat > "${FGDATA_DIR}/defaults.xml" << 'EOF'
<?xml version="1.0"?>
<PropertyList>
  <sim>
    <startup>
      <splash-screen type="bool">false</splash-screen>
      <intro-music type="bool">false</intro-music>
    </startup>
    <rendering>
      <multithreading-mode>SingleThreaded</multithreading-mode>
      <shaders>
        <quality-level-internal type="int">0</quality-level-internal>
      </shaders>
    </rendering>
    <sound>
      <enabled type="bool">true</enabled>
      <volume type="float">0.5</volume>
    </sound>
    <aircraft>ufo</aircraft>
    <fg-root>/fgdata</fg-root>
    <time>
      <warp type="int">0</warp>
    </time>
  </sim>
</PropertyList>
EOF

cat > "${FGDATA_DIR}/options.xml" << 'EOF'
<?xml version="1.0"?>
<PropertyList>
  <usage></usage>
</PropertyList>
EOF

mkdir -p "${FGDATA_DIR}/Aircraft/ufo"
cat > "${FGDATA_DIR}/Aircraft/ufo/ufo-set.xml" << 'EOF'
<?xml version="1.0"?>
<PropertyList>
  <sim>
    <description>UFO (Minimal WASM Test Craft)</description>
    <flight-model>ufo</flight-model>
    <status>production</status>
    <minimum-fg-version>2024.2.0</minimum-fg-version>
  </sim>
</PropertyList>
EOF

echo "Packaged web bundle in ${WEB_DIR}:"
ls -lh "${WEB_DIR}/fgfs.js" "${WEB_DIR}/fgfs.wasm"
ls -la "${FGDATA_DIR}"
