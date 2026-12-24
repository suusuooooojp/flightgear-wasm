// Pass 7: Final WebGPU Render Pass
// Combines FXAA+CAS sharpened scene, separable compute HDR bloom, volumetric
// atmospheric scattering, GPU-resident adaptive exposure, ACES Filmic tone mapping,
// optical vignette, and subtle anti-banding dither directly to the WebGPU swapchain.

struct ExposureState {
  avgLuma: f32,
  exposure: f32,
  frameCount: u32,
  sumBits: u32,
};

struct PresentParams {
  bloomStrength: f32,
  scatterStrength: f32,
  sharpness: f32,
  vignetteStrength: f32,
  saturation: f32,
  ditherStrength: f32,
  pad1: f32,
  pad2: f32,
};

@group(0) @binding(0) var uSceneTex: texture_2d<f32>;
@group(0) @binding(1) var uBloomTex: texture_2d<f32>;
@group(0) @binding(2) var uScatterTex: texture_2d<f32>;
@group(0) @binding(3) var uSampler: sampler;
@group(0) @binding(4) var<storage, read> uExposure: ExposureState;
@group(0) @binding(5) var<uniform> uParams: PresentParams;

struct VsOut {
  @builtin(position) pos: vec4<f32>,
  @location(0) uv: vec2<f32>,
};

// Fullscreen triangle generated purely from vertex_index (no vertex buffer needed).
@vertex
fn vs_main(@builtin(vertex_index) vid: u32) -> VsOut {
  var positions = array<vec2<f32>, 3>(
    vec2<f32>(-1.0, -1.0),
    vec2<f32>( 3.0, -1.0),
    vec2<f32>(-1.0,  3.0)
  );
  let p = positions[vid];
  var out: VsOut;
  out.pos = vec4<f32>(p, 0.0, 1.0);
  // WebGPU texture coordinates have origin at top-left.
  out.uv = vec2<f32>(p.x * 0.5 + 0.5, 0.5 - p.y * 0.5);
  return out;
}

fn srgbToLinear(c: vec3<f32>) -> vec3<f32> {
  return pow(max(c, vec3<f32>(0.0)), vec3<f32>(2.2));
}

fn linearToSrgb(c: vec3<f32>) -> vec3<f32> {
  return pow(max(c, vec3<f32>(0.0)), vec3<f32>(1.0 / 2.2));
}

// ACES Filmic Tone Mapping (Narkowicz 2015 fit)
fn acesFilmic(x: vec3<f32>) -> vec3<f32> {
  let a = 2.51;
  let b = 0.03;
  let c = 2.43;
  let d = 0.59;
  let e = 0.14;
  return clamp((x * (a * x + b)) / (x * (c * x + d) + e), vec3<f32>(0.0), vec3<f32>(1.0));
}

// Fast interleaved gradient noise for 8-bit sky gradient anti-banding
fn ign(p: vec2<f32>) -> f32 {
  return fract(52.9829189 * fract(dot(p, vec2<f32>(0.06711056, 0.00583715))));
}

@fragment
fn fs_main(in: VsOut) -> @location(0) vec4<f32> {
  // uSceneTex is already anti-aliased and CAS-sharpened by the fxaa_cas.wgsl compute pass.
  let scene = textureSample(uSceneTex, uSampler, in.uv).rgb;
  var hdr = srgbToLinear(scene);
  let bloom = textureSample(uBloomTex, uSampler, in.uv).rgb;
  let scatter = textureSample(uScatterTex, uSampler, in.uv).rgb;

  // Apply GPU-adapted exposure subtly around 1.0 so FlightGear's sky/terrain stays balanced.
  let expGain = mix(1.0, clamp(uExposure.exposure, 0.65, 1.85), 0.35);
  hdr = (hdr + bloom * uParams.bloomStrength + scatter * uParams.scatterStrength) * expGain;

  var mapped = acesFilmic(hdr);

  // Subtle saturation boost for sky/runway contrast
  let luma = dot(mapped, vec3<f32>(0.2126, 0.7152, 0.0722));
  mapped = clamp(mix(vec3<f32>(luma), mapped, uParams.saturation), vec3<f32>(0.0), vec3<f32>(1.0));

  // Optical vignette
  let d = (in.uv - vec2<f32>(0.5)) * vec2<f32>(1.0, 0.85);
  let vig = 1.0 - smoothstep(0.35, 0.95, length(d)) * uParams.vignetteStrength;
  mapped = mapped * vig;

  // Anti-banding dither (imperceptible at +/- 0.5/255)
  let dither = (ign(in.pos.xy) - 0.5) * uParams.ditherStrength;
  let outRgb = clamp(linearToSrgb(mapped) + vec3<f32>(dither), vec3<f32>(0.0), vec3<f32>(1.0));

  return vec4<f32>(outRgb, 1.0);
}
