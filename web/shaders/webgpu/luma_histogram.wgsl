// Pass 1: 256-bin GPU Luminance Histogram with workgroup shared-memory atomics
// Demonstrates native WebGPU atomic<u32> compute capabilities (unavailable in WebGL2).

struct HistParams {
  width: u32,
  height: u32,
  minLogLum: f32,
  invLogLumRange: f32,
};

@group(0) @binding(0) var uSceneTex: texture_2d<f32>;
@group(0) @binding(1) var<storage, read_write> uHistogram: array<atomic<u32>, 256>;
@group(0) @binding(2) var<uniform> uParams: HistParams;

var<workgroup> localHist: array<atomic<u32>, 256>;

fn luminance(c: vec3<f32>) -> f32 {
  return dot(c, vec3<f32>(0.2126, 0.7152, 0.0722));
}

fn colorToBin(rgb: vec3<f32>, minLog: f32, invRange: f32) -> u32 {
  let lum = luminance(rgb);
  if (lum < 1e-4) {
    return 0u;
  }
  let logLum = clamp((log2(lum) - minLog) * invRange, 0.0, 1.0);
  return min(255u, u32(logLum * 254.0 + 1.0));
}

@compute @workgroup_size(16, 16, 1)
fn main(
  @builtin(global_invocation_id) gid: vec3<u32>,
  @builtin(local_invocation_index) lidx: u32
) {
  // Clear shared-memory histogram
  atomicStore(&localHist[lidx], 0u);
  workgroupBarrier();

  // Strided 2x2 sub-sampling per thread keeps bandwidth low while covering the full frame
  let sx = gid.x * 2u;
  let sy = gid.y * 2u;
  if (sx < uParams.width && sy < uParams.height) {
    let c0 = textureLoad(uSceneTex, vec2<i32>(i32(sx), i32(sy)), 0).rgb;
    atomicAdd(&localHist[colorToBin(c0, uParams.minLogLum, uParams.invLogLumRange)], 1u);

    let sx1 = sx + 1u;
    let sy1 = sy + 1u;
    if (sx1 < uParams.width && sy1 < uParams.height) {
      let c1 = textureLoad(uSceneTex, vec2<i32>(i32(sx1), i32(sy1)), 0).rgb;
      atomicAdd(&localHist[colorToBin(c1, uParams.minLogLum, uParams.invLogLumRange)], 1u);
    }
  }

  workgroupBarrier();

  let count = atomicLoad(&localHist[lidx]);
  if (count > 0u) {
    atomicAdd(&uHistogram[lidx], count);
  }
}
