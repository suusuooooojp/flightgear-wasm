// Pass 2: Half-resolution HDR bright-pass extraction (soft-knee threshold)
// Writes extracted highlights to an rgba16float storage texture for separable bloom.

struct BloomParams {
  threshold: f32,
  knee: f32,
  intensity: f32,
  pad: f32,
};

struct ExposureState {
  avgLuma: f32,
  exposure: f32,
  frameCount: u32,
  sumBits: u32,
};

@group(0) @binding(0) var uSceneTex: texture_2d<f32>;
@group(0) @binding(1) var uSampler: sampler;
@group(0) @binding(2) var uOutTex: texture_storage_2d<rgba16float, write>;
@group(0) @binding(3) var<storage, read> uExposure: ExposureState;
@group(0) @binding(4) var<uniform> uParams: BloomParams;

fn srgbToLinear(c: vec3<f32>) -> vec3<f32> {
  return pow(max(c, vec3<f32>(0.0)), vec3<f32>(2.2));
}

@compute @workgroup_size(16, 16, 1)
fn main(@builtin(global_invocation_id) gid: vec3<u32>) {
  let outSize = textureDimensions(uOutTex);
  if (gid.x >= outSize.x || gid.y >= outSize.y) {
    return;
  }

  let uv = (vec2<f32>(gid.xy) + vec2<f32>(0.5)) / vec2<f32>(outSize);
  // 4-tap box downsample to prevent shimmer on thin runway lights.
  let texel = 0.5 / vec2<f32>(textureDimensions(uSceneTex));
  var hdr = vec3<f32>(0.0);
  hdr = hdr + srgbToLinear(textureSampleLevel(uSceneTex, uSampler, uv + texel * vec2<f32>(-0.5, -0.5), 0.0).rgb);
  hdr = hdr + srgbToLinear(textureSampleLevel(uSceneTex, uSampler, uv + texel * vec2<f32>( 0.5, -0.5), 0.0).rgb);
  hdr = hdr + srgbToLinear(textureSampleLevel(uSceneTex, uSampler, uv + texel * vec2<f32>(-0.5,  0.5), 0.0).rgb);
  hdr = hdr + srgbToLinear(textureSampleLevel(uSceneTex, uSampler, uv + texel * vec2<f32>( 0.5,  0.5), 0.0).rgb);
  hdr = hdr * 0.25 * clamp(uExposure.exposure, 0.5, 2.2);

  let br = max(hdr.r, max(hdr.g, hdr.b));
  let knee = max(uParams.knee, 1e-4);
  let soft = clamp(br - uParams.threshold + knee, 0.0, 2.0 * knee);
  let softContrib = (soft * soft) / (4.0 * knee + 1e-5);
  let contrib = max(softContrib, br - uParams.threshold) / max(br, 1e-4);
  let bloom = hdr * max(contrib, 0.0) * uParams.intensity;

  textureStore(uOutTex, vec2<i32>(gid.xy), vec4<f32>(bloom, 1.0));
}
