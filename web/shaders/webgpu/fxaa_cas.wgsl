// Pass 5: Compute FXAA 3.11-style Edge Anti-Aliasing + Contrast Adaptive Sharpening (CAS)
// Runs on the full-resolution scene texture in 16x16 workgroups, smoothing aliased runway/
// horizon silhouettes while keeping cockpit & terrain detail crisp.

struct FxaaParams {
  sharpness: f32,
  edgeThreshold: f32,
  edgeThresholdMin: f32,
  subpixQuality: f32,
};

@group(0) @binding(0) var uSceneTex: texture_2d<f32>;
@group(0) @binding(1) var uSampler: sampler;
@group(0) @binding(2) var uOutTex: texture_storage_2d<rgba16float, write>;
@group(0) @binding(3) var<uniform> uParams: FxaaParams;

fn luma(c: vec3<f32>) -> f32 {
  return dot(c, vec3<f32>(0.299, 0.587, 0.114));
}

@compute @workgroup_size(16, 16, 1)
fn main(@builtin(global_invocation_id) gid: vec3<u32>) {
  let outSize = textureDimensions(uOutTex);
  if (gid.x >= outSize.x || gid.y >= outSize.y) {
    return;
  }

  let dims = vec2<f32>(outSize);
  let inv = 1.0 / dims;
  let uv = (vec2<f32>(gid.xy) + vec2<f32>(0.5)) * inv;

  let rgbM = textureSampleLevel(uSceneTex, uSampler, uv, 0.0).rgb;
  let rgbN = textureSampleLevel(uSceneTex, uSampler, uv + vec2<f32>(0.0, -inv.y), 0.0).rgb;
  let rgbS = textureSampleLevel(uSceneTex, uSampler, uv + vec2<f32>(0.0,  inv.y), 0.0).rgb;
  let rgbE = textureSampleLevel(uSceneTex, uSampler, uv + vec2<f32>( inv.x, 0.0), 0.0).rgb;
  let rgbW = textureSampleLevel(uSceneTex, uSampler, uv + vec2<f32>(-inv.x, 0.0), 0.0).rgb;

  let lumM = luma(rgbM);
  let lumN = luma(rgbN);
  let lumS = luma(rgbS);
  let lumE = luma(rgbE);
  let lumW = luma(rgbW);

  let lumMin = min(lumM, min(min(lumN, lumS), min(lumE, lumW)));
  let lumMax = max(lumM, max(max(lumN, lumS), max(lumE, lumW)));
  let lumRange = lumMax - lumMin;

  var result = rgbM;

  if (lumRange >= max(uParams.edgeThresholdMin, lumMax * uParams.edgeThreshold)) {
    let rgbNW = textureSampleLevel(uSceneTex, uSampler, uv + vec2<f32>(-inv.x, -inv.y), 0.0).rgb;
    let rgbNE = textureSampleLevel(uSceneTex, uSampler, uv + vec2<f32>( inv.x, -inv.y), 0.0).rgb;
    let rgbSW = textureSampleLevel(uSceneTex, uSampler, uv + vec2<f32>(-inv.x,  inv.y), 0.0).rgb;
    let rgbSE = textureSampleLevel(uSceneTex, uSampler, uv + vec2<f32>( inv.x,  inv.y), 0.0).rgb;

    let lumNW = luma(rgbNW);
    let lumNE = luma(rgbNE);
    let lumSW = luma(rgbSW);
    let lumSE = luma(rgbSE);

    var dir = vec2<f32>(
      -((lumNW + lumNE) - (lumSW + lumSE)),
       ((lumNW + lumSW) - (lumNE + lumSE))
    );

    let dirReduce = max((lumNW + lumNE + lumSW + lumSE) * 0.03125, 0.0078125);
    let rcpDirMin = 1.0 / (min(abs(dir.x), abs(dir.y)) + dirReduce);
    dir = clamp(dir * rcpDirMin, vec2<f32>(-6.0), vec2<f32>(6.0)) * inv;

    let rgbA = 0.5 * (
      textureSampleLevel(uSceneTex, uSampler, uv + dir * (1.0 / 3.0 - 0.5), 0.0).rgb +
      textureSampleLevel(uSceneTex, uSampler, uv + dir * (2.0 / 3.0 - 0.5), 0.0).rgb
    );
    let rgbB = rgbA * 0.5 + 0.25 * (
      textureSampleLevel(uSceneTex, uSampler, uv + dir * -0.5, 0.0).rgb +
      textureSampleLevel(uSceneTex, uSampler, uv + dir *  0.5, 0.0).rgb
    );

    let lumB = luma(rgbB);
    let aa = select(rgbB, rgbA, (lumB < lumMin) || (lumB > lumMax));
    result = mix(rgbM, aa, clamp(uParams.subpixQuality, 0.0, 1.0));
  }

  // Edge-protected Contrast Adaptive Sharpening (CAS)
  let minC = min(result, min(min(rgbN, rgbS), min(rgbE, rgbW)));
  let maxC = max(result, max(max(rgbN, rgbS), max(rgbE, rgbW)));
  let blur = (rgbN + rgbS + rgbE + rgbW) * 0.25;
  let sharpened = clamp(result + (result - blur) * uParams.sharpness, minC, maxC);

  textureStore(uOutTex, vec2<i32>(gid.xy), vec4<f32>(sharpened, 1.0));
}
