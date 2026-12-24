/**
 * FlightGear WASM — WebGPU 7-Pass Compute + HDR Post-Processing Pipeline (M19)
 *
 * Maximizes native WebGPU capabilities (WGSL compute, shared-memory atomics,
 * rgba16float storage textures, timestamp-query profiling):
 *   1. luma_histogram.wgsl     — @compute @workgroup_size(16,16) 256-bin atomic<u32> shared-memory luminance histogram
 *   2. luma_reduce.wgsl        — @compute @workgroup_size(16,16) shared-memory parallel luminance reduction + temporal eye adaptation
 *   3. bloom_extract.wgsl      — @compute @workgroup_size(16,16) half-res soft-knee HDR bright-pass -> rgba16float storage texture
 *   4. bloom_blur.wgsl (H + V) — @compute @workgroup_size(16,16) 13-tap separable Gaussian bloom blur
 *   5. volumetric_scatter.wgsl — @compute @workgroup_size(16,16) radial atmospheric light-shafts (god-rays)
 *   6. fxaa_cas.wgsl           — @compute @workgroup_size(16,16) full-res FXAA 3.11 edge anti-aliasing + Contrast Adaptive Sharpening
 *   7. tonemap_present.wgsl    — @vertex/@fragment fullscreen triangle: ACES Filmic tone mapping, vignette, anti-banding dither
 *
 * Presentation modes:
 *   - 'swapchain' (default on hardware GPUs): zero-copy copyExternalImageToTexture -> WebGPU canvas swapchain
 *   - 'offscreen' (auto on SwiftShader/headless, or ?wgpu_present=offscreen): writeTexture -> 7 WGSL passes -> mapAsync -> 2D canvas blit
 *     (avoids Chromium's headless SwiftShader SharedImageBackingFactory crash on WebgpuSwapChainTexture)
 *
 * Hardware profiling via WebGPU `timestamp-query` feature (14 timestamps across 7 passes).
 * Non-blocking async readback exposes real-time metrics on window.__fgWebGPU.
 */
