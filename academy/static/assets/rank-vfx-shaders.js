export const quadVertex = `#version 300 es
layout(location = 0) in vec2 position;
out vec2 uv;
void main() {
  uv = position * vec2(.5, -.5) + .5;
  gl_Position = vec4(position, 0., 1.);
}
`;

export const medalFragment = `#version 300 es
precision highp float;
in vec2 uv;
out vec4 result;
uniform sampler2D medal;
uniform vec4 strength;
uniform vec3 auraColor, smokeColor, eyeColor, eyeCore;
uniform vec4 leftEye, rightEye;
uniform bool socketEyes;
uniform float time, seed;

float hash(vec2 p) {
  vec3 q = fract(vec3(p.xyx) * .1031);
  q += dot(q, q.yzx + 33.33);
  return fract((q.x + q.y) * q.z);
}
float noise(vec2 p) {
  vec2 cell = floor(p), t = fract(p), k = t*t*(3. - 2.*t);
  return mix(mix(hash(cell), hash(cell + vec2(1,0)), k.x),
             mix(hash(cell + vec2(0,1)), hash(cell + 1.), k.x), k.y);
}
float fbm(vec2 p) {
  mat2 rotation = mat2(.80, .60, -.60, .80);
  float n = .54 * noise(p);
  p = rotation * p * 2.03 + 7.4;
  n += .27 * noise(p);
  p = rotation * p * 2.09 + 5.2;
  n += .135 * noise(p);
  return n + .055 * noise(rotation * p * 2.02);
}
vec4 color(vec3 rgb, float alpha) {
  return vec4(clamp(rgb, 0., 1.) * alpha, alpha);
}
vec4 over(vec4 front, vec4 back) {
  return front + back * (1. - front.a);
}

vec4 atmosphere(vec2 p) {
  float aura = strength.x, smoke = strength.y;
  vec2 q = p - vec2(.50, .49);
  float swell = sin(time * 1.3 + seed) * .018;
  float warp = fbm(p * 5. + vec2(seed, time * .17));
  vec2 contour = q * vec2(1.04, .89) + vec2((warp - .49) * .31, (warp - .53) * .23);
  float field = 1. - smoothstep(.11, .30 + .14 * aura + swell, length(contour));
  float eddies = fbm(p * 7. + vec2(warp * 3., seed + time * .31));
  float bloom = field * mix(.30, .92, eddies) * (.35 + aura * .40);
  vec4 back = color(auraColor * (.68 + eddies * .82), bloom);

  // Advect two differently scaled fields upwards. Warping their coordinates
  // before sampling folds the density into thin, curling sheets.
  vec2 flow = p * vec2(7., 5.) + vec2(seed * .23, time * (.57 + smoke * .27));
  vec2 bend = vec2(fbm(flow * .44 + 12.), fbm(flow * .51 - 17.)) - .5;
  float folds = fbm(flow + bend * 3.9);
  float fine = fbm(flow * 1.67 - bend * 4.8 + 8.);
  float ribbon = 1. - abs(2. * folds - 1.);
  float density = smoothstep(.49 - .21 * smoke, .73, folds * .53 + fine * .29 + ribbon * .18);
  float ribbonCenter = .255 + .065 * sin(p.y * 7.5 + seed) + bend.x * .19;
  float bank = abs(abs(q.x) - ribbonCenter);
  float envelope = (1. - smoothstep(.029, .17 + .052 * smoke, bank))
                 * smoothstep(.055, .24, p.y) * (1. - smoothstep(.74, .94, p.y));
  float mass = envelope * density * (.42 + .89 * smoke);
  float curl = fbm(vec2(p.x * 13. + bend.y * 3.6, p.y * 4. + time * .88) + seed);
  float wisps = smoothstep(.60, .83, curl) * (.32 + .74 * fine);
  mass = min(.95, mass + envelope * wisps * (.13 + .43 * smoke));
  float rim = smoothstep(.43, .75, fine) * (.43 + .40 * warp);
  vec3 shadow = smokeColor * .22;
  vec3 lit = mix(shadow, smokeColor * 1.47, rim + max(0., density - .45) * .65);
  vec4 haze = color(mix(lit, auraColor, .12 + .18 * warp), mass);
  return over(haze, back);
}

vec2 eyeField(vec2 p, vec4 eye, float offset) {
  float power = strength.w;
  float side = sign(eye.z - eye.x);
  float travel = (p.x - eye.z) * side;
  float reach = .115 + power * .205;
  float entry = socketEyes ? abs(eye.z - eye.x) : .027;
  if (travel < -entry || travel > reach) return vec2(0.);
  float age = max(0., travel / reach);
  float opening = smoothstep(0., .24, age);
  float center = eye.w - age * (.048 + age * .112);
  if (socketEyes) {
    center += (eye.y - eye.w) * clamp(-travel / entry, 0., 1.)
              - .018 * (1. - exp(-age * 7.));
  }
  float lift = p.y - center;
  float fan = (socketEyes ? .007 : .012) + age * (.024 + power * .037);
  if (abs(lift) > fan * 2.7) return vec2(0.);

  // Fresh material streams rapidly out of the eye. Its outer edge curls
  // upwards and spreads as the gas cools and loses its bright core.
  vec2 drift = vec2(age * 3.9 - time * (2.1 + power), lift * 32.);
  float roll = fbm(drift * .65 + offset) - .5;
  float shear = fbm(drift * 1.28 + vec2(-roll * 1.4, roll * 4.) + offset);
  float eddies = fbm(drift * 2.3 + vec2(shear * 3., roll * 3.));
  float bend = fan * (roll * 2.6 + (shear - .5) * .93);
  float spread = socketEyes ? opening : 1.;
  float crosswind = (lift + bend * spread) / fan;
  float air = smoothstep(-entry, .012, travel) * (1. - smoothstep(.32, 1., age));
  float billow = air * exp(-abs(crosswind) * 1.18)
    * smoothstep(.24, .79, shear * .51 + eddies * .49);

  float fork = .67 * sin(age * 9. + roll * 7.) * spread;
  float tongues = max(exp(-abs(crosswind - fork) * 3.5), exp(-abs(crosswind + fork) * 5.9) * .65);
  float fuel = smoothstep(-entry, .001, travel) * (1. - smoothstep(.21, .83, age));
  float flame = tongues * fuel * (.48 + .83 * smoothstep(.21, .76, shear));
  return vec2(flame, billow);
}

void main() {
  vec4 base = texture(medal, uv);
  vec4 behind = vec4(0.);
  vec4 front = vec4(0.);
  // Follow the fog's radial envelope instead of cutting it at the buffer edges.
  float fog = 1. - smoothstep(.39, .50, length(uv - .5));
  if (base.a < .995 && fog > 0.) {
    behind = atmosphere(uv) * fog;
  }
  if (strength.w > 0. && abs(uv.y - leftEye.w) < .23 + .07 * max(0., strength.w - 1.)) {
    vec2 energy = eyeField(uv, leftEye, seed) + eyeField(uv, rightEye, seed + 8.6);
    vec4 vapor = color(eyeColor, min(.77, strength.w * energy.y * 1.65));
    vec3 hotColor = mix(eyeColor, eyeCore, smoothstep(.17, .87, energy.x));
    vec4 flameCore = color(hotColor, min(.94, strength.w * energy.x * 1.18));
    front = over(flameCore, vapor);
  }
  float border = smoothstep(0., .06, min(min(uv.x, 1. - uv.x), min(uv.y, 1. - uv.y)));
  result = over(front * border, behind * (1. - base.a));
}
`;

