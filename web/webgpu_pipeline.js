/**
 * FlightGear WASM — WebGPU 7-Pass Compute + HDR Post-Processing Pipeline (M21)
 *
 * Maximizes native WebGPU capabilities (WGSL compute, shared-memory atomics,
 * rgba16float storage textures, exact IEC 61966-2-1 sRGB transfer, timestamp-query
 * profiling, zero per-frame GC allocation, live presets & A/B split compare):
 *   1. luma_histogram.wgsl     — @compute @workgroup_size(16,16) 256-bin atomic<u32> shared-memory luminance histogram + p10/p50/p95 percentiles
 *   2. luma_reduce.wgsl        — @compute @workgroup_size(16,16) shared-memory parallel luminance reduction + temporal eye adaptation
 *   3. bloom_extract.wgsl      — @compute @workgroup_size(16,16) half-res soft-knee HDR bright-pass -> rgba16float storage texture
 *   4. bloom_blur.wgsl (H + V) — @compute @workgroup_size(16,16) 13-tap separable Gaussian bloom blur
 *   5. volumetric_scatter.wgsl — @compute @workgroup_size(16,16) radial atmospheric light-shafts (god-rays)
 *   6. fxaa_cas.wgsl           — @compute @workgroup_size(16,16) full-res FXAA 3.11 edge anti-aliasing + Contrast Adaptive Sharpening
 *   7. tonemap_present.wgsl    — @vertex/@fragment fullscreen triangle: exact sRGB, ACES Filmic, EV bias, color grade, vignette, A/B split, IGN dither
 *
 * Presentation modes:
 *   - 'swapchain' (default on hardware GPUs): zero-copy copyExternalImageToTexture -> WebGPU canvas swapchain
 *   - 'offscreen' (auto on SwiftShader/headless, or ?wgpu_present=offscreen): writeTexture -> 7 WGSL passes -> mapAsync -> 2D canvas blit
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

  const PRESETS = {
    natural: {
      // Calibrated directly against real upstream FlightGear 2024.1.8 noon capture:
      // meanLuma~133.7, saturation~15.6%, 0% clipped white, zero vignette/bloom blowout, crisp FXAA+CAS.
      bloomThreshold: 0.96, bloomKnee: 0.08, bloomIntensity: 0.0, bloomStrength: 0.0,
      scatterSunX: 0.5, scatterSunY: 0.30, scatterDensity: 0.0, scatterWeight: 0.0,
      scatterDecay: 0.88, scatterExposure: 0.0, scatterStrength: 0.0,
      sharpness: 0.24, edgeThreshold: 0.10, subpixQuality: 0.82,
      exposureBias: 0.0, vignetteStrength: 0.0, saturation: 1.0, warmth: 0.0,
      ditherStrength: 1.0 / 255.0,
    },
    crisp: {
      bloomThreshold: 0.78, bloomKnee: 0.22, bloomIntensity: 0.42, bloomStrength: 0.28,
      scatterSunX: 0.5, scatterSunY: 0.28, scatterDensity: 0.55, scatterWeight: 0.05,
      scatterDecay: 0.91, scatterExposure: 0.48, scatterStrength: 0.10,
      sharpness: 0.46, edgeThreshold: 0.10, subpixQuality: 0.85,
      exposureBias: 0.08, vignetteStrength: 0.10, saturation: 1.16, warmth: -0.04,
      ditherStrength: 1.0 / 255.0,
    },
    'golden-hour': {
      bloomThreshold: 0.60, bloomKnee: 0.34, bloomIntensity: 0.78, bloomStrength: 0.55,
      scatterSunX: 0.58, scatterSunY: 0.40, scatterDensity: 0.78, scatterWeight: 0.09,
      scatterDecay: 0.94, scatterExposure: 0.72, scatterStrength: 0.24,
      sharpness: 0.26, edgeThreshold: 0.125, subpixQuality: 0.78,
      exposureBias: 0.04, vignetteStrength: 0.22, saturation: 1.20, warmth: 0.16,
      ditherStrength: 1.0 / 255.0,
    },
    'night-ifr': {
      bloomThreshold: 0.42, bloomKnee: 0.36, bloomIntensity: 0.95, bloomStrength: 0.68,
      scatterSunX: 0.5, scatterSunY: 0.46, scatterDensity: 0.50, scatterWeight: 0.06,
      scatterDecay: 0.90, scatterExposure: 0.45, scatterStrength: 0.12,
      sharpness: 0.38, edgeThreshold: 0.10, subpixQuality: 0.80,
      exposureBias: 0.28, vignetteStrength: 0.26, saturation: 1.05, warmth: -0.08,
      ditherStrength: 1.5 / 255.0,
    },
  };

  class FlightGearWebGPUPipeline {
    constructor(opts) {
      this.sourceCanvas = opts.sourceCanvas;
      this.targetCanvas = opts.targetCanvas;
      this.presentPref = (opts.presentMode || 'auto').toLowerCase();
      this.onStatus = opts.onStatus || (() => {});
      this.onLog = opts.onLog || ((t, m) => console.log(`[${t}] ${m}`));
      this.onLost = opts.onLost || (() => {});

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
      this.lastHudUpdate = 0;
      this.frames = 0;
      this._fpsFrames = 0;
      this._fpsLastTs = performance.now();
      this._emaGpuMs = 0;

      this._expMapping = false;
      this._histMapping = false;
      this._tsMapping = false;
      this._outMapping = false;

      this.presetName = 'natural';
      this.params = Object.assign({ splitPos: 0.0 }, PRESETS.natural);
      this._paramsDirty = true;

      // Pre-allocated uniform scratch buffers (zero per-frame GC allocation)
      this._histAB = new ArrayBuffer(16);
      this._histU32 = new Uint32Array(this._histAB);
      this._histF32 = new Float32Array(this._histAB);
      this._lumaAB = new ArrayBuffer(32);
      this._lumaU32 = new Uint32Array(this._lumaAB);
      this._lumaF32 = new Float32Array(this._lumaAB);
      this._bloomF32 = new Float32Array(4);
      this._scatterF32 = new Float32Array(8);
      this._fxaaF32 = new Float32Array(4);
      this._presentF32 = new Float32Array(8);

      this.state = {
        supported: !!navigator.gpu,
        ready: false,
        mode: 'webgpu',
        presentMode: null,
        preset: this.presetName,
        splitPos: 0.0,
        adapterInfo: null,
        features: [],
        preferredFormat: null,
        shaderModules: [],
        pipelines: [],
        frames: 0,
        fps: 0,
        avgLuma: 0,
        exposure: 1.0,
        histogram: { peakBin: 0, peakCount: 0, totalSamples: 0, p10: 0, p50: 0, p95: 0 },
        gpuTotalMs: 0,
        gpuTotalAvgMs: 0,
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

    setPreset(name) {
      const p = PRESETS[name];
      if (!p) return false;
      this.presetName = name;
      this.state.preset = name;
      Object.assign(this.params, p);
      this._paramsDirty = true;
      return true;
    }

    setParams(partial) {
      if (!partial || typeof partial !== 'object') return;
      Object.assign(this.params, partial);
      if (typeof partial.splitPos === 'number') {
        this.state.splitPos = Math.max(0, Math.min(1, partial.splitPos));
        this.params.splitPos = this.state.splitPos;
      }
      this._paramsDirty = true;
    }

    setSplit(pos) {
      this.setParams({ splitPos: Math.max(0, Math.min(1, Number(pos) || 0)) });
    }

    _flushUniformParams() {
      if (!this.device || !this._paramsDirty) return;
      const d = this.device;
      const p = this.params;

      this._bloomF32[0] = p.bloomThreshold;
      this._bloomF32[1] = p.bloomKnee;
      this._bloomF32[2] = p.bloomIntensity;
      this._bloomF32[3] = 0.0;
      d.queue.writeBuffer(this.uBloomExtractBuf, 0, this._bloomF32);

      this._scatterF32[0] = p.scatterSunX;
      this._scatterF32[1] = p.scatterSunY;
      this._scatterF32[2] = p.scatterDensity;
      this._scatterF32[3] = p.scatterWeight;
      this._scatterF32[4] = p.scatterDecay;
      this._scatterF32[5] = p.scatterExposure;
      this._scatterF32[6] = 0.0;
      this._scatterF32[7] = 0.0;
      d.queue.writeBuffer(this.uScatterBuf, 0, this._scatterF32);

      this._fxaaF32[0] = p.sharpness;
      this._fxaaF32[1] = p.edgeThreshold;
      this._fxaaF32[2] = 0.0625;
      this._fxaaF32[3] = p.subpixQuality;
      d.queue.writeBuffer(this.uFxaaBuf, 0, this._fxaaF32);

      this._presentF32[0] = p.bloomStrength;
      this._presentF32[1] = p.scatterStrength;
      this._presentF32[2] = p.exposureBias;
      this._presentF32[3] = p.vignetteStrength;
      this._presentF32[4] = p.saturation;
      this._presentF32[5] = p.ditherStrength;
      this._presentF32[6] = p.splitPos;
      this._presentF32[7] = p.warmth;
      d.queue.writeBuffer(this.uPresentBuf, 0, this._presentF32);

      this._paramsDirty = false;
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

        // Default to 'offscreen' for 'auto': copyExternalImageToTexture ('swapchain')
        // can lose the WebGPU device or leave an opaque black overlay on real GPUs
        // and headless drivers. Users can still opt in with ?wgpu_present=swapchain.
        if (this.presentPref === 'swapchain') {
          this.presentMode = 'swapchain';
        } else {
          this.presentMode = 'offscreen';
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
          this._fallbackToWebGL2(`uncapturederror: ${msg}`);
        });
        this.device.lost.then((lostInfo) => {
          const msg = `device lost: ${lostInfo.reason} ${lostInfo.message}`;
          this._fallbackToWebGL2(msg);
          this.onLost(lostInfo);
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
        this._paramsDirty = true;
        this._flushUniformParams();
        this._resizeTextures(this.sourceCanvas.width || 960, this.sourceCanvas.height || 480);

        this.state.ready = true;
        const label = info.architecture || info.vendor || 'GPU';
        this.onStatus('ok', `WebGPU: OK (${label} · 7p)`);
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

      d.queue.writeBuffer(this.uBlurHBuf, 0, new Float32Array([1.0, 0.0, 1.35, 0.0]));
      d.queue.writeBuffer(this.uBlurVBuf, 0, new Float32Array([0.0, 1.0, 1.35, 0.0]));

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
          { binding: 1, resource: this.sceneView },
          { binding: 2, resource: this.bloomAView },
          { binding: 3, resource: this.scatterView },
          { binding: 4, resource: this.sampler },
          { binding: 5, resource: { buffer: this.exposureBuf } },
          { binding: 6, resource: { buffer: this.uPresentBuf } },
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
      this._fpsLastTs = this.lastTime;
      const tick = (now) => {
        if (!this.running) return;
        const dt = Math.min(0.1, Math.max(0.001, (now - this.lastTime) * 0.001));
        this.lastTime = now;
        try {
          this.renderFrame(dt, now);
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

    _fallbackToWebGL2(reason) {
      if (this._fellBack) return;
      this._fellBack = true;
      this.state.errors.push(reason);
      this.state.ready = false;
      this.stop();
      if (this.targetCanvas) this.targetCanvas.style.display = 'none';
      this.onStatus('warn', 'WebGPU: fallback (WebGL2)');
      this.onLog('webgpu-err', `${reason} -> falling back to WebGL2 canvas`);
    }

    renderFrame(dt, now = performance.now()) {
      if (this._fellBack || !this._hasActiveWebGLContext()) return;
      if (this.presentMode === 'offscreen' && this._outMapping) return;

      const rawW = this.sourceCanvas.width | 0;
      const rawH = this.sourceCanvas.height | 0;
      if (rawW < 2 || rawH < 2) return;
      // OSG renders into the 960x480 area defined by defaults.xml; cropping
      // avoids copying the unused black margin when Emscripten enlarges the canvas.
      const srcW = Math.min(rawW, 960);
      const srcH = Math.min(rawH, 480);

      this._resizeTextures(srcW, srcH);
      this._flushUniformParams();
      const d = this.device;

      if (this.presentMode === 'swapchain') {
        try {
          d.queue.copyExternalImageToTexture(
            { source: this.sourceCanvas, origin: { x: 0, y: 0 }, flipY: false },
            { texture: this.sceneTex },
            [srcW, srcH]
          );
        } catch (err) {
          this._fallbackToWebGL2(`copyExternalImageToTexture failed: ${err}`);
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

      // Reusable histogram & luminance uniform buffers (zero allocation)
      this._histU32[0] = srcW;
      this._histU32[1] = srcH;
      this._histF32[2] = -8.0;
      this._histF32[3] = 1.0 / 10.0;
      d.queue.writeBuffer(this.uHistBuf, 0, this._histAB);

      this._lumaU32[0] = srcW;
      this._lumaU32[1] = srcH;
      this._lumaF32[2] = dt;
      this._lumaF32[3] = 0.28;
      this._lumaF32[4] = 0.55;
      this._lumaF32[5] = 1.85;
      this._lumaF32[6] = 2.0;
      this._lumaF32[7] = 1.4;
      d.queue.writeBuffer(this.uLumaBuf, 0, this._lumaAB);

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

      enc.clearBuffer(this.histBuf);

      {
        const p = enc.beginComputePass({ label: 'pass-histogram', timestampWrites: ts(0, 1) });
        p.setPipeline(this.pipeHist);
        p.setBindGroup(0, this.bgHist);
        p.dispatchWorkgroups(wgHistX, wgHistY, 1);
        p.end();
      }
      {
        const p = enc.beginComputePass({ label: 'pass-luma', timestampWrites: ts(2, 3) });
        p.setPipeline(this.pipeLuma);
        p.setBindGroup(0, this.bgLuma);
        p.dispatchWorkgroups(1, 1, 1);
        p.end();
      }
      {
        const p = enc.beginComputePass({ label: 'pass-bloom-extract', timestampWrites: ts(4, 5) });
        p.setPipeline(this.pipeBloomExtract);
        p.setBindGroup(0, this.bgBloomExtract);
        p.dispatchWorkgroups(wgHalfX, wgHalfY, 1);
        p.end();
      }
      {
        const p = enc.beginComputePass({ label: 'pass-bloom-blur', timestampWrites: ts(6, 7) });
        p.setPipeline(this.pipeBloomBlur);
        p.setBindGroup(0, this.bgBlurH);
        p.dispatchWorkgroups(wgHalfX, wgHalfY, 1);
        p.setBindGroup(0, this.bgBlurV);
        p.dispatchWorkgroups(wgHalfX, wgHalfY, 1);
        p.end();
      }
      {
        const p = enc.beginComputePass({ label: 'pass-scatter', timestampWrites: ts(8, 9) });
        p.setPipeline(this.pipeScatter);
        p.setBindGroup(0, this.bgScatter);
        p.dispatchWorkgroups(wgHalfX, wgHalfY, 1);
        p.end();
      }
      {
        const p = enc.beginComputePass({ label: 'pass-fxaa-cas', timestampWrites: ts(10, 11) });
        p.setPipeline(this.pipeFxaa);
        p.setBindGroup(0, this.bgFxaa);
        p.dispatchWorkgroups(wgFullX, wgFullY, 1);
        p.end();
      }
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
      this._fpsFrames++;
      this.state.frames = this.frames;
      if (this.frames === 1 && !this._fellBack && this.targetCanvas) {
        this.targetCanvas.style.display = 'block';
      }

      if (now - this._fpsLastTs >= 1000) {
        this.state.fps = Number(((this._fpsFrames * 1000) / (now - this._fpsLastTs)).toFixed(1));
        this._fpsFrames = 0;
        this._fpsLastTs = now;
        const label = (this.state.adapterInfo && (this.state.adapterInfo.architecture || this.state.adapterInfo.vendor)) || 'GPU';
        this.onStatus('ok', `WebGPU: ${label} · 7p · ${this.state.fps} fps`);
      }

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
          let acc = 0, p10 = 0, p50 = 0, p95 = 0;
          const t10 = total * 0.10, t50 = total * 0.50, t95 = total * 0.95;
          for (let i = 0; i < 256; i++) {
            acc += bins[i];
            if (!p10 && acc >= t10) p10 = i;
            if (!p50 && acc >= t50) p50 = i;
            if (!p95 && acc >= t95) p95 = i;
          }
          this.state.histogram = { peakBin, peakCount, totalSamples: total, p10, p50, p95 };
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
          const total = histogram + luma + bloomExtract + bloomBlur + scatter + fxaa + present;
          this._emaGpuMs = this._emaGpuMs > 0 ? this._emaGpuMs * 0.8 + total * 0.2 : total;
          this.state.gpuPassMs = {
            histogram: Number(histogram.toFixed(3)),
            luma: Number(luma.toFixed(3)),
            bloomExtract: Number(bloomExtract.toFixed(3)),
            bloomBlur: Number(bloomBlur.toFixed(3)),
            scatter: Number(scatter.toFixed(3)),
            fxaa: Number(fxaa.toFixed(3)),
            present: Number(present.toFixed(3)),
          };
          this.state.gpuTotalMs = Number(total.toFixed(3));
          this.state.gpuTotalAvgMs = Number(this._emaGpuMs.toFixed(3));
        }).catch(() => { this._tsMapping = false; });
      }
    }
  }

  FlightGearWebGPUPipeline.PRESETS = PRESETS;
  window.FlightGearWebGPUPipeline = FlightGearWebGPUPipeline;
})();
