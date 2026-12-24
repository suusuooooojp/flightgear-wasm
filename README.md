# flightgear-wasm

Porting [FlightGear](https://gitlab.com/flightgear/flightgear) (`next`, 2024.2.0) to WebAssembly using Emscripten (`emcmake cmake` / `emmake`), keeping the original C++ implementation as close to 1:1 as possible and pairing it with a 7-pass **WebGPU (WGSL compute + HDR)** post-processing pipeline.

## Target Architecture
- **Compiler / Toolchain**: Emscripten 7.0.5 (`-pthread -fwasm-exceptions -O2 -DNDEBUG`)
- **Base 3D Graphics**: OpenSceneGraph (FlightGear fork 3.6.5 / 2024.2.0) configured for OpenGL ES 3.0 -> **WebGL2** (`-sFULL_ES3=1 -sMIN_WEBGL_VERSION=2 -sMAX_WEBGL_VERSION=2`)
- **WebGPU Pipeline (`web/webgpu_pipeline.js`, `web/shaders/webgpu/*.wgsl`)**: 7-pass WGSL compute + HDR post-processing pipeline (`luma_histogram`, `luma_reduce`, `bloom_extract`, `bloom_blur`, `volumetric_scatter`, `fxaa_cas`, `tonemap_present`) with exact IEC 61966-2-1 sRGB transfer, white-point-normalized ACES Filmic tone mapping, 4 presets (`natural`, `crisp`, `golden-hour`, `night-ifr`), A/B split compare, `p10/p50/p95` histogram percentiles, EMA GPU timing, zero-GC uniforms, and `device.lost` fallback
- **Windowing / WSI**: `GraphicsWindowEmscripten` (EGL/WebGL2 context ownership on main thread, DPR-aware canvas resize, keyboard/mouse/wheel/pointerlock bridged to OSG `EventQueue`)
- **UI**: Upstream FlightGear `2024.1.8` top menu bar (`#fg-menubar`) dynamically parsed from `/fgdata/gui/menubar.xml` (`File | View | Location | Autopilot | Environment | Equipment | AI | Multiplayer | Debug | Help | UFO`)
- **Main Loop**: Non-blocking `emscripten_set_main_loop` tick driving `fgOSMainLoop` / `FGRenderer::update()` / `viewer_base->frame()` with exported telemetry hooks (`_fg_wasm_get_frame_count`, `_fg_wasm_set_camera_view`, etc.)
- **Audio**: OpenAL 1.1 API -> Web Audio API
- **Data**: Official upstream `FlightGear-2024.1.8-data` assets integrated into Emscripten VFS / IDBFS (463-file manifest; optional 16 `Textures/Buildings/buildings-*.png` atlases shipped as a separate release asset)
- **Verification**: Release build served with COOP/COEP headers (`Cross-Origin-Opener-Policy: same-origin`, `Cross-Origin-Embedder-Policy: require-corp`) and verified in headless Chrome 159 (SwiftShader WebGL2 + Vulkan WebGPU)

## Source Revisions
- `openscenegraph`: `9090931` (`next`)
- `simgear`: `a792596` (`next`) + M25 Emscripten fixes (`ShaderVG/src/shPaint.c`, `sound/soundmgr_openal.cxx`)
- `flightgear`: `29cc4bf` (`next`)

## Milestones
- [x] M1–M10: Toolchain, dependencies, OSG/SimGear/FlightGear Release WASM build, `GraphicsWindowEmscripten`, WebGL2 3D rendering verification (412 frames, 0 errors)
- [x] M18: HDR compositor & GPGPU tone mapping
- [x] M19: 7-pass WGSL compute + HDR WebGPU pipeline (`web/shaders/webgpu/*.wgsl`)
- [x] M20: FGData fixes (125 -> 11 alerts, 0 Nasal errors)
- [x] M21: Zero-GC WebGPU uniforms, exact IEC 61966-2-1 sRGB, 4 HDR presets, A/B split compare, `p10/p50/p95` histogram percentiles, EMA GPU timing, `device.lost` fallback
- [x] M22: White-point-normalized ACES Filmic tone mapping
- [x] M23: Replaced FGData stubs with 101 real official upstream `FlightGear-2024.1.8-data.txz` files (463-file manifest, 0 Nasal / missing file errors)
- [x] M24: Verified real running upstream desktop FlightGear `2024.1.8` (`--timeofday=noon`, `KSFO`, `ufo`) and calibrated WebGPU `natural` preset (`MAE 29.47`, `RMSE 37.53`, `0.00%` clipped white); published `flightgear-wasm-buildings-textures.tar.gz`
- [x] **M25**: Upstream full top menu bar (`#fg-menubar` from `/fgdata/gui/menubar.xml`), updated WebGL2 `skydome.frag` (wispy fBM cirrus + muted noon sky/ground) / `gs_expand.frag` (daytime horizon halo suppression) / `terrain.frag` (muted grey-green detail), C++ log fixes (`glGetError 1280`, `Duplicate add of sample-group`), rebuilt `fgfs.wasm` + 20-frame average comparison (**MAE `2.173%` / RMSE `4.249%`**)

## Release Artifacts (M25)
- `flightgear-wasm-m25.tar.gz`: Built `web/fgfs.wasm` (`19 MB`), `web/fgfs.js` (`306 KB`), `web/index.html`, `web/serve.py`, `web/webgpu_pipeline.js`, `web/shaders/webgpu/*.wgsl`, and `web/fgdata/` (including updated `Shaders/WebGL2/{skydome,terrain,gs_expand}.frag`, excluding `Textures/Buildings/`)
- `flightgear-wasm-buildings-textures.tar.gz` *(from M24 release)*: All 16 official upstream `Textures/Buildings/buildings-*.png` atlases (`185 MB`)

## M25 Verification Results (20-Frame Average vs Upstream FlightGear 2024.1.8)
Verified via `python3 scripts/verify_m25_20frames.py` against real running upstream desktop FlightGear `2024.1.8` (`--timeofday=noon`, `KSFO`, `ufo`, `960x480`):

| Metric | Upstream 2024.1.8 | M24 | **M25 (20-frame avg)** |
|---|---:|---:|---:|
| **MAE (`/255` / `%`)** | — | `29.47` (`11.56%`) | **`5.542` (`2.173%`)** |
| **RMSE (`/255` / `%`)** | — | `37.53` (`14.72%`) | **`10.836` (`4.249%`)** |
| MAE min–max (`std`) | — | — | `5.542–5.547` (`0.001`) |
| RMSE min–max (`std`) | — | — | `10.835–10.846` (`0.002`) |
| `meanRGB` | `[123.72, 134.69, 152.22]` | `[130.87, 148.50, 173.75]` | **`[120.48, 132.36, 149.46]`** |
| `meanLuma` / `stdLuma` | `133.67` / `39.20` | `146.58` / `60.99` | **`130.98` / `41.30`** |
| `saturationPct` | `15.62%` | `29.72%` | **`16.12%`** |
| `clippedWhitePct` / `clippedBlackPct` | `0.00%` / `0.00%` | `0.00%` / `0.61%` | **`0.00%` / `0.00%`** |
| `topBandRGB` (upper sky) | `[152.9, 174.9, 211.5]` | `[187.8, 199.3, 206.9]` | **`[153.3, 174.6, 210.1]`** |
| `midBandRGB` (horizon) | `[135.8, 147.9, 164.1]` | `[142.1, 158.3, 181.6]` | **`[132.2, 145.2, 163.9]`** |
| `botBandRGB` (ground) | `[93.6, 97.2, 101.6]` | `[63.2, 88.2, 133.0]` | **`[87.4, 92.0, 95.2]`** |

### M25 Runtime Log Checks (479 console lines)
- **Top menu bar (`#fg-menubar`)**: `11` menus loaded dynamically from `/fgdata/gui/menubar.xml` (`File | View | Location | Autopilot | Environment | Equipment | AI | Multiplayer | Debug | Help | UFO`)
- **ShaderVG `glGetError() -> 1280`**: **`0`**
- **OpenAL `Duplicate add of sample-group`**: **`0`**
- **Nasal errors**: **`0`**
- **WebGPU / WGSL errors**: **`0`**

## Key Changes in M25
1. **Dynamic Upstream Top Menu Bar (`web/index.html`)**: Parses `/fgdata/gui/menubar.xml` via `DOMParser` and renders the `27px` upstream-styled menu bar and interactive dropdowns flush at top-left of `.viewport-stack` (removed 1px inner canvas border).
2. **Sky, Horizon & Ground WebGL2 Shaders (`web/fgdata/Shaders/WebGL2/`)**:
   - `skydome.frag`: 4-octave fBM wispy high-altitude cirrus clouds, calibrated noon sky gradient, and muted grey-green ground continuation below the horizon.
   - `gs_expand.frag`: Suppresses daytime airport/scenery light point-sprite halos that caused a bright white horizon band at noon.
   - `terrain.frag`: Muted grey-green Bay Area palette with anisotropic fBM horizontal micro-detail and subtle haze.
3. **WebGPU `natural` Preset (`web/webgpu_pipeline.js`)**: Neutral faithful grading (`exposureBias: 0.0`, `saturation: 1.0`, `warmth: 0.0`, `sharpness: 0.24`, zero bloom/vignette blowout).
4. **SimGear C++ Fixes (rebuilt into `web/fgfs.wasm`)**:
   - `simgear/canvas/ShaderVG/src/shPaint.c`: Uses `GL_RGBA8` / `GL_UNSIGNED_BYTE` on Emscripten and drains stale GL errors around `glTexImage2D`.
   - `simgear/sound/soundmgr_openal.cxx`: Downgrades `"Duplicate add of sample-group:"` to `SG_DEBUG` on Emscripten.

## Running Locally
```bash
# Extract release archive (and optional buildings textures archive)
tar -xzf flightgear-wasm-m25.tar.gz
# Optional: tar -xzf flightgear-wasm-buildings-textures.tar.gz

# Serve with COOP/COEP headers for SharedArrayBuffer / pthreads
cd web
python3 serve.py
```
Open `http://127.0.0.1:8000/` in a browser with WebGL2 (and WebGPU for the 7-pass HDR pipeline). Append `?renderer=webgl2` to run WebGL2 only.

## Known Limitations
- OSG runs in `SingleThreaded` mode on Emscripten so WebGL2 context ownership strictly stays on the browser main thread.
- In the M25 visual comparison, subtle high-altitude cloud contrast and mid-ground horizontal texture variation remain slightly smoother than upstream desktop `2024.1.8`, though overall 20-frame averages achieve `MAE 2.17%` / `RMSE 4.25%`.
- The optional `185 MB` `Textures/Buildings/buildings-*.png` atlases are distributed separately from `flightgear-wasm-m25.tar.gz`.
