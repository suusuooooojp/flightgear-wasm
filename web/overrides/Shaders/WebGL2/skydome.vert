#version 300 es
// Ported from upstream FlightGear 2024.1 Shaders/skydome-ALS.vert
// Atmospheric scattering shader for FlightGear — Lauri Peltonen (Zan)
// Implementation of O'Neil's algorithm (GLSL ES 3.00 / WebGL2 port).
// No custom procedural fbm clouds or fake procedural ground.

precision highp float;

uniform mat4 osg_ModelViewProjectionMatrix;
uniform mat4 osg_ModelViewMatrix;
uniform mat3 osg_NormalMatrix;

in vec4 osg_Vertex;
in vec4 osg_Color;

out vec3 vRayleigh;
out vec3 vMie;
out vec3 vEye;
out vec3 vHazeColor;
out vec3 vViewVector;
out float vCt;
out float vDeltaZ;
out float vAlt;
out float vEarthShade;
out float vLocalZ;

const float domeSize = 80000.0;
const float realDomeSize = 100000.0;
const float groundRadius = 0.984503332 * domeSize;
const float altitudeScale = domeSize - groundRadius;
const float EarthRadius = 5800000.0;

const float groundLevel = 0.984503332 * 5.0;
const float heightScale = (5.0 - groundLevel);

const int nSamples = 7;
const float fSamples = float(nSamples);

const float rK = 0.0003;
const float mK = 0.003;
const float density = 0.5;
const vec3 rayleighK = rK * vec3(4.5, 8.62, 17.3);
const vec3 mieK = vec3(mK);
const vec3 sunIntensity = 10.0 * vec3(120.0, 125.0, 130.0);

float descending_smoothstep(float low, float high, float x) {
    return 1.0 - smoothstep(low, high, x);
}

float light_func(in float x, in float a, in float b, in float c, in float d, in float e) {
    x = x - 0.5;
    if (x > 30.0) return e;
    if (x < -15.0) return 0.0;
    return e / pow((1.0 + a * exp(-b * (x - c))), (1.0 / d));
}

float intersection(in float cheight, in vec3 ray, in float rad2) {
    float B = 2.0 * cheight * ray.y;
    float C = cheight * cheight - rad2;
    float fDet = max(0.0, B * B - 4.0 * C);
    return 0.5 * (-B - sqrt(fDet));
}

float outscatterscale(in float costheta) {
    float x = 1.0 - costheta;
    float a = 1.16941;
    float b = 0.618989;
    float c = 6.34484;
    float d = -31.4138;
    float e = 75.3249;
    float f = -80.1643;
    float g = 32.2878;
    return exp(a + x * (b + x * (c + x * (d + x * (e + x * (f + x * g))))));
}

float outscatter(in float costheta, in float height) {
    return density * outscatterscale(costheta) * exp(-4.0 * height);
}

void main() {
    vec4 realVertex = osg_Vertex;
    vec3 nrmVert = normalize(realVertex.xyz);
    vLocalZ = nrmVert.z;

    // Eye-space noon Sun direction (upstream default when fg_SunDirection is unset)
    vec3 lightDirection = normalize(osg_NormalMatrix * normalize(vec3(0.42, 0.35, 0.84)));

    // Camera altitude relative to skydome center (upstream skydome-ALS.vert)
    vec4 groundPoint = osg_ModelViewMatrix * vec4(0.0, 0.0, 0.0, 1.0);
    float altitude = clamp(distance(groundPoint.xyz, vec3(0.0)) * (1.0 - 0.0013), 0.0, realDomeSize);
    float scaledAltitude = altitude / realDomeSize;

    float radiusEye = EarthRadius + altitude;
    float ctterrain = -sqrt(max(0.0, radiusEye * radiusEye - EarthRadius * EarthRadius)) / max(radiusEye, 1.0);

    float cameraRealAltitude = groundLevel + heightScale * scaledAltitude;
    vec3 camera = vec3(0.0, 0.0, cameraRealAltitude);
    vec3 samplePos = 5.0 * nrmVert;
    vec3 relativePosition = camera - samplePos;
    vViewVector = samplePos - camera;

    float relLen = max(length(relativePosition), 1e-5);
    vec3 relDir = relativePosition / relLen;
    float space = intersection(cameraRealAltitude, -relDir, 25.0);
    if (space > 0.0) {
        relativePosition -= space * relDir;
    }

    vec3 positionDelta = relativePosition / fSamples;
    float deltaLength = max(length(positionDelta), 1e-5);

    float cameraCosTheta = abs(positionDelta.z) / deltaLength;
    float cameraCosTheta1 = -positionDelta.z / deltaLength;
    float totalCameraScatter = outscatter(cameraCosTheta, scaledAltitude);

    vec3 color = vec3(0.0);
    if (cameraCosTheta1 > (ctterrain - 0.05)) {
        for (int i = 0; i < nSamples; i++) {
            float sampleLen = max(length(samplePos), 1e-5);
            float sampleAltitude = clamp((sampleLen - groundLevel) / heightScale, 0.0, 1.0);
            vec3 sampleDir = samplePos / sampleLen;
            vec3 sampleUp = normalize(osg_NormalMatrix * sampleDir);
            float cosTheta = clamp(dot(sampleUp, lightDirection), -1.0, 1.0);
            float skyScatter = outscatter(cosTheta, sampleAltitude);

            float cameraScatter;
            vec3 pDir = positionDelta / deltaLength;
            if (relativePosition.z < 0.0) {
                cameraCosTheta = clamp(-dot(pDir, sampleDir), -1.0, 1.0);
                cameraScatter = totalCameraScatter - outscatter(cameraCosTheta, sampleAltitude);
            } else {
                cameraCosTheta = clamp(dot(pDir, sampleDir), -1.0, 1.0);
                cameraScatter = outscatter(cameraCosTheta, sampleAltitude) - totalCameraScatter;
            }

            vec3 totalAttenuate = 4.0 * 3.14159 * (rayleighK + mieK) * (-skyScatter - cameraScatter);
            vec3 inScatter = exp(clamp(totalAttenuate - sampleAltitude * 4.0, -40.0, 4.0));
            color += inScatter * deltaLength;
            samplePos += positionDelta;
        }
    }

    color *= sunIntensity;
    vCt = cameraCosTheta1;
    vRayleigh = rayleighK * color;
    vMie = mieK * color;
    vEye = osg_NormalMatrix * positionDelta;

    // Ground haze parameters (upstream noon visibility = 120km, terminator far above horizon)
    float hazeLayerAltitude = 2500.0;
    float terminator = 1500000.0;
    float air_pollution = 0.0;
    float yprime = -sqrt(2.0 * EarthRadius * hazeLayerAltitude);
    float terminator_width = 200000.0;
    vEarthShade = 0.9 * descending_smoothstep(-terminator_width + terminator, terminator_width + terminator, yprime) + 0.1;

    float lightArg = (terminator - yprime) / 100000.0;
    vec3 haze;
    haze.r = light_func(lightArg, 8.305e-06, 0.161, 4.827 - 3.0 * air_pollution, 3.04e-05, 1.0);
    haze.g = light_func(lightArg, 3.931e-06, 0.264, 3.827, 7.93e-06, 1.0);
    haze.b = light_func(lightArg, 1.330e-05, 0.264, 1.527 + 2.0 * air_pollution, 1.08e-05, 1.0);
    vHazeColor = haze;

    vDeltaZ = hazeLayerAltitude - altitude;
    vAlt = altitude;

    gl_Position = osg_ModelViewProjectionMatrix * realVertex;
}
