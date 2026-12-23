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
- [ ] M3: OpenSceneGraph (FG fork) static GLES3/WebGL2 build
- [ ] M4: SimGear static build
- [ ] M5: FlightGear Release link (`.html`/`.js`/`.wasm`)
- [ ] M6: Minimal FGData packaging + COOP/COEP server + headless Chrome verification