export const emberVertex = `#version 300 es
layout(location = 0) in vec2 position;
layout(location = 1) in vec2 shape;
layout(location = 2) in vec2 shading;
out vec4 properties;
void main() {
  gl_Position = vec4(position * vec2(2., -2.) + vec2(-1., 1.), 0., 1.);
  gl_PointSize = shape.x;
  properties = vec4(shape.y, shading, 0.);
}
`;

export const emberFragment = `#version 300 es
precision mediump float;
in vec4 properties;
out vec4 result;
uniform vec3 heatColor;
uniform sampler2D medal;
uniform float size;
void main() {
  vec2 uv = vec2(gl_FragCoord.x, size - gl_FragCoord.y) / size;
  float silhouette = texture(medal, uv).a;
  float edge = smoothstep(0., .06, min(min(uv.x, 1. - uv.x), min(uv.y, 1. - uv.y)));
  vec2 p = gl_PointCoord - .5;
  float angle = properties.x;
  float side = p.x * cos(angle) + p.y * sin(angle);
  float axial = p.y * cos(angle) - p.x * sin(angle);
  float kernel = exp(-length(vec2(side * 11., (axial + .19) * 17.)));
  float tail = exp(-abs(side) * 25.) * smoothstep(-.24, -.15, axial)
             * (1. - smoothstep(-.11, .44, axial));
  float alpha = min(1., (1.38 * kernel + .48 * tail) * properties.y);
  vec3 color = mix(mix(vec3(1., .15, .01), heatColor, .24), vec3(1., .90, .27), clamp(properties.z + kernel * .39, 0., 1.));
  result = vec4(color * alpha, alpha) * (1. - silhouette) * edge;
}
`;
