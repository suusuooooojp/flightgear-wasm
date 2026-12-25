#version 300 es
// WebGL2 (GLSL ES 3.00) ALS / HDR Atmospheric Skydome Shader
// Calibrated to upstream FlightGear 2024.1.8 --timeofday=noon sky/cloud & horizon profile.
precision highp float;
in vec4 vColor;
in vec3 vDir;
out vec4 fragColor;

float hash21(vec2 p) {
    p = fract(p * vec2(123.34, 456.21));
    p += dot(p, p + 45.32);
    return fract(p.x * p.y);
}

float vnoise(vec2 p) {
    vec2 i = floor(p);
    vec2 f = fract(p);
    f = f * f * (3.0 - 2.0 * f);
    float a = hash21(i);
    float b = hash21(i + vec2(1.0, 0.0));
    float c = hash21(i + vec2(0.0, 1.0));
    float d = hash21(i + vec2(1.0, 1.0));
    return mix(mix(a, b, f.x), mix(c, d, f.x), f.y);
}

float fbm(vec2 p) {
    float v = 0.0;
    float a = 0.5;
    for (int i = 0; i < 4; i++) {
        v += a * vnoise(p);
        p *= 2.03;
        a *= 0.5;
    }
    return v;
}

void main() {
    vec3 dir = normalize(vDir);
    float h = clamp(dir.z, -1.0, 1.0);

    // sRGB palette pre-calibrated for WebGPU ACES Filmic natural preset so final
    // output matches upstream FlightGear 2024.1.8 noon:
    //   top    ~(149, 172, 211)
    //   mid    ~(153, 175, 212)
    //   horizon~(164, 181, 206)
    //   ground ~( 94,  98, 102)
    vec3 skyTop     = vec3(0.588, 0.678, 0.829);
    vec3 skyMid     = vec3(0.604, 0.689, 0.829);
    vec3 skyLow     = vec3(0.624, 0.699, 0.819);
    vec3 skyHorizon = vec3(0.643, 0.709, 0.808);

    vec3 gndFar     = vec3(0.378, 0.394, 0.406);
    vec3 gndMid     = vec3(0.374, 0.390, 0.401);
    vec3 gndNear    = vec3(0.364, 0.377, 0.397);

    vec3 col;
    if (h >= 0.0) {
        // Vertical sky gradient matching upstream noon elevation curve
        float t1 = smoothstep(0.0, 0.14, h);
        float t2 = smoothstep(0.10, 0.34, h);
        float t3 = smoothstep(0.28, 0.68, h);
        col = mix(skyHorizon, skyLow, t1);
        col = mix(col, skyMid, t2);
        col = mix(col, skyTop, t3);

        // Delicate high-altitude wispy cirrus clouds (upstream FlightGear 2024.1.8 style)
        float band = smoothstep(0.05, 0.22, h) * smoothstep(0.95, 0.30, h);
        if (band > 0.001) {
            vec2 p = dir.xy / max(h + 0.18, 0.16);
            vec2 uv = vec2(p.x * 1.15, p.y * 3.8);
            float n1 = fbm(uv * 2.6 + vec2(3.1, 1.7));
            float n2 = fbm(uv * 5.8 + vec2(-1.4, 4.2));
            float wisp = smoothstep(0.36, 0.78, n1 * 0.62 + n2 * 0.38);
            vec3 cloudCol = vec3(0.675, 0.745, 0.871);
            col = mix(col, cloudCol, wisp * 0.42 * band);
        }
    } else {
        // Muted grey-green Bay Area flat/tarmac ground beneath the horizon
        float d = clamp(-h, 0.0, 1.0);
        col = mix(gndFar, gndMid, smoothstep(0.0, 0.25, d));
        col = mix(col, gndNear, smoothstep(0.25, 0.85, d));

        // Soft horizontal olive-grey terrain micro-detail projected onto ground plane
        float proj = 0.08 / max(d + 0.04, 0.04);
        vec2 gp = vec2(dir.x * proj * 1.4, proj * 1.15);
        float g1 = fbm(gp * 1.8 + vec2(2.3, 0.7));
        float g2 = fbm(gp * 4.5 + vec2(-3.1, 2.9));
        float detail = (g1 * 0.65 + g2 * 0.35) - 0.5;
        // Stronger horizontal patch variance in mid-ground, calmer near foreground
        float varMask = smoothstep(0.0, 0.04, d) * smoothstep(0.75, 0.12, d);
        vec3 patchTint = mix(vec3(-0.025, -0.022, -0.024), vec3(0.032, 0.042, 0.028), g2);
        col += (patchTint * 0.85 + vec3(detail * 0.035)) * varMask;

        // Crisp subtle horizon seam transition (no white blowout)
        float seam = smoothstep(0.0, 0.012, d);
        col = mix(vec3(0.395, 0.410, 0.422), col, seam);
    }

    fragColor = vec4(clamp(col, 0.0, 1.0), 1.0);
}
