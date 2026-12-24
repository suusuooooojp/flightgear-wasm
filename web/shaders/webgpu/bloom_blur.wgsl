// Pass 3: 13-tap Separable Gaussian Bloom Blur (Horizontal & Vertical compute dispatch)

struct BlurParams {
  dirX: f32,
  dirY: f32,
  radius: f32,
  pad: f32,
};

@group(0) @binding(0) var uInTex: texture_2d<f32>;
@group(0) @binding(1) var uSampler: sampler;
@group(0) @binding(2) var uOutTex: texture_storage_2d<rgba16float, write>;
@group(0) @binding(3) var<uniform> uParams: BlurParams;

@compute @workgroup_size(16, 16, 1)
fn main(@builtin(global_invocation_id) gid: vec3<u32>) {
  let outSize = textureDimensions(uOutTex);
  if (gid.x >= outSize.x || gid.y >= outSize.y) {
    return;
  }

  let uv = (vec2<f32>(gid.xy) + vec2<f32>(0.5)) / vec2<f32>(outSize);
  let texel = (vec2<f32>(uParams.dirX, uParams.dirY) * uParams.radius) / vec2<f32>(outSize);

  // Normalized 13-tap Gaussian weights (sigma ~ 3.0)
  var sum = textureSampleLevel(uInTex, uSampler, uv, 0.0).rgb * 0.19648255;

  let w1 = 0.29690696;
  let w2 = 0.09447039;
  let w3 = 0.01038136;

  // Linear-filtered offsets for wide smooth bloom with minimal bandwidth.
  let o1 = 1.4117647;
  let o2 = 3.2941176;
  let o3 = 5.1764706;

  sum = sum + textureSampleLevel(uInTex, uSampler, uv + texel * o1, 0.0).rgb * w1;
  sum = sum + textureSampleLevel(uInTex, uSampler, uv - texel * o1, 0.0).rgb * w1;
  sum = sum + textureSampleLevel(uInTex, uSampler, uv + texel * o2, 0.0).rgb * w2;
  sum = sum + textureSampleLevel(uInTex, uSampler, uv - texel * o2, 0.0).rgb * w2;
  sum = sum + textureSampleLevel(uInTex, uSampler, uv + texel * o3, 0.0).rgb * w3;
  sum = sum + textureSampleLevel(uInTex, uSampler, uv - texel * o3, 0.0).rgb * w3;

  textureStore(uOutTex, vec2<i32>(gid.xy), vec4<f32>(sum, 1.0));
}
