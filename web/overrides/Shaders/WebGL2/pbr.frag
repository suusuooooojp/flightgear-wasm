#version 300 es
// WebGL2 (GLSL ES 3.00) Textured PBR Model Fragment Shader
// Actually samples real upstream FlightGear PNG textures bound to GL_TEXTURE0.
precision highp float;

uniform sampler2D uBaseTex;

in vec3 vNormal;
in vec3 vViewPos;
in vec4 vColor;
in vec2 vTexCoord;
in float vClipW;
out vec4 fragColor;

void main() {
    float nl2 = dot(vNormal, vNormal);
    vec3 N = (nl2 > 1e-6 && nl2 < 1e6) ? normalize(vNormal) : vec3(0.0, 1.0, 0.0);
    float vp2 = dot(vViewPos, vViewPos);
    vec3 V = (vp2 > 1e-6 && vp2 < 1e12) ? normalize(-vViewPos) : vec3(0.0, 0.0, 1.0);
    vec3 L = normalize(vec3(0.48, 0.42, 0.77));
    vec3 H = normalize(L + V);
    float NdotL = max(dot(N, L), 0.0);

    vec4 texSample = texture(uBaseTex, vTexCoord);
    bool hasTex = (texSample.a > 0.01 && dot(texSample.rgb, texSample.rgb) > 0.001);
    float cl = dot(vColor.rgb, vColor.rgb);
    vec3 albedo = hasTex
        ? texSample.rgb
        : ((cl > 0.01 && cl < 3.0) ? clamp(vColor.rgb, 0.0, 1.0) : vec3(0.55, 0.54, 0.52));

    float spec = pow(max(dot(N, H), 0.0), 32.0) * 0.22;
    vec3 col = albedo * (0.52 + 0.56 * NdotL) + vec3(spec);

    float fog = clamp(1.0 - exp(-clamp(vClipW, 0.0, 80000.0) * 0.000028), 0.0, 0.72);
    col = mix(col, vec3(0.643, 0.709, 0.808), fog);
    fragColor = vec4(clamp(col, 0.0, 1.0), 1.0);
}