(function () {
  'use strict';

  const SHADER_BASE = '/shaders/webgpu';
  const SHADER_FILES = [
    'luma_histogram.wgsl',
    'luma_reduce.wgsl',
    'bloom_extract.wgsl',
    'bloom_blur.wgsl',
    'volumetric_scatter.wgsl',
    'fxaa_cas.wgsl',
    'tonemap_present.wgsl',
  ];

  class FlightGearWebGPUPipeline {
    constructor(opts) {
      this.sourceCanvas = opts.sourceCanvas;
      this.targetCanvas = opts.targetCanvas;
      this.presentPref = (opts.presentMode || 'auto').toLowerCase();
      this.onStatus = opts.onStatus || (() => {});
      this.onLog = opts.onLog || ((t, m) => console.log(`[${t}] ${m}`));

      this.device = null;
      this.adapter = null;
      this.ctx = null;
      this.ctx2d = null;
      this.presentMode = 'swapchain';
      this.format = 'rgba8unorm';
      this.hasTimestamps = false;
      this.hasSubgroups = false;

      this.width = 0;
      this.height = 0;
      this.halfW = 0;
      this.halfH = 0;
      this._srcPixels = null;
      this._flippedPixels = null;
      this._imageData = null;

      this.running = false;
      this.rafId = 0;
      this.lastTime = 0;
      this.frames = 0;

      this._expMapping = false;
      this._histMapping = false;
      this._tsMapping = false;
      this._outMapping = false;

      this.state = {
        supported: !!navigator.gpu,
        ready: false,
        mode: 'webgpu',
        presentMode: null,
        adapterInfo: null,
        features: [],
        preferredFormat: null,
        shaderModules: [],
        pipelines: [],
        frames: 0,
        avgLuma: 0,
        exposure: 1.0,
        histogram: { peakBin: 0, peakCount: 0, totalSamples: 0 },
        gpuTotalMs: 0,
        gpuPassMs: {
          histogram: 0,
          luma: 0,
          bloomExtract: 0,
          bloomBlur: 0,
          scatter: 0,
          fxaa: 0,
          present: 0,
        },
        hasTimestamps: false,
        hasSubgroups: false,
        samplePixel: null,
        errors: [],
      };
      window.__fgWebGPU = this.state;
    }

    async init() {
      if (!navigator.gpu) {
        this.state.supported = false;
        this.onStatus('warn', 'WebGPU: unavailable (WebGL2)');
        this.onLog('webgpu', 'navigator.gpu not available; staying on WebGL2');
        return false;
      }

      try {
        const adapter = await navigator.gpu.requestAdapter({ powerPreference: 'high-performance' });
        if (!adapter) {
          this.onStatus('warn', 'WebGPU: no adapter (WebGL2)');
          this.onLog('webgpu', 'requestAdapter() returned null; staying on WebGL2');
          return false;
        }
        this.adapter = adapter;

        const info = adapter.info || {};
        this.state.adapterInfo = {
          vendor: info.vendor || '',
          architecture: info.architecture || '',
          device: info.device || '',
          description: info.description || '',
        };
        this.state.features = Array.from(adapter.features || []);

        const isSwiftShader =
          (info.architecture || '').toLowerCase().includes('swiftshader') ||
          (info.vendor || '').toLowerCase().includes('swiftshader');

        if (this.presentPref === 'offscreen' || (this.presentPref === 'auto' && isSwiftShader)) {
          this.presentMode = 'offscreen';
        } else {
          this.presentMode = 'swapchain';
        }
        this.state.presentMode = this.presentMode;

        const requiredFeatures = [];
        for (const f of ['timestamp-query', 'float32-filterable', 'rg11b10ufloat-renderable', 'subgroups']) {
          if (adapter.features.has(f)) requiredFeatures.push(f);
        }
        this.hasTimestamps = requiredFeatures.includes('timestamp-query');
        this.hasSubgroups = requiredFeatures.includes('subgroups');
        this.state.hasTimestamps = this.hasTimestamps;
        this.state.hasSubgroups = this.hasSubgroups;

        this.device = await adapter.requestDevice({ requiredFeatures });
        this.device.addEventListener('uncapturederror', (e) => {
          const msg = e.error ? e.error.message : String(e);
          this.state.errors.push(msg);
          this.onLog('webgpu-err', msg);
        });
        this.device.lost.then((lostInfo) => {
          const msg = `device lost: ${lostInfo.reason} ${lostInfo.message}`;
          this.state.errors.push(msg);
          this.onLog('webgpu-err', msg);
          this.running = false;
        });

        this.format = this.presentMode === 'swapchain'
          ? navigator.gpu.getPreferredCanvasFormat()
          : 'rgba8unorm';
        this.state.preferredFormat = this.format;

        if (this.presentMode === 'swapchain') {
          this.ctx = this.targetCanvas.getContext('webgpu');
          if (!this.ctx) {
            throw new Error('Failed to get webgpu canvas context');
          }
          this.ctx.configure({
            device: this.device,
            format: this.format,
            alphaMode: 'opaque',
            usage: GPUTextureUsage.RENDER_ATTACHMENT,
          });
        } else {
          this.ctx2d = this.targetCanvas.getContext('2d', { willReadFrequently: false });
          if (!this.ctx2d) {
            throw new Error('Failed to get 2d blit context for WebGPU offscreen output');
          }
        }

        // Compile all 7 WGSL shader modules
        const modules = {};
        for (const file of SHADER_FILES) {
          const resp = await fetch(`${SHADER_BASE}/${file}`);
          if (!resp.ok) throw new Error(`HTTP ${resp.status} loading ${file}`);
          const code = await resp.text();
          const mod = this.device.createShaderModule({ label: file, code });
          if (mod.getCompilationInfo) {
            const cinfo = await mod.getCompilationInfo();
            for (const m of cinfo.messages) {
              if (m.type === 'error') {
                const emsg = `${file}:${m.lineNum}:${m.linePos} ${m.message}`;
                this.state.errors.push(emsg);
                this.onLog('webgpu-wgsl', emsg);
              }
            }
          }
          modules[file] = mod;
          this.state.shaderModules.push(file);
        }

        this._createPipelines(modules);
        this._createBuffers();
        this._resizeTextures(this.sourceCanvas.width || 960, this.sourceCanvas.height || 480);

        this.state.ready = true;
        const label = info.architecture || info.vendor || 'GPU';
        this.onStatus('ok', `WebGPU: OK (${label}/${this.presentMode})`);
        this.onLog(
          'webgpu',
          `initialized adapter=${info.vendor}/${info.architecture} present=${this.presentMode} format=${this.format} timestamps=${this.hasTimestamps} subgroups=${this.hasSubgroups} shaders=${this.state.shaderModules.length} pipelines=${this.state.pipelines.length} features=${this.state.features.length}`
        );
        return true;
      } catch (err) {
        this.state.errors.push(String(err));
        this.onStatus('warn', 'WebGPU: fallback WebGL2');
        this.onLog('webgpu', `init failed, falling back to WebGL2: ${err}`);
        return false;
      }
    }

    _createPipelines(modules) {
      const d = this.device;

      this.sampler = d.createSampler({
        label: 'linear-clamp',
        magFilter: 'linear',
        minFilter: 'linear',
        addressModeU: 'clamp-to-edge',
        addressModeV: 'clamp-to-edge',
      });

      this.pipeHist = d.createComputePipeline({
        label: 'luma_histogram',
        layout: 'auto',
        compute: { module: modules['luma_histogram.wgsl'], entryPoint: 'main' },
      });

      this.pipeLuma = d.createComputePipeline({
        label: 'luma_reduce',
        layout: 'auto',
        compute: { module: modules['luma_reduce.wgsl'], entryPoint: 'main' },
      });

      this.pipeBloomExtract = d.createComputePipeline({
        label: 'bloom_extract',
        layout: 'auto',
        compute: { module: modules['bloom_extract.wgsl'], entryPoint: 'main' },
      });

      this.pipeBloomBlur = d.createComputePipeline({
        label: 'bloom_blur',
        layout: 'auto',
        compute: { module: modules['bloom_blur.wgsl'], entryPoint: 'main' },
      });

      this.pipeScatter = d.createComputePipeline({
        label: 'volumetric_scatter',
        layout: 'auto',
        compute: { module: modules['volumetric_scatter.wgsl'], entryPoint: 'main' },
      });

      this.pipeFxaa = d.createComputePipeline({
        label: 'fxaa_cas',
        layout: 'auto',
        compute: { module: modules['fxaa_cas.wgsl'], entryPoint: 'main' },
      });

      this.pipePresent = d.createRenderPipeline({
        label: 'tonemap_present',
        layout: 'auto',
        vertex: { module: modules['tonemap_present.wgsl'], entryPoint: 'vs_main' },
        fragment: {
          module: modules['tonemap_present.wgsl'],
          entryPoint: 'fs_main',
          targets: [{ format: this.format }],
        },
        primitive: { topology: 'triangle-list' },
      });

      this.state.pipelines = [
        'luma_histogram',
        'luma_reduce',
        'bloom_extract',
        'bloom_blur',
        'volumetric_scatter',
        'fxaa_cas',
        'tonemap_present',
      ];
    }

    _createBuffers() {
      const d = this.device;

      // 256-bin uint32 luminance histogram (1024 bytes)
      this.histBuf = d.createBuffer({
        label: 'luma-histogram',
        size: 256 * 4,
        usage: GPUBufferUsage.STORAGE | GPUBufferUsage.COPY_SRC | GPUBufferUsage.COPY_DST,
      });
      this.histReadBuf = d.createBuffer({
        label: 'luma-histogram-readback',
        size: 256 * 4,
        usage: GPUBufferUsage.MAP_READ | GPUBufferUsage.COPY_DST,
      });

      this.exposureBuf = d.createBuffer({
        label: 'exposure-state',
        size: 16,
        usage: GPUBufferUsage.STORAGE | GPUBufferUsage.COPY_SRC | GPUBufferUsage.COPY_DST,
      });
      d.queue.writeBuffer(this.exposureBuf, 0, new Float32Array([0.5, 1.0, 0, 0]));

      this.exposureReadBuf = d.createBuffer({
        label: 'exposure-readback',
        size: 16,
        usage: GPUBufferUsage.MAP_READ | GPUBufferUsage.COPY_DST,
      });

      this.uHistBuf = d.createBuffer({ size: 16, usage: GPUBufferUsage.UNIFORM | GPUBufferUsage.COPY_DST });
      this.uLumaBuf = d.createBuffer({ size: 32, usage: GPUBufferUsage.UNIFORM | GPUBufferUsage.COPY_DST });
      this.uBloomExtractBuf = d.createBuffer({ size: 16, usage: GPUBufferUsage.UNIFORM | GPUBufferUsage.COPY_DST });
      this.uBlurHBuf = d.createBuffer({ size: 16, usage: GPUBufferUsage.UNIFORM | GPUBufferUsage.COPY_DST });
      this.uBlurVBuf = d.createBuffer({ size: 16, usage: GPUBufferUsage.UNIFORM | GPUBufferUsage.COPY_DST });
      this.uScatterBuf = d.createBuffer({ size: 32, usage: GPUBufferUsage.UNIFORM | GPUBufferUsage.COPY_DST });
      this.uFxaaBuf = d.createBuffer({ size: 16, usage: GPUBufferUsage.UNIFORM | GPUBufferUsage.COPY_DST });
      this.uPresentBuf = d.createBuffer({ size: 32, usage: GPUBufferUsage.UNIFORM | GPUBufferUsage.COPY_DST });

      d.queue.writeBuffer(this.uBloomExtractBuf, 0, new Float32Array([0.72, 0.28, 0.55, 0.0]));
      d.queue.writeBuffer(this.uBlurHBuf, 0, new Float32Array([1.0, 0.0, 1.35, 0.0]));
      d.queue.writeBuffer(this.uBlurVBuf, 0, new Float32Array([0.0, 1.0, 1.35, 0.0]));
      d.queue.writeBuffer(this.uScatterBuf, 0, new Float32Array([0.5, 0.34, 0.62, 0.07, 0.92, 0.55, 0.0, 0.0]));
      // sharpness=0.28, edgeThreshold=0.125, edgeThresholdMin=0.0625, subpixQuality=0.75
      d.queue.writeBuffer(this.uFxaaBuf, 0, new Float32Array([0.28, 0.125, 0.0625, 0.75]));
      // bloom=0.38, scatter=0.14, sharp(unused)=0.0, vignette=0.16, sat=1.08, dither=1/255
      d.queue.writeBuffer(this.uPresentBuf, 0, new Float32Array([0.38, 0.14, 0.0, 0.16, 1.08, 1.0 / 255.0, 0.0, 0.0]));

      if (this.hasTimestamps) {
        this.tsQueryCount = 14;
        this.tsQuerySet = d.createQuerySet({
          label: 'fg-pass-timestamps',
          type: 'timestamp',
          count: this.tsQueryCount,
        });
        this.tsResolveBuf = d.createBuffer({
          size: this.tsQueryCount * 8,
          usage: GPUBufferUsage.QUERY_RESOLVE | GPUBufferUsage.COPY_SRC,
        });
        this.tsReadBuf = d.createBuffer({
          size: this.tsQueryCount * 8,
          usage: GPUBufferUsage.MAP_READ | GPUBufferUsage.COPY_DST,
        });
      }
    }

    _resizeTextures(w, h) {
      w = Math.max(2, w | 0);
      h = Math.max(2, h | 0);
      if (w === this.width && h === this.height && this.sceneTex) return;

      this.width = w;
      this.height = h;
      this.halfW = Math.max(1, (w / 2) | 0);
      this.halfH = Math.max(1, (h / 2) | 0);

      if (this.targetCanvas.width !== w) this.targetCanvas.width = w;
      if (this.targetCanvas.height !== h) this.targetCanvas.height = h;

      for (const t of [this.sceneTex, this.aaTex, this.bloomA, this.bloomB, this.scatterTex, this.outTex]) {
        if (t) t.destroy();
      }
      if (this.outReadBuf) this.outReadBuf.destroy();

      const d = this.device;
      this.sceneTex = d.createTexture({
        label: 'fg-scene-tex',
        size: [w, h],
        format: 'rgba8unorm',
        usage:
          GPUTextureUsage.TEXTURE_BINDING |
          GPUTextureUsage.COPY_DST |
          GPUTextureUsage.RENDER_ATTACHMENT,
      });

      const hdrUsage = GPUTextureUsage.TEXTURE_BINDING | GPUTextureUsage.STORAGE_BINDING;
      this.aaTex = d.createTexture({ label: 'fxaa-cas', size: [w, h], format: 'rgba16float', usage: hdrUsage });
      this.bloomA = d.createTexture({ label: 'bloom-a', size: [this.halfW, this.halfH], format: 'rgba16float', usage: hdrUsage });
      this.bloomB = d.createTexture({ label: 'bloom-b', size: [this.halfW, this.halfH], format: 'rgba16float', usage: hdrUsage });
      this.scatterTex = d.createTexture({ label: 'scatter', size: [this.halfW, this.halfH], format: 'rgba16float', usage: hdrUsage });

      if (this.presentMode === 'offscreen') {
        this.outTex = d.createTexture({
          label: 'wgpu-offscreen-out',
          size: [w, h],
          format: 'rgba8unorm',
          usage: GPUTextureUsage.RENDER_ATTACHMENT | GPUTextureUsage.COPY_SRC,
        });
        this.outView = this.outTex.createView();
        // WebGPU copyTextureToBuffer bytesPerRow must be a multiple of 256.
        this.bytesPerRow = Math.ceil((w * 4) / 256) * 256;
        this.outReadBuf = d.createBuffer({
          label: 'wgpu-out-readback',
          size: this.bytesPerRow * h,
          usage: GPUBufferUsage.COPY_DST | GPUBufferUsage.MAP_READ,
        });
        this._srcPixels = new Uint8Array(w * h * 4);
        this._flippedPixels = new Uint8Array(w * h * 4);
        this._imageData = this.ctx2d.createImageData(w, h);
      }

      this.sceneView = this.sceneTex.createView();
      this.aaView = this.aaTex.createView();
      this.bloomAView = this.bloomA.createView();
      this.bloomBView = this.bloomB.createView();
      this.scatterView = this.scatterTex.createView();

      this._createBindGroups();
    }

    _createBindGroups() {
      const d = this.device;

      this.bgHist = d.createBindGroup({
        layout: this.pipeHist.getBindGroupLayout(0),
        entries: [
          { binding: 0, resource: this.sceneView },
          { binding: 1, resource: { buffer: this.histBuf } },
          { binding: 2, resource: { buffer: this.uHistBuf } },
        ],
      });

      this.bgLuma = d.createBindGroup({
        layout: this.pipeLuma.getBindGroupLayout(0),
        entries: [
          { binding: 0, resource: this.sceneView },
          { binding: 1, resource: { buffer: this.exposureBuf } },
          { binding: 2, resource: { buffer: this.uLumaBuf } },
        ],
      });

      this.bgBloomExtract = d.createBindGroup({
        layout: this.pipeBloomExtract.getBindGroupLayout(0),
        entries: [
          { binding: 0, resource: this.sceneView },
          { binding: 1, resource: this.sampler },
          { binding: 2, resource: this.bloomAView },
          { binding: 3, resource: { buffer: this.exposureBuf } },
          { binding: 4, resource: { buffer: this.uBloomExtractBuf } },
        ],
      });

      this.bgBlurH = d.createBindGroup({
        layout: this.pipeBloomBlur.getBindGroupLayout(0),
        entries: [
          { binding: 0, resource: this.bloomAView },
          { binding: 1, resource: this.sampler },
          { binding: 2, resource: this.bloomBView },
          { binding: 3, resource: { buffer: this.uBlurHBuf } },
        ],
      });

      this.bgBlurV = d.createBindGroup({
        layout: this.pipeBloomBlur.getBindGroupLayout(0),
        entries: [
          { binding: 0, resource: this.bloomBView },
          { binding: 1, resource: this.sampler },
          { binding: 2, resource: this.bloomAView },
          { binding: 3, resource: { buffer: this.uBlurVBuf } },
        ],
      });

      this.bgScatter = d.createBindGroup({
        layout: this.pipeScatter.getBindGroupLayout(0),
        entries: [
          { binding: 0, resource: this.bloomAView },
          { binding: 1, resource: this.sampler },
          { binding: 2, resource: this.scatterView },
          { binding: 3, resource: { buffer: this.uScatterBuf } },
        ],
      });

      this.bgFxaa = d.createBindGroup({
        layout: this.pipeFxaa.getBindGroupLayout(0),
        entries: [
          { binding: 0, resource: this.sceneView },
          { binding: 1, resource: this.sampler },
          { binding: 2, resource: this.aaView },
          { binding: 3, resource: { buffer: this.uFxaaBuf } },
        ],
      });

      this.bgPresent = d.createBindGroup({
        layout: this.pipePresent.getBindGroupLayout(0),
        entries: [
          { binding: 0, resource: this.aaView },
          { binding: 1, resource: this.bloomAView },
          { binding: 2, resource: this.scatterView },
          { binding: 3, resource: this.sampler },
          { binding: 4, resource: { buffer: this.exposureBuf } },
          { binding: 5, resource: { buffer: this.uPresentBuf } },
        ],
      });
    }

    _hasActiveWebGLContext() {
      return !!(window.Module && window.Module.ctx && window.Module.ctx.canvas === this.sourceCanvas);
    }

    start() {
      if (!this.state.ready || this.running) return;
      this.running = true;
      this.lastTime = performance.now();
      const tick = (now) => {
        if (!this.running) return;
        const dt = Math.min(0.1, Math.max(0.001, (now - this.lastTime) * 0.001));
        this.lastTime = now;
        try {
          this.renderFrame(dt);
        } catch (err) {
          this.state.errors.push(String(err));
          this.onLog('webgpu-err', String(err));
        }
        this.rafId = requestAnimationFrame(tick);
      };
      this.rafId = requestAnimationFrame(tick);
    }

    stop() {
      this.running = false;
      if (this.rafId) cancelAnimationFrame(this.rafId);
    }

    renderFrame(dt) {
      if (!this._hasActiveWebGLContext()) return;
      if (this.presentMode === 'offscreen' && this._outMapping) return;

      const srcW = this.sourceCanvas.width | 0;
      const srcH = this.sourceCanvas.height | 0;
      if (srcW < 2 || srcH < 2) return;

      this._resizeTextures(srcW, srcH);
      const d = this.device;

      if (this.presentMode === 'swapchain') {
        try {
          d.queue.copyExternalImageToTexture(
            { source: this.sourceCanvas, flipY: false },
            { texture: this.sceneTex },
            [srcW, srcH]
          );
        } catch (_) {
          return;
        }
      } else {
        const gl = window.Module.ctx;
        if (!gl || (gl.isContextLost && gl.isContextLost())) return;
        gl.readPixels(0, 0, srcW, srcH, gl.RGBA, gl.UNSIGNED_BYTE, this._srcPixels);
        const rowBytes = srcW * 4;
        for (let y = 0; y < srcH; y++) {
          const srcOff = (srcH - 1 - y) * rowBytes;
          this._flippedPixels.set(this._srcPixels.subarray(srcOff, srcOff + rowBytes), y * rowBytes);
        }
        d.queue.writeTexture(
          { texture: this.sceneTex },
          this._flippedPixels,
          { bytesPerRow: rowBytes, rowsPerImage: srcH },
          [srcW, srcH]
        );
      }

      // Histogram uniform: log2 range [-8, +2] -> span 10
      const hab = new ArrayBuffer(16);
      const hu32 = new Uint32Array(hab);
      const hf32 = new Float32Array(hab);
      hu32[0] = srcW;
      hu32[1] = srcH;
      hf32[2] = -8.0;
      hf32[3] = 1.0 / 10.0;
      d.queue.writeBuffer(this.uHistBuf, 0, hab);

      const ab = new ArrayBuffer(32);
      const u32 = new Uint32Array(ab);
      const f32 = new Float32Array(ab);
      u32[0] = srcW;
      u32[1] = srcH;
      f32[2] = dt;
      f32[3] = 0.28;
      f32[4] = 0.55;
      f32[5] = 1.85;
      f32[6] = 2.0;
      f32[7] = 1.4;
      d.queue.writeBuffer(this.uLumaBuf, 0, ab);

      const enc = d.createCommandEncoder({ label: 'fg-webgpu-frame' });
      const wgHistX = Math.ceil(Math.ceil(srcW / 2) / 16);
      const wgHistY = Math.ceil(Math.ceil(srcH / 2) / 16);
      const wgFullX = Math.ceil(srcW / 16);
      const wgFullY = Math.ceil(srcH / 16);
      const wgHalfX = Math.ceil(this.halfW / 16);
      const wgHalfY = Math.ceil(this.halfH / 16);

      const ts = (beginIdx, endIdx) =>
        this.hasTimestamps
          ? { querySet: this.tsQuerySet, beginningOfPassWriteIndex: beginIdx, endOfPassWriteIndex: endIdx }
          : undefined;

      // Clear histogram buffer on GPU before atomic accumulation
      enc.clearBuffer(this.histBuf);

      // Pass 1: 256-bin atomic luminance histogram
      {
        const p = enc.beginComputePass({ label: 'pass-histogram', timestampWrites: ts(0, 1) });
        p.setPipeline(this.pipeHist);
        p.setBindGroup(0, this.bgHist);
        p.dispatchWorkgroups(wgHistX, wgHistY, 1);
        p.end();
      }

      // Pass 2: Shared-memory luminance reduction + eye adaptation
      {
        const p = enc.beginComputePass({ label: 'pass-luma', timestampWrites: ts(2, 3) });
        p.setPipeline(this.pipeLuma);
        p.setBindGroup(0, this.bgLuma);
        p.dispatchWorkgroups(1, 1, 1);
        p.end();
      }

      // Pass 3: HDR bright-pass extraction
      {
        const p = enc.beginComputePass({ label: 'pass-bloom-extract', timestampWrites: ts(4, 5) });
        p.setPipeline(this.pipeBloomExtract);
        p.setBindGroup(0, this.bgBloomExtract);
        p.dispatchWorkgroups(wgHalfX, wgHalfY, 1);
        p.end();
      }

      // Pass 4: Separable Gaussian bloom (H + V)
      {
        const p = enc.beginComputePass({ label: 'pass-bloom-blur', timestampWrites: ts(6, 7) });
        p.setPipeline(this.pipeBloomBlur);
        p.setBindGroup(0, this.bgBlurH);
        p.dispatchWorkgroups(wgHalfX, wgHalfY, 1);
        p.setBindGroup(0, this.bgBlurV);
        p.dispatchWorkgroups(wgHalfX, wgHalfY, 1);
        p.end();
      }

      // Pass 5: Volumetric atmospheric scattering
      {
        const p = enc.beginComputePass({ label: 'pass-scatter', timestampWrites: ts(8, 9) });
        p.setPipeline(this.pipeScatter);
        p.setBindGroup(0, this.bgScatter);
        p.dispatchWorkgroups(wgHalfX, wgHalfY, 1);
        p.end();
      }

      // Pass 6: Full-res compute FXAA + Contrast Adaptive Sharpening
      {
        const p = enc.beginComputePass({ label: 'pass-fxaa-cas', timestampWrites: ts(10, 11) });
        p.setPipeline(this.pipeFxaa);
        p.setBindGroup(0, this.bgFxaa);
        p.dispatchWorkgroups(wgFullX, wgFullY, 1);
        p.end();
      }

      // Pass 7: Final ACES Filmic + Vignette + Anti-Banding Dither Render Pass
      {
        const targetView = this.presentMode === 'swapchain'
          ? this.ctx.getCurrentTexture().createView()
          : this.outView;
        const rp = enc.beginRenderPass({
          label: 'pass-present',
          colorAttachments: [
            {
              view: targetView,
              loadOp: 'clear',
              storeOp: 'store',
              clearValue: { r: 0.0, g: 0.0, b: 0.0, a: 1.0 },
            },
          ],
          timestampWrites: ts(12, 13),
        });
        rp.setPipeline(this.pipePresent);
        rp.setBindGroup(0, this.bgPresent);
        rp.draw(3, 1, 0, 0);
        rp.end();
      }

      const doOutRead = this.presentMode === 'offscreen';
      if (doOutRead) {
        enc.copyTextureToBuffer(
          { texture: this.outTex },
          { buffer: this.outReadBuf, bytesPerRow: this.bytesPerRow, rowsPerImage: srcH },
          [srcW, srcH]
        );
      }

      const doExpRead = !this._expMapping && (this.frames % 5 === 0);
      if (doExpRead) {
        enc.copyBufferToBuffer(this.exposureBuf, 0, this.exposureReadBuf, 0, 16);
      }

      const doHistRead = !this._histMapping && (this.frames % 10 === 0);
      if (doHistRead) {
        enc.copyBufferToBuffer(this.histBuf, 0, this.histReadBuf, 0, 256 * 4);
      }

      const doTsRead = this.hasTimestamps && !this._tsMapping && (this.frames % 5 === 0);
      if (doTsRead) {
        enc.resolveQuerySet(this.tsQuerySet, 0, this.tsQueryCount, this.tsResolveBuf, 0);
        enc.copyBufferToBuffer(this.tsResolveBuf, 0, this.tsReadBuf, 0, this.tsQueryCount * 8);
      }

      d.queue.submit([enc.finish()]);
      this.frames++;
      this.state.frames = this.frames;

      if (doOutRead) {
        this._outMapping = true;
        const w = srcW;
        const h = srcH;
        const bpr = this.bytesPerRow;
        this.outReadBuf.mapAsync(GPUMapMode.READ).then(() => {
          const mapped = new Uint8Array(this.outReadBuf.getMappedRange());
          const dst = this._imageData.data;
          const rowBytes = w * 4;
          for (let y = 0; y < h; y++) {
            const off = y * bpr;
            dst.set(mapped.subarray(off, off + rowBytes), y * rowBytes);
          }
          const midOff = ((h >> 1) * w + (w >> 1)) * 4;
          this.state.samplePixel = [dst[midOff], dst[midOff + 1], dst[midOff + 2], dst[midOff + 3]];
          this.outReadBuf.unmap();
          this._outMapping = false;
          this.ctx2d.putImageData(this._imageData, 0, 0);
        }).catch(() => { this._outMapping = false; });
      }

      if (doExpRead) {
        this._expMapping = true;
        this.exposureReadBuf.mapAsync(GPUMapMode.READ).then(() => {
          const data = new Float32Array(this.exposureReadBuf.getMappedRange().slice(0));
          this.exposureReadBuf.unmap();
          this._expMapping = false;
          this.state.avgLuma = Number(data[0].toFixed(4));
          this.state.exposure = Number(data[1].toFixed(4));
        }).catch(() => { this._expMapping = false; });
      }

      if (doHistRead) {
        this._histMapping = true;
        this.histReadBuf.mapAsync(GPUMapMode.READ).then(() => {
          const bins = new Uint32Array(this.histReadBuf.getMappedRange().slice(0));
          this.histReadBuf.unmap();
          this._histMapping = false;
          let peakBin = 0;
          let peakCount = 0;
          let total = 0;
          for (let i = 0; i < 256; i++) {
            const c = bins[i];
            total += c;
            if (c > peakCount) {
              peakCount = c;
              peakBin = i;
            }
          }
          this.state.histogram = { peakBin, peakCount, totalSamples: total };
        }).catch(() => { this._histMapping = false; });
      }

      if (doTsRead) {
        this._tsMapping = true;
        this.tsReadBuf.mapAsync(GPUMapMode.READ).then(() => {
          const q = new BigInt64Array(this.tsReadBuf.getMappedRange().slice(0));
          this.tsReadBuf.unmap();
          this._tsMapping = false;
          const ms = (a, b) => Math.max(0, Number(q[b] - q[a]) / 1e6);
          const histogram = ms(0, 1);
          const luma = ms(2, 3);
          const bloomExtract = ms(4, 5);
          const bloomBlur = ms(6, 7);
          const scatter = ms(8, 9);
          const fxaa = ms(10, 11);
          const present = ms(12, 13);
          this.state.gpuPassMs = {
            histogram: Number(histogram.toFixed(3)),
            luma: Number(luma.toFixed(3)),
            bloomExtract: Number(bloomExtract.toFixed(3)),
            bloomBlur: Number(bloomBlur.toFixed(3)),
            scatter: Number(scatter.toFixed(3)),
            fxaa: Number(fxaa.toFixed(3)),
            present: Number(present.toFixed(3)),
          };
          this.state.gpuTotalMs = Number((histogram + luma + bloomExtract + bloomBlur + scatter + fxaa + present).toFixed(3));
        }).catch(() => { this._tsMapping = false; });
      }
    }
  }

  window.FlightGearWebGPUPipeline = FlightGearWebGPUPipeline;
})();
