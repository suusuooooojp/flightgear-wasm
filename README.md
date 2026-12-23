# flightgear-wasm

Porting [FlightGear](https://gitlab.com/flightgear/flightgear) (`next`, 2024.2.0) to WebAssembly using Emscripten (`emcmake cmake` / `emmake`), keeping the original C++ implementation as close to 1:1 as possible.

## Target Architecture
- **Compiler / Toolchain**: Emscripten 7.0.5 (`-pthread -fwasm-exceptions -O2 -DNDEBUG`)
- **Graphics**: OpenSceneGraph (FlightGear fork 3.6.5 / 2024.2.0) configured for OpenGL ES 3.0 -> **WebGL2** (`-sFULL_ES3=1 -sMIN_WEBGL_VERSION=2 -sMAX_WEBGL_VERSION=2`)
- **Windowing / WSI**: `GraphicsWindowEmscripten` (EGL/WebGL2 context ownership on main thread, DPR-aware canvas resize, keyboard/mouse/wheel/pointerlock bridged to OSG `EventQueue`)
- **Main Loop**: Non-blocking `emscripten_set_main_loop` tick driving `fgOSMainLoop` / `FGRenderer::update()` / `viewer_base->frame()` with exported telemetry hooks (`_fg_wasm_get_frame_count`, `_fg_wasm_set_camera_view`, etc.)
- **Audio**: OpenAL 1.1 API -> Web Audio API
- **Data**: FGData 2024.2.0 minimal 3D rendering package (`3.3 MB`, 38 files) mounted in Emscripten VFS / IDBFS
- **Verification**: Release build served with COOP/COEP headers (`Cross-Origin-Opener-Policy: same-origin`, `Cross-Origin-Embedder-Policy: require-corp`) and verified in headless Chrome (SwiftShader WebGL2)

## Source Revisions
- `openscenegraph`: `9090931` (`next`)
- `simgear`: `a792596` (`next`)
- `flightgear`: `29cc4bf` (`next`)

## Milestones
- [x] M1: Toolchain setup (`cmake 4.5.1`, `ninja 1.13.2`, `emcc 7.0.5`) & source checkouts
- [x] M2: Emscripten C++ dependencies (`zlib`, `libpng`, `libjpeg-turbo`, `freetype`, `xz/liblzma`, `nlohmann_json`, `fmt`, `c-ares`, `curl`)
- [x] M3: OpenSceneGraph (FG fork) static GLES3/WebGL2 build
- [x] M4: SimGear static build (`libSimGearCore.a`, `libSimGearScene.a`, `libFGExpat.a`)
- [x] M5: FlightGear Release link (`fgfs.wasm` / `fgfs.js`)
- [x] M6: Minimal FGData VFS/IDBFS web bundle + COOP/COEP server + headless Chrome boot check
- [x] M7: `GraphicsWindowEmscripten` (WebGL2 context, `makeCurrent`/`swapBuffers`, DPR resize, keyboard/mouse/wheel/pointerlock, SingleThreaded context safety with `-pthread`)
- [x] M8: Non-blocking `emscripten_set_main_loop` integration + frame telemetry & property bridge
- [x] M9: 3D rendering FGData package (Compositor `default.xml`/`gui.xml`, Effects, WebGL2 GLSL ES 3.00 shaders, Materials, Airports/Navaids, Timezone, Translations, Environment, UFO aircraft)
- [x] M10: Headless Chrome (SwiftShader WebGL2) live 3D rendering verification (412 continuous frames, before/after screenshots, pixel variance & diff, 0 shader/program/GL/console errors)

## Release Artifact Sizes
- `web/fgfs.wasm`: **17 MB** (`17,717,538 bytes`)
- `web/fgfs.js`: **295 KB**
- `web/fgdata/`: **3.3 MB** (38 files)

## M10 Headless Chrome Verification Results
Verified via `python3 scripts/verify_m10_chrome.py`:
- **Frames rendered**: `412` continuous frames (`last_ms=6.57 ms`, `avg_ms=30.76 ms`, `sim_time=3.925 s`, `scenery_loaded=1`)
- **WebGL2 draw/shader stats**: `compileShader=6`, `linkProgram=3`, `drawArrays=1685`, `drawElements=242`, `uniformMatrix4fv=1927`
- **Errors**: `shaderErrors=[]`, `programErrors=[]`, `glErrors=0`, `errors=[]`
- **Camera/input response**: `heading_offset: 0 -> 65`, `pitch_offset: 0 -> 22`, `fov: 60 -> 52`
- **Screenshot analysis**:
  - `logs/m10_screenshot_before.png` (`138,269 bytes`): `unique_colors=1273`, `rgb_mean=[81.46, 117.22, 163.27]`, `rgb_std=[47.83, 52.02, 57.8]`, `is_solid=false`
  - `logs/m10_screenshot_after.png` (`220,444 bytes`): `unique_colors=5109`, `rgb_mean=[133.31, 166.85, 210.8]`, `rgb_std=[56.47, 50.98, 40.79]`, `is_solid=false`
  - **Before -> After diff**: `changed_pixels=352,392 / 354,270 (99.47%)`, `mean_abs_rgb_diff=71.748`

## Key Root Causes Fixed in M9/M10
1. **SimGear `Compositor.cxx` overriding `useModelViewAndProjectionUniforms`**: Enabled `<use-osg-uniforms type="bool">true</use-osg-uniforms>` and `<use-vertex-attribute-aliasing type="bool">true</use-vertex-attribute-aliasing>` in `Compositor/default.xml` so OSG uploads `osg_ModelViewProjectionMatrix`.
2. **NaN projection matrix in `CameraGroup.cxx`**: Fixed `web/fgdata/defaults.xml` perspective XML tag names (`<fovy-deg>`, `<near>`, `<far>` instead of `<field-of-view-deg>`, `<near-field>`, `<far-field>`) which previously left `zNear = 0.0` and collapsed the frustum.
3. **WebGL2 `mediump float` overflow on 50 km `SGSkyDome`**: Switched `Shaders/WebGL2/skydome.{vert,frag}` to `precision highp float;` and normalized vertex direction in the vertex shader.
4. **Live WebGL2 screenshot capture**: Captured `canvas.toDataURL('image/png')` directly inside the `drawElements` tick before the browser clears the default backbuffer (keeping `preserveDrawingBuffer: false` for runtime performance).

## Known Limitations
- Current FGData package (`3.3 MB`, 38 files) focuses on core boot, NavCache (`KSFO`), Compositor, Materials, and WebGL2 atmospheric sky/sun/cloud/horizon rendering; full terrain `.btg.gz` scenery tiles, textured airports, and full `c172p` / `ufo` `.ac` 3D aircraft models require bundling the corresponding FGData assets and registering static OSG plugins (`png`, `jpeg`, `freetype`, `osg`, `ac`).
- One-time benign warnings remain at startup for missing optional assets (`Geodata/koppen-geiger.png`, `Astro/stars`, `Models/Geometry/glider.ac`, desktop `ClipPlane::apply(State&)` not in GLES3, and `CURL` HTTPS METAR fetch).
- OSG runs in `SingleThreaded` mode on Emscripten so WebGL2 context ownership strictly stays on the browser main thread.
