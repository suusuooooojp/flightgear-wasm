// Pass 7: Final WebGPU Render Pass
// Combines FXAA+CAS sharpened scene, separable compute HDR bloom, volumetric
// atmospheric scattering, GPU-resident adaptive exposure, exact IEC 61966-2-1 sRGB
// transfer, ACES Filmic tone mapping, subtle highlight/shadow color grade, optical
// vignette, optional A/B split-screen comparison, and anti-banding IGN dither.

struct ExposureState {
  avgLuma: f32,
  exposure: f32,
  frameCount: u32,
  sumBits: u32,
};

struct PresentParams {
  bloomStrength: f32,
  scatterStrength: f32,
  exposureBias: f32,     // EV stops (-2.0 .. +2.0)
  vignetteStrength: f32,
  saturation: f32,
  ditherStrength: f32,
  splitPos: f32,         // 0.0 = full WebGPU, 0.5 = A/B compare (left raw, right WebGPU)
  warmth: f32,           // -0.2 cool .. +0.2 warm
};

@group(0) @binding(0) var uSceneTex: texture_2d<f32>;     // FXAA+CAS sharpened scene
@group(0) @binding(1) var uRawTex: texture_2d<f32>;       // Unprocessed source frame (for A/B split)
@group(0) @binding(2) var uBloomTex: texture_2d<f32>;
@group(0) @binding(3) var uScatterTex: texture_2d<f32>;
@group(0) @binding(4) var uSampler: sampler;
@group(0) @binding(5) var<storage, read> uExposure: ExposureState;
@group(0) @binding(6) var<uniform> uParams: PresentParams;

struct VsOut {
  @builtin(position) pos: vec4<f32>,
  @location(0) uv: vec2<f32>,
};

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
  out.uv = vec2<f32>(p.x * 0.5 + 0.5, 0.5 - p.y * 0.5);
  return out;
}

// Exact IEC 61966-2-1 sRGB <-> Linear transfer functions
fn srgbToLinear(c: vec3<f32>) -> vec3<f32> {
  let x = max(c, vec3<f32>(0.0));
  let lo = x / 12.92;
  let hi = pow((x + vec3<f32>(0.055)) / 1.055, vec3<f32>(2.4));
  return select(hi, lo, x <= vec3<f32>(0.04045));
}

fn linearToSrgb(c: vec3<f32>) -> vec3<f32> {
  let x = max(c, vec3<f32>(0.0));
  let lo = x * 12.92;
  let hi = 1.055 * pow(x, vec3<f32>(1.0 / 2.4)) - vec3<f32>(0.055);
  return select(hi, lo, x <= vec3<f32>(0.0031308));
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
  // Sample all textures in uniform control flow before any UV-dependent branching (WGSL spec).
  let scene = textureSample(uSceneTex, uSampler, in.uv).rgb;
  let raw = textureSample(uRawTex, uSampler, in.uv).rgb;
  let bloom = textureSample(uBloomTex, uSampler, in.uv).rgb;
  let scatter = textureSample(uScatterTex, uSampler, in.uv).rgb;

  // Optional A/B split-screen comparison against raw WebGL2 input
  if (uParams.splitPos > 0.001) {
    let dist = abs(in.uv.x - uParams.splitPos);
    if (dist < 0.0015) {
      return vec4<f32>(0.25, 0.85, 0.45, 1.0); // crisp green divider
    }
    if (in.uv.x < uParams.splitPos) {
      return vec4<f32>(raw, 1.0);
    }
  }

  var hdr = srgbToLinear(scene);

  // Combine GPU-adapted exposure subtly with user EV bias (keeps daylight sky bright blue)
  let evScale = exp2(clamp(uParams.exposureBias, -2.0, 2.0));
  let expGain = mix(1.0, clamp(uExposure.exposure, 0.85, 1.25), 0.12) * evScale;
  hdr = (hdr + bloom * uParams.bloomStrength + scatter * uParams.scatterStrength) * expGain;

  // Soft-shoulder ACES Filmic normalized to white point so sky highlights stay crisp
  // instead of compressing pure white (1.0) down to ~0.80 grey.
  let whitePoint = acesFilmic(vec3<f32>(1.15));
  var mapped = clamp(acesFilmic(hdr) / max(whitePoint, vec3<f32>(0.001)), vec3<f32>(0.0), vec3<f32>(1.0));
  // Preserve original sky hue/brightness in bright sunlit areas (upstream FlightGear fidelity)
  mapped = mix(clamp(hdr, vec3<f32>(0.0), vec3<f32>(1.0)), mapped, 0.45);

  // Subtle warm/cool color balance
  if (abs(uParams.warmth) > 0.001) {
    let w = clamp(uParams.warmth, -0.25, 0.25);
    let balance = vec3<f32>(1.0 + w * 0.65, 1.0 + w * 0.12, 1.0 - w * 0.65);
    mapped = clamp(mapped * balance, vec3<f32>(0.0), vec3<f32>(1.0));
  }

  // Saturation grading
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
