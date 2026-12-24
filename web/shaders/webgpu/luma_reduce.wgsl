// Pass 1: Workgroup shared-memory parallel luminance reduction + temporal eye adaptation
// Executes across the full scene texture using 16x16 workgroups and writes the
// adapted exposure state to a GPU storage buffer (no CPU stall required).

struct Params {
  width: u32,
  height: u32,
  deltaTime: f32,
  targetMiddleGrey: f32,
  minExposure: f32,
  maxExposure: f32,
  adaptSpeedUp: f32,
  adaptSpeedDown: f32,
};

struct ExposureState {
  avgLuma: f32,
  exposure: f32,
  frameCount: u32,
  sumBits: u32, // fixed-point accumulator across workgroups
};

@group(0) @binding(0) var uSceneTex: texture_2d<f32>;
@group(0) @binding(1) var<storage, read_write> uExposure: ExposureState;
@group(0) @binding(2) var<uniform> uParams: Params;

var<workgroup> sharedLogLuma: array<f32, 256>;
var<workgroup> sharedWeight: array<f32, 256>;

fn luminance(c: vec3<f32>) -> f32 {
  return dot(c, vec3<f32>(0.2126, 0.7152, 0.0722));
}

// Single-dispatch stratified reduction using 256 threads in one workgroup (16x16)
// so we avoid multi-pass atomic contention while still sampling the entire frame.
@compute @workgroup_size(16, 16, 1)
fn main(
  @builtin(local_invocation_id) lid: vec3<u32>,
  @builtin(local_invocation_index) lidx: u32
) {
  let stepX = max(1u, uParams.width / 16u);
  let stepY = max(1u, uParams.height / 16u);

  var accLog: f32 = 0.0;
  var accW: f32 = 0.0;

  // Each thread samples a 4x4 stratified sub-grid inside its tile (4096 samples total).
  let baseX = lid.x * stepX;
  let baseY = lid.y * stepY;
  for (var sy: u32 = 0u; sy < 4u; sy = sy + 1u) {
    for (var sx: u32 = 0u; sx < 4u; sx = sx + 1u) {
      let px = min(uParams.width - 1u, baseX + (sx * stepX) / 4u);
      let py = min(uParams.height - 1u, baseY + (sy * stepY) / 4u);
      let rgb = textureLoad(uSceneTex, vec2<i32>(i32(px), i32(py)), 0).rgb;
      let lum = max(luminance(rgb), 1e-4);

      // Center-weighted metering so horizon/runway matter more than extreme corners.
      let u = (f32(px) / f32(max(uParams.width, 1u))) - 0.5;
      let v = (f32(py) / f32(max(uParams.height, 1u))) - 0.5;
      let dist2 = u * u + v * v;
      let w = exp(-dist2 * 3.0);

      accLog = accLog + log2(lum) * w;
      accW = accW + w;
    }
  }

  sharedLogLuma[lidx] = accLog;
  sharedWeight[lidx] = accW;
  workgroupBarrier();

  // Parallel tree reduction in shared memory (256 -> 1)
  var stride: u32 = 128u;
  loop {
    if (stride == 0u) {
      break;
    }
    if (lidx < stride) {
      sharedLogLuma[lidx] = sharedLogLuma[lidx] + sharedLogLuma[lidx + stride];
      sharedWeight[lidx] = sharedWeight[lidx] + sharedWeight[lidx + stride];
    }
    workgroupBarrier();
    stride = stride >> 1u;
  }

  if (lidx == 0u) {
    let totalW = max(sharedWeight[0], 1e-5);
    let avgLogLum = sharedLogLuma[0] / totalW;
    let avgLum = clamp(exp2(avgLogLum), 0.02, 4.0);
    let desiredExp = clamp(uParams.targetMiddleGrey / max(avgLum, 0.05), uParams.minExposure, uParams.maxExposure);

    let prevFrame = uExposure.frameCount;
    var adaptedExp = desiredExp;
    if (prevFrame > 0u) {
      let prevExp = clamp(uExposure.exposure, uParams.minExposure, uParams.maxExposure);
      let speed = select(uParams.adaptSpeedDown, uParams.adaptSpeedUp, desiredExp > prevExp);
      let k = 1.0 - exp(-max(uParams.deltaTime, 0.001) * speed);
      adaptedExp = mix(prevExp, desiredExp, clamp(k, 0.0, 1.0));
    }

    uExposure.avgLuma = avgLum;
    uExposure.exposure = adaptedExp;
    uExposure.frameCount = prevFrame + 1u;
    uExposure.sumBits = u32(clamp(avgLum * 1000.0, 0.0, 65535.0));
  }
}
