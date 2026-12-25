#version 300 es
// Ported faithfully from upstream FlightGear 2024.1 Shaders/skydome-ALS.frag
// Atmospheric scattering shader for FlightGear — Lauri Peltonen (Zan)
// Implementation of O'Neil's algorithm + Thorsten Renk ground haze layer.
// NO custom procedural fbm clouds and NO fake procedural ground.

precision highp float;

uniform mat3 osg_NormalMatrix;

in vec3 vRayleigh;
in vec3 vMie;
in vec3 vEye;
in vec3 vHazeColor;
in vec3 vViewVector;
in float vCt;
in float vDeltaZ;
in float vAlt;
in float vEarthShade;
in float vLocalZ;

out vec4 fragColor;

const float EarthRadius = 5800000.0;

float descending_smoothstep(float low, float high, float x) {
    return 1.0 - smoothstep(low, high, x);
}

float miePhase(in float cosTheta, in float g) {
    float g2 = g * g;
    float a = 1.5 * (1.0 - g2);
    float b = (2.0 + g2);
    float c = 1.0 + cosTheta * cosTheta;
    float d = pow(max(1.0 + g2 - 2.0 * g * cosTheta, 1e-4), 0.6667);
    return (a * c) / (b * d);
}

float rayleighPhase(in float cosTheta) {
    return 1.5 * (2.0 + 0.5 * cosTheta * cosTheta);
}

void main() {
    // Upstream noon atmospheric defaults (visibility=120km, avisibility=120km, terminator=1.5e6)
    const float vis = 120000.0;
    const float avisibility = 120000.0;
    const float terminator = 1500000.0;
    const float overcast = 0.0;
    const float scattering = 1.0;
    const float cloud_self_shading = 1.0;
    const vec3 shadedFogColor = vec3(0.55, 0.67, 0.88);

    vec3 sunDirView = normalize(osg_NormalMatrix * normalize(vec3(0.42, 0.35, 0.84)));
    float eyeLen = max(length(vEye), 1e-5);
    float cosTheta = clamp(dot(vEye / eyeLen, sunDirView), -1.0, 1.0);
    float costheta = vCt;

    float lAltitude = max(vAlt, 0.0) + vDeltaZ;
    float radiusEye = EarthRadius + max(vAlt, 0.0);
    float radiusLayer = EarthRadius + max(lAltitude, 0.0);
    float cthorizon = (radiusEye > radiusLayer)
        ? -sqrt(max(0.0, radiusEye * radiusEye - radiusLayer * radiusLayer)) / max(radiusEye, 1.0)
        : sqrt(max(0.0, radiusLayer * radiusLayer - radiusEye * radiusEye)) / max(radiusLayer, 1.0);
    float ctterrain = -sqrt(max(0.0, radiusEye * radiusEye - EarthRadius * EarthRadius)) / max(radiusEye, 1.0);

    // Exact upstream O'Neil Rayleigh + Mie phase combination (skydome-ALS.frag:136-152)
    vec3 color = vRayleigh * rayleighPhase(cosTheta);
    color += vMie * miePhase(cosTheta, -0.8);

    if (color.r > 0.58) color.r = 1.0 - exp(-1.5 * color.r);
    if (color.g > 0.58) color.g = 1.0 - exp(-1.5 * color.g);
    if (color.b > 0.58) color.b = 1.0 - exp(-1.5 * color.b);

    // Exact upstream ground haze transmission (skydome-ALS.frag:193-227)
    float transmission;
    float delta_zv;
    if (vDeltaZ > 0.0) {
        if (costheta > ctterrain) {
            transmission = exp(-min((vDeltaZ / max(costheta, 0.1)), 25000.0) / vis);
            float vAltitude = min(vis * costheta, vDeltaZ);
            delta_zv = vDeltaZ - vAltitude;
        } else {
            transmission = exp(max(vAlt, 0.0) / vis / min(costheta, -0.001));
            float vAltitude = min(-vis * costheta, max(vAlt, 0.0));
            delta_zv = vDeltaZ + vAltitude;
        }
    } else {
        if (costheta < cthorizon) {
            transmission = exp(-min(lAltitude / max(abs(costheta), 0.001), 25000.0) / vis);
            transmission *= exp(-max(vAlt, 0.0) / avisibility / max(abs(costheta), 0.001));
            transmission = 1.0 - (1.0 - transmission) * descending_smoothstep(-0.02 + cthorizon, cthorizon, costheta);
            delta_zv = min(lAltitude, -vis * costheta);
        } else {
            transmission = 1.0;
            delta_zv = 0.0;
        }
    }

    float eqColorFactor = max(0.2, 1.0 - 0.1 * delta_zv / vis - (1.0 - min(scattering, cloud_self_shading)));

    // Exact upstream haze color post-processing (skydome-ALS.frag:239-310)
    vec3 hColor = vHazeColor;
    float intensity = max(length(hColor), 1e-5);
    hColor = intensity * normalize(mix(hColor, intensity * vec3(1.0), 0.7 * smoothstep(5000.0, 50000.0, vAlt)));
    hColor = clamp(hColor, 0.0, 1.0);
    hColor.x *= 0.83;
    hColor.y *= 0.90;

    float fade_out = max(0.65 - 0.3 * overcast, 0.45);
    intensity = max(length(hColor), 1e-5);
    hColor = intensity * normalize(mix(hColor, 1.5 * shadedFogColor, 1.0 - smoothstep(0.25, fade_out, vEarthShade)));
    hColor = intensity * normalize(mix(hColor, shadedFogColor, 1.0 - smoothstep(0.5, 0.9, eqColorFactor)));
    hColor *= vEarthShade;

    vec3 terrainHazeColor = clamp(eqColorFactor * hColor, 0.0, 1.0);
    float hazeBlendAngle = max(0.01, 1000.0 / avisibility + 0.3 * (1.0 - smoothstep(5000.0, 30000.0, avisibility)));
    hazeBlendAngle += 0.1 * smoothstep(-300.0, 0.0, vDeltaZ);

    float lightArg = (terminator + 200000.0) / 100000.0;
    float minLightIntensity = min(0.2, 0.16 * lightArg + 0.5);
    vec3 minLight = minLightIntensity * vec3(0.2, 0.3, 0.4);

    color = max(color, minLight * (1.0 - min(vAlt / 100000.0, 1.0)) * (1.0 - costheta));
    terrainHazeColor = max(terrainHazeColor, minLight);

    // Exact upstream terrain haze blend (skydome-ALS.frag:343)
    color = mix(color, terrainHazeColor, descending_smoothstep(ctterrain, hazeBlendAngle + ctterrain, costheta));

    hColor = clamp(max(hColor * eqColorFactor, minLight), 0.0, 1.0);
    color = mix(hColor, color, clamp(transmission, 0.0, 1.0));

    fragColor = vec4(clamp(color, 0.0, 1.0), 1.0);
}
