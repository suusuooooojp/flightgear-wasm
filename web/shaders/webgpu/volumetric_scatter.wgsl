// Pass 4: Screen-space radial volumetric light-shafts (atmospheric god-rays)
// Samples from the blurred HDR bright-pass toward the sun/horizon position.

struct ScatterParams {
  sunX: f32,
  sunY: f32,
  density: f32,
  weight: f32,
  decay: f32,
  exposure: f32,
  pad0: f32,
  pad1: f32,
};

@group(0) @binding(0) var uBloomTex: texture_2d<f32>;
@group(0) @binding(1) var uSampler: sampler;
@group(0) @binding(2) var uOutTex: texture_storage_2d<rgba16float, write>;
@group(0) @binding(3) var<uniform> uParams: ScatterParams;

@compute @workgroup_size(16, 16, 1)
fn main(@builtin(global_invocation_id) gid: vec3<u32>) {
  let outSize = textureDimensions(uOutTex);
  if (gid.x >= outSize.x || gid.y >= outSize.y) {
    return;
  }

  let uv = (vec2<f32>(gid.xy) + vec2<f32>(0.5)) / vec2<f32>(outSize);
  let sunPos = vec2<f32>(uParams.sunX, uParams.sunY);
  let numSamples = 16;
  var deltaUV = (uv - sunPos) * (uParams.density / f32(numSamples));

  var sampleUV = uv;
  var illuminationDecay: f32 = 1.0;
  var acc = vec3<f32>(0.0);

  for (var i: i32 = 0; i < numSamples; i = i + 1) {
    sampleUV = sampleUV - deltaUV;
    let clampedUV = clamp(sampleUV, vec2<f32>(0.0), vec2<f32>(1.0));
    let s = textureSampleLevel(uBloomTex, uSampler, clampedUV, 0.0).rgb;
    acc = acc + s * illuminationDecay * uParams.weight;
    illuminationDecay = illuminationDecay * uParams.decay;
  }

  // Slight warm Mie scattering tint
  let scattered = acc * uParams.exposure * vec3<f32>(1.06, 0.99, 0.90);
  textureStore(uOutTex, vec2<i32>(gid.xy), vec4<f32>(scattered, 1.0));
}
