# flightgear-wasm

Porting [FlightGear](https://gitlab.com/flightgear/flightgear) (`next`, 2024.2.0) to WebAssembly using Emscripten (`emcmake cmake` / `emmake`), keeping the original C++ implementation as close to 1:1 as possible.

## Target Architecture
- **Compiler / Toolchain**: Emscripten 7.0.5 (`-pthread -fwasm-exceptions -O2 -DNDEBUG`)
- **Graphics**: OpenSceneGraph (FlightGear fork) configured for OpenGL ES 3.0 -> **WebGL2** (`-sFULL_ES3=1 -sMIN_WEBGL_VERSION=2 -sMAX_WEBGL_VERSION=2`)
- **Audio**: OpenAL Soft -> **Web Audio API**
- **Data**: Minimal FGData subset mounted in Emscripten VFS / IndexedDB
- **Verification**: Release build served with COOP/COEP headers (`Cross-Origin-Opener-Policy: same-origin`, `Cross-Origin-Embedder-Policy: require-corp`) and verified in headless Chrome

## Source Revisions
- `openscenegraph`: `9090931` (`next`)
- `simgear`: `a792596` (`next`)
- `flightgear`: `29cc4bf` (`next`)

## Milestones
- [x] M1: Toolchain setup (`cmake 4.5.1`, `ninja 1.13.2`, `emcc 7.0.5`) & source checkouts
- [x] M2: Emscripten C++ dependencies (`zlib`, `libpng`, `libjpeg-turbo`, `freetype`, `xz/liblzma`, `nlohmann_json`, `fmt`, `c-ares`, `curl`, `openal-soft`, etc.)
- [x] M3: OpenSceneGraph (FG fork) static GLES3/WebGL2 build
- [x] M4: SimGear static build
- [x] M5: FlightGear Release link (`.html`/`.js`/`.wasm`)
- [x] M6: Minimal FGData packaging + COOP/COEP server + headless Chrome verification

## Verification Log (Headless Chrome, COOP/COEP + WebGL2 + pthreads)
```
[env] crossOriginIsolated=true SharedArrayBuffer=function
[webgl2] renderer=WebKit WebGL version=WebGL 2.0 (OpenGL ES 3.0 Chromium)
[vfs] mounted /fgdata/version (9 bytes)
[vfs] mounted /fgdata/defaults.xml (627 bytes)
[vfs] mounted /fgdata/options.xml (71 bytes)
[vfs] mounted /fgdata/Aircraft/ufo/ufo-set.xml (254 bytes)
[vfs] minimal FGData subset ready
[runtime] WebAssembly runtime initialized
[stdout] FlightGear version: 2024.2.0
[stdout] Revision: none
[stdout] Build-Date:
[stdout] Build-Type: Dev
[stdout] SimGear version: 2024.2.0
[stdout] OSG version: 3.6.5
[stdout] Base Package (FGData) at Path "/fgdata" is version:2024.2.0
[runtime] postRun reached
```
All 17 browser events completed with 0 console errors, 0 aborts, and 0 unhandled rejections.

## Build Artifacts (Release)
- `web/fgfs.wasm`: 17 MB (`-O2 -DNDEBUG -pthread -fwasm-exceptions -sFULL_ES3=1 -sMIN_WEBGL_VERSION=2 -sMAX_WEBGL_VERSION=2`)
- `web/fgfs.js`: 219 KB (with `FS`, `IDBFS`, `ccall`, `cwrap`, `PTHREAD_POOL_SIZE=4`)
- Static WASM libraries built into `/workspace/install`:
  - `zlib`, `libpng`, `libjpeg-turbo`, `freetype`, `liblzma`, `nlohmann_json`, `fmt`, `c-ares`, `curl`
  - `OpenSceneGraph` (FG fork 3.6.5 / 2024.2.0, GLES3) + plugins (`dds`, `freetype`, `jpeg`, `mdl`, `osg`, `osga`, `osgterrain`, `png`, `rgb`, `tga`, `txf`, `zip`)
  - `SimGear` (`libSimGearCore.a`, `libSimGearScene.a`, `libFGExpat.a`)
  - `FlightGear` (`fgfs.wasm`)

## Notes & Next Steps for Full 3D Interactive Flight
- Desktop-only components disabled: Qt6 launcher, Sentry, DBus, VR/OpenXR, IAX/FGCom, HID/event input, PLIB joystick, Swift, Pango rich-text (`SG_HAVE_PANGO` guarded).
- Audio uses Emscripten's built-in OpenAL 1.1 API mapped to the Web Audio API.
- The current verification boots `fgfs.wasm` end-to-end with `--fg-root=/fgdata --fg-aircraft=/fgdata/Aircraft --aircraft=ufo --version` against a minimal FGData subset in Emscripten VFS/IDBFS. Full interactive 3D rendering requires adding an Emscripten/EGL `osgViewer::GraphicsWindow` implementation, switching the main loop to `emscripten_set_main_loop`, and supplying the full FGData shaders/textures/scenery package.
