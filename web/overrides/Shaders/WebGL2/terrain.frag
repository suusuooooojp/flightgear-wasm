#version 300 es
// WebGL2 (GLSL ES 3.00) Textured PBR/ALS Terrain Fragment Shader
// Actually samples real upstream FlightGear 2024.1 Terrain/ & Runway/ PNG textures on unit 0.
precision highp float;

uniform sampler2D uBaseTex;

in vec3 vNormalView;
in vec3 vObjNormal;
in vec3 vViewPos;
in vec4 vColor;
in vec2 vTexCoord;
in vec3 vPos;
in float vClipW;
out vec4 fragColor;

void main() {
    float on2 = dot(vObjNormal, vObjNormal);
    vec3 Nobj = (on2 > 1e-6 && on2 < 1e6) ? normalize(vObjNormal) : vec3(0.0, 0.0, 1.0);
    float vn2 = dot(vNormalView, vNormalView);
    vec3 N = (vn2 > 1e-6 && vn2 < 1e6) ? normalize(vNormalView) : vec3(0.0, 1.0, 0.0);
    float vp2 = dot(vViewPos, vViewPos);
    vec3 V = (vp2 > 1e-6 && vp2 < 1e12) ? normalize(-vViewPos) : vec3(0.0, 0.0, 1.0);
    if (dot(N, V) < 0.0) N = -N;

    vec3 L = normalize(vec3(0.42, 0.35, 0.84));
    vec3 H = normalize(L + V);
    float NdotL = max(dot(N, L), 0.0);
    float slope = clamp(1.0 - abs(Nobj.z), 0.0, 1.0);
    bool isWater = (vPos.z < 0.08 && slope < 0.05);

    // Sample real upstream FlightGear PNG texture bound to GL_TEXTURE0
    vec4 texSample = texture(uBaseTex, vTexCoord);
    bool hasTex = (texSample.a > 0.01 && dot(texSample.rgb, texSample.rgb) > 0.001);

    // Check vertex material diffuse color (ignoring pure-white fallback)
    vec3 c = vColor.rgb;
    float cl = dot(c, c);
    bool isWhiteFallback = (c.r > 0.92 && c.g > 0.92 && c.b > 0.92);

    vec3 albedo;
    if (hasTex) {
        // Real upstream texture color, lightly balanced with vertex diffuse tint
        vec3 texRgb = texSample.rgb;
        if (cl > 0.02 && !isWhiteFallback) {
            albedo = texRgb * mix(vec3(1.0), clamp(c * 1.15, 0.0, 1.2), 0.25);
        } else {
            albedo = texRgb;
        }
    } else if (cl > 0.02 && !isWhiteFallback) {
        albedo = c;
    } else {
        albedo = isWater ? vec3(0.36, 0.40, 0.43) : vec3(0.374, 0.390, 0.401);
    }

    // Lighting: hemisphere ambient + directional sun + gentle water specular
    float lighting = 0.62 + 0.44 * NdotL + 0.08 * abs(Nobj.z);
    vec3 col = albedo * lighting;
    if (isWater) {
        float spec = pow(max(dot(N, H), 0.0), 48.0) * 0.28;
        col += vec3(0.95, 0.92, 0.85) * spec;
    }

    // Natural daylight aerial perspective haze (preserves close runway/town detail)
    float dist = clamp(vClipW, 0.0, 80000.0);
    float fog = clamp(1.0 - exp(-dist * 0.000028), 0.0, 0.68);
    vec3 fogColor = vec3(0.643, 0.709, 0.808);
    col = mix(col, fogColor, fog);

    fragColor = vec4(clamp(col, 0.0, 1.0), 1.0);
}
