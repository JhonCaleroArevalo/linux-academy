// Small, tinted noise textures are prepared once per visible scene. The frame
// loop only composites them and draws the moving paths and particles.
function seededNoise(seed) {
  function node(x, y) {
    let n = Math.imul(x + seed, 374761393) ^ Math.imul(y - seed, 668265263);
    n = Math.imul(n ^ (n >>> 13), 1274126177);
    return (n >>> 0) / 4294967296;
  }
  return function noise(x, y) {
    const i = Math.floor(x), j = Math.floor(y);
    const a = x - i, b = y - j;
    const u = a * a * (3 - 2 * a), v = b * b * (3 - 2 * b);
    const upper = node(i, j) * (1 - u) + node(i + 1, j) * u;
    const lower = node(i, j + 1) * (1 - u) + node(i + 1, j + 1) * u;
    return upper * (1 - v) + lower * v;
  };
}

function smokeTexture(seed, tint) {
  const texture = document.createElement("canvas");
  texture.width = texture.height = 72;
  const ctx = texture.getContext("2d");
  const pixels = ctx.createImageData(72, 72);
  const noise = seededNoise(seed);
  for (let y = 0; y < 72; y++) {
    for (let x = 0; x < 72; x++) {
      const u = x / 71, v = y / 71;
      const roll = noise(u * 5, v * 4);
      const folds = noise(u * 7 + roll * 2, v * 6 - roll * 2);
      const grain = noise(u * 23 - folds * 2, v * 17);
      const density = Math.max(0, (roll * .3 + folds * .55 + grain * .15 - .21) * 1.7);
      const shape = Math.max(0, 1 - Math.hypot((u - .5) * 2, (v - .5) * 2));
      const light = .36 + folds * .8 + grain * .33;
      const offset = (y * 72 + x) * 4;
      pixels.data[offset] = tint[0] * 255 * light;
      pixels.data[offset + 1] = tint[1] * 255 * light;
      pixels.data[offset + 2] = tint[2] * 255 * light;
      pixels.data[offset + 3] = 255 * shape ** 1.3 * density;
    }
  }
  ctx.putImageData(pixels, 0, 0);
  return texture;
}

function rgba(color, alpha) {
  const [r, g, b] = color;
  return `rgba(${Math.round(r * 255)}, ${Math.round(g * 255)}, ${Math.round(b * 255)}, ${Math.min(1, alpha)})`;
}

export function createCanvasEffects(image, visual, compact, sparks) {
  const canvas = document.createElement("canvas");
  const ctx = canvas.getContext("2d", {alpha: true});
  if (!ctx) return null;
  const [aura, smoke, , eyes] = visual.intensity;
  const seed = visual.seed;
  const auraTexture = smokeTexture(seed, visual.aura);
  const smokeTextureA = smokeTexture(seed + 11, visual.smoke);
  const smokeTextureB = smokeTexture(seed + 29, visual.smoke);
  const vaporTextures = eyes ? [
    smokeTexture(seed + 57, visual.eyeColor),
    smokeTexture(seed + 78, visual.eyeColor.map(value => .22 + .78 * value)),
  ] : [];
  const warm = "#ff5819";
  const cloudCount = (compact ? 3 : 6) + Math.round(smoke * 4);
  const turbulence = seededNoise(seed + 17);
  const eyeClouds = 8 + Math.round(Math.max(0, eyes - 1) * 6);
  const eyeStrands = 3 + Math.round(Math.max(0, eyes - 1) * 3);
  let fogFade, eyeFades;
  const edge = .085;

  function resize(size) {
    canvas.width = canvas.height = size;
    ctx.setTransform(size, 0, 0, size, 0, 0);
    // Dissolve the rear atmosphere into alpha before it meets the square buffer.
    fogFade = ctx.createRadialGradient(.5, .5, .39, .5, .5, .5);
    fogFade.addColorStop(0, "transparent");
    fogFade.addColorStop(.25, "rgb(0 0 0 / 16%)");
    fogFade.addColorStop(.75, "rgb(0 0 0 / 84%)");
    fogFade.addColorStop(1, "black");

    eyeFades = [[0, edge], [1, 1 - edge]].map(([outer, inner]) => {
      const gradient = ctx.createLinearGradient(outer, 0, inner, 0);
      gradient.addColorStop(0, "black");
      gradient.addColorStop(1, "transparent");
      return {x: Math.min(outer, inner), gradient};
    });
  }

  function plume(texture, x, y, w, h, angle, opacity) {
    ctx.save();
    ctx.globalAlpha = Math.min(1, opacity);
    ctx.translate(x, y);
    ctx.rotate(angle);
    ctx.drawImage(texture, -w / 2, -h / 2, w, h);
    ctx.restore();
  }

  function atmosphere(t) {
    const pulse = Math.sin(t * 1.45 + seed);
    const envelope = .74 + .23 * aura + .045 * pulse;
    plume(auraTexture, .49, .48, envelope, envelope * 1.03,
      t * .19 + seed, .48 + aura * .34 + pulse * .08);
    plume(smokeTextureB, .55, .52, envelope * 1.02, envelope * .96,
      -t * .14, .31 + aura * .31);

    for (let i = 0; i < cloudCount; i++) {
      const age = (t * (.22 + (i % 3) * .041) + i * .618) % 1;
      const side = i % 2 ? 1 : -1;
      const phase = seed + i * 1.9;
      const spread = .18 + smoke * .11;
      const x = .5 + side * (spread + age * .055) + Math.sin(3.8 * age + phase) * .086;
      const y = .88 - age * (.69 + smoke * .13);
      const fade = Math.min(1, age * 6) * (1 - age) ** .65;
      plume(i % 2 ? smokeTextureA : smokeTextureB, x, y,
        .26 + smoke * .17 + age * .11, .29 + smoke * .19 + age * .11,
        phase + age * side * 1.6, fade * (.39 + .68 * smoke));
    }
  }

  function eyeVapor(eye, t, phase) {
    const [innerX, innerY, x, y] = eye;
    const socket = visual.socketEyes;
    const side = Math.sign(x - innerX);
    const reach = .115 + eyes * .205;
    const speed = 2.1 + eyes;
    const center = age => y - age * (.048 + age * .112)
      - (socket ? .018 * (1 - Math.exp(-age * 7)) : 0);

    if (socket) {
      ctx.save();
      ctx.beginPath();
      ctx.rect(side < 0 ? 0 : x, 0, side < 0 ? x : 1 - x, 1);
      ctx.clip();
    }
    for (let i = 0; i < eyeClouds; i++) {
      const age = (t * (.70 + i % 3 * .12) + i * .618) % 1;
      const roll = turbulence(age * 4 - t * speed, phase + i * 1.4) - .5;
      const fan = .032 + age * (.072 + eyes * .07);
      const density = Math.min(1, age * 12) * (1 - age) ** .7;
      plume(vaporTextures[i % 2], x + side * reach * age,
        center(age) + roll * fan * .94 * (socket ? Math.min(1, age * 4) : 1),
        fan * (1.15 + roll), fan * .92, roll * 2.7 + side * age, eyes * density * .82);
    }

    if (socket) ctx.restore();

    // Advect the flame filaments along the widening plume. The painted
    // eye underneath supplies a steady root while the hot gas flickers.
    const hot = visual.eyeCore ?? visual.eyeColor.map(component => .43 + .57 * component);
    for (let strand = 0; strand < eyeStrands; strand++) {
      const span = reach * (.61 + .26 * strand / (eyeStrands - 1));
      const start = socket ? innerX : x - side * .015;
      const gradient = ctx.createLinearGradient(start, y, x + side * span, y);
      gradient.addColorStop(0, rgba(hot, socket ? 0 : eyes * .87));
      if (socket) gradient.addColorStop(.14, rgba(hot, eyes * .76));
      gradient.addColorStop(.32, rgba(strand ? visual.eyeColor : hot, eyes * .78));
      gradient.addColorStop(.73, rgba(visual.eyeColor, eyes * .48));
      gradient.addColorStop(1, rgba(visual.eyeColor, 0));
      const lowerEdge = [];
      ctx.beginPath();
      if (socket) {
        ctx.moveTo(innerX, innerY);
        lowerEdge.push([innerX, innerY]);
      }
      for (let j = 0; j <= 12; j++) {
        const progress = j / 12;
        const age = progress * span / reach;
        const drift = age * 4.8 - t * speed;
        const roll = turbulence(drift, phase + strand * 2.8) - .5;
        const shear = turbulence(drift * 1.7 + roll, phase + strand * 3.9);
        const along = x + side * (span * progress - (socket ? 0 : .014 * (1 - progress)));
        const opening = socket ? Math.min(1, age * 4) : 1;
        const lift = center(age) + age * (.09 * roll + (strand - (eyeStrands - 1) / 2) * .026) * opening;
        const width = (.0022 + eyes * .0048) * (1 - .76 * progress) * (.63 + shear);
        const halfWidth = width * (socket ? .42 + .58 * opening : 1);
        if (j || socket) ctx.lineTo(along, lift - halfWidth);
        else ctx.moveTo(along, lift - halfWidth);
        lowerEdge.push([along, lift + halfWidth]);
      }
      for (let j = lowerEdge.length - 1; j >= 0; j--) ctx.lineTo(...lowerEdge[j]);
      ctx.closePath();
      ctx.fillStyle = gradient;
      ctx.fill();
    }
  }

  function spark(x, y, size, angle, opacity, temperature) {
    ctx.globalAlpha = opacity;
    const dx = Math.sin(angle), dy = Math.cos(angle);
    ctx.beginPath();
    ctx.moveTo(x - dx * size * .042, y + dy * size * .042);
    ctx.lineTo(x, y);
    ctx.strokeStyle = warm;
    ctx.lineWidth = size * .009;
    ctx.stroke();
    ctx.fillStyle = temperature > .47 ? "#ffd33b" : "#ff701c";
    ctx.beginPath();
    ctx.ellipse(x, y, size * .0047, size * .009, angle, 0, Math.PI * 2);
    ctx.fill();
    ctx.globalAlpha = 1;
  }

  return {
    canvas, kind: "canvas2d",
    resize,
    draw(t) {
      ctx.clearRect(0, 0, 1, 1);
      atmosphere(t);
      sparks?.(t, spark);
      // Subtract the illustration silhouette from the rear effects only.
      ctx.globalCompositeOperation = "destination-out";
      ctx.fillStyle = fogFade;
      ctx.fillRect(0, 0, 1, 1);
      ctx.drawImage(image, 0, 0, 1, 1);
      ctx.globalCompositeOperation = "source-over";
      ctx.lineCap = "round";
      if (eyes) {
        eyeVapor(visual.eyes[0], t, seed);
        eyeVapor(visual.eyes[1], t, seed + 4.1);
        if (visual.socketEyes) {
          ctx.globalCompositeOperation = "destination-out";
          for (const {x, gradient} of eyeFades) {
            ctx.fillStyle = gradient;
            ctx.fillRect(x, 0, edge, 1);
          }
          ctx.globalCompositeOperation = "source-over";
        }
      }
    },
    destroy() { canvas.width = canvas.height = 0; },
  };
}

// Both renderers use the same continuous fuel field. Hot folds emerge from
// the lower jewel, roll outward as they rise and cool into translucent vapor.
export function createBaseFire(image, visual, compact) {
  const canvas = document.createElement("canvas");
  const ctx = canvas.getContext("2d");
  const field = document.createElement("canvas");
  const sample = field.getContext("2d");
  if (!ctx || !sample) return null;
  const heat = visual.intensity[2];
  const scale = heat / .8;
  const reach = .29 * scale;
  const [center, jewel] = visual.base;
  const foot = jewel + .052;
  const width = .81;
  const left = center - width / 2;
  const noise = seededNoise(visual.seed + 93);
  field.width = compact ? 48 : 116;
  field.height = compact ? 27 : Math.round(49 * scale);
  const pixels = sample.createImageData(field.width, field.height);

  function draw(time) {
    const data = pixels.data;
    for (let row = 0; row < field.height; row++) {
      const age = 1 - (row + .5) / field.height;
      const rise = age * reach;
      const flow = rise * 15 - time * 3.7;
      const roll = Math.sqrt(age);
      const axis = .023 + .254 * roll;
      const band = .038 + age * .103;
      const root = Math.min(1, age * 26);
      const fade = root * (1 - age) ** 1.68;
      for (let col = 0; col < field.width; col++) {
        const side = ((col + .5) / field.width - .5) * width;
        const bend = noise(side * 10 + 7, flow * .67) - .5;
        const drift = side + bend * (.035 + rise * .56);
        const distance = Math.abs(drift);
        const plume = Math.max(0, 1 - Math.abs(distance - axis) / band);
        const source = Math.max(0, 1 - distance / (.08 + age * .09)) * (1 - age) ** 5;
        const flowX = drift * (20 - 4 * age);
        const curl = noise(flowX + bend * 2.4, flow);
        const detail = noise(flowX * 2.1 + curl * 2.8, flow * 1.83 - bend * 2);
        const licks = (.5 + .5 * Math.sin(flowX * 4.8 + curl * 8 + flow * .81)) ** 3;
        const folds = .16 + curl * .42 + detail * .27;
        const vapor = Math.max(0, 1 - Math.abs(distance - axis) / (band * 1.75));
        const density = Math.min(1, fade * (1 + heat) *
          (source * .69 + plume ** 1.2 * (folds + licks * .42) + vapor * curl * age * .75));
        const core = Math.min(1, (source * .74 + plume ** 2.1 * (folds + licks * .83)) * (1 - age) ** 1.25);
        const offset = (row * field.width + col) * 4;
        data[offset] = 179 + 76 * Math.min(1, core * 3 + (1 - age) * .7);
        data[offset + 1] = 15 + 209 * core ** .82;
        data[offset + 2] = 37 * age + 145 * core ** 2;
        data[offset + 3] = 255 * density;
      }
    }
    sample.putImageData(pixels, 0, 0);
    ctx.clearRect(0, 0, 1, 1);
    ctx.drawImage(field, left, foot - reach, width, reach);
    ctx.globalCompositeOperation = "destination-out";
    ctx.drawImage(image, 0, 0, 1, 1);
    ctx.globalCompositeOperation = "source-over";
  }

  return {
    canvas, draw,
    resize(size) {
      canvas.width = canvas.height = size;
      ctx.setTransform(size, 0, 0, size, 0, 0);
    },
    destroy() { canvas.width = canvas.height = field.width = field.height = 0; },
  };
}

// Clockwise contour traced from the ROOT illustration's alpha channel at 256 px.
const rootOutline = [
  [127, 20], [132, 38], [138, 47], [136, 55], [141, 66], [146, 69], [151, 66],
  [155, 58], [155, 51], [157, 52], [160, 62], [160, 71], [155, 79], [163, 75],
  [165, 75], [164, 80], [169, 79], [177, 73], [180, 66], [180, 55], [174, 45],
  [165, 37], [165, 35], [167, 35], [184, 43], [200, 65], [203, 77], [198, 74],
  [192, 76], [189, 81], [188, 91], [198, 91], [206, 86], [215, 75], [220, 63],
  [222, 63], [228, 76], [232, 97], [232, 114], [227, 127], [224, 122], [220, 120],
  [210, 120], [204, 123], [196, 131], [194, 136], [194, 151], [204, 161], [211, 179],
  [204, 173], [194, 169], [182, 170], [174, 173], [161, 190], [155, 202], [152, 216],
  [150, 202], [139, 223], [129, 236], [127, 236], [126, 231], [113, 208], [106, 204],
  [106, 218], [104, 217], [97, 193], [91, 183], [81, 173], [62, 168], [53, 170],
  [45, 178], [50, 164], [62, 153], [64, 149], [64, 139], [60, 130], [46, 121],
  [37, 120], [32, 123], [30, 128], [24, 111], [26, 86], [35, 63], [42, 82],
  [54, 91], [62, 93], [63, 83], [61, 79], [59, 76], [53, 77], [55, 67],
  [72, 45], [92, 35], [79, 50], [75, 61], [77, 73], [74, 70], [71, 75],
  [75, 84], [79, 87], [86, 88], [90, 86], [90, 83], [78, 77], [77, 74],
  [87, 80], [90, 80], [89, 76], [99, 79], [96, 74], [95, 65], [100, 52],
  [100, 61], [103, 67], [111, 68], [117, 62], [119, 57], [118, 47], [121, 42],
  [127, 20],
].map(([x, y]) => [x / 256, y / 256]);

function measureOutline(points) {
  let perimeter = 0;
  const edges = points.slice(1).map(([x, y], index) => {
    const [startX, startY] = points[index];
    const dx = x - startX;
    const dy = y - startY;
    const length = Math.hypot(dx, dy);
    const start = perimeter;
    perimeter += length;
    return {x: startX, y: startY, dx, dy, length, start};
  });
  return {edges, perimeter};
}

function outlinePoint({edges, perimeter}, distance, offset) {
  const along = (distance % perimeter + perimeter) % perimeter;
  const edge = edges.find(({start, length}) => along < start + length) ?? edges.at(-1);
  const t = (along - edge.start) / edge.length;
  return [edge.x + edge.dx * t + edge.dy * offset / edge.length,
    edge.y + edge.dy * t - edge.dx * offset / edge.length];
}

const medalOutline = measureOutline(rootOutline);

// Follow the edges of opaque pixels. Closed contours capture outer edges
// and counters in the actual glyphs, including changes in the rendered font.
function alphaOutlines(mask) {
  const {width, height} = mask;
  const pixels = mask.getContext("2d").getImageData(0, 0, width, height).data;
  const stride = width + 1;
  const size = Math.max(width, height);
  const outgoing = new Map();
  function isOpaque(x, y) {
    return x >= 0 && x < width && y >= 0 && y < height && pixels[(x + y * width) * 4 + 3] >= 128;
  }
  function edge(from, to) {
    if (!outgoing.has(from)) outgoing.set(from, []);
    outgoing.get(from).push(to);
  }
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      if (!isOpaque(x, y)) continue;
      const corner = x + y * stride;
      if (!isOpaque(x, y - 1)) edge(corner, corner + 1);
      if (!isOpaque(x + 1, y)) edge(corner + 1, corner + 1 + stride);
      if (!isOpaque(x, y + 1)) edge(corner + 1 + stride, corner + stride);
      if (!isOpaque(x - 1, y)) edge(corner + stride, corner);
    }
  }
  const outlines = [];
  while (outgoing.size) {
    const start = outgoing.keys().next().value;
    const points = [];
    let current = start;
    do {
      points.push([current % stride / size, Math.floor(current / stride) / size]);
      const next = outgoing.get(current);
      const destination = next.pop();
      if (!next.length) outgoing.delete(current);
      current = destination;
    } while (current !== start);
    points.push(points[0]);
    if (points.length >= 8) outlines.push(measureOutline(points));
  }
  return outlines;
}

const blueLightning = {
  shadow: "#828dff", arc: "#515efe", channel: "#9ebfff", core: "#f4f8ff",
  reflectionShadow: "#8196ff", reflection: "#8da3ff",
};

export function createLightning(image, {
  mask, tracks = 3, rate = 1, extent = 1, branchStep = 5, intensity = 1, colors = blueLightning,
} = {}) {
  const outlines = mask ? alphaOutlines(mask) : [medalOutline];
  if (!outlines.length) return null;
  const totalLength = outlines.reduce((sum, contour) => sum + contour.perimeter, 0);
  const span = mask ? Math.max(mask.width, mask.height) : 1;
  const width = mask ? mask.width / span : 1;
  const height = mask ? mask.height / span : 1;
  const canvas = document.createElement("canvas");
  const ctx = canvas.getContext("2d");
  const reflection = document.createElement("canvas");
  const light = reflection.getContext("2d");
  if (!ctx || !light) return null;
  const noise = seededNoise(211);

  function bolt(tick, track, amount) {
    let start = (track + .16 + noise(tick, track + 2) * .69) * totalLength / tracks;
    const contour = outlines.find(outline => {
      if (start < outline.perimeter) return true;
      start -= outline.perimeter;
      return false;
    });
    // Small glyph counters need shorter branches to stay close to their edges.
    // Their ignition, pulse and lighting use the same settings as ROOT V.
    const geometry = mask ? Math.min(1, contour.perimeter / .65) : 1;
    const distance = Math.min(contour.perimeter * .55, (.20 + noise(tick, track + 9) * .21) * extent);
    const direction = track === 1 ? -1 : 1;
    const path = new Path2D();
    const branches = new Path2D();
    for (let i = 0; i <= 16; i++) {
      const progress = i / 16 * amount;
      const position = start + distance * progress * direction;
      const offset = Math.sin(Math.PI * progress) * (.006 + .036 * noise(i, tick + 3 * track)) * geometry;
      const [x, y] = outlinePoint(contour, position, offset);
      if (i) path.lineTo(x, y);
      else path.moveTo(x, y);
      if (i > 0 && i <= 10 && i % branchStep === 0) {
        branches.moveTo(x, y);
        branches.lineTo(...outlinePoint(contour, position + direction * .023 * geometry, offset + .013 * geometry * extent));
        branches.lineTo(...outlinePoint(contour, position + direction * .047 * geometry, offset + .027 * geometry * extent));
        branches.lineTo(...outlinePoint(contour, position + direction * .067 * geometry, offset + .019 * geometry * extent));
      }
    }
    return {path, branches};
  }

  return {
    canvas,
    resize(size) {
      canvas.width = reflection.width = Math.round(size * width);
      canvas.height = reflection.height = Math.round(size * height);
      for (const layer of [ctx, light]) {
        layer.setTransform(size, 0, 0, size, 0, 0);
        layer.lineCap = layer.lineJoin = "round";
      }
    },
    draw(time) {
      ctx.clearRect(0, 0, 1, 1);
      light.clearRect(0, 0, 1, 1);
      for (let track = 0; track < tracks; track++) {
        const phase = track * 3 / tracks;
        const clock = time * rate * .36 * (1.12 + phase * .071) + phase * .357 + .07;
        const tick = Math.floor(clock);
        const age = clock - tick;
        const ignition = Math.min(1, age / .105);
        const reach = Math.min(1, age / .070);
        // Let the finished channel hold briefly before the glow recedes.
        const fadeAge = .055 + Math.max(0, age - .16);
        if (fadeAge > .34) continue;
        const peak = Math.exp(-(fadeAge - .055) * 9.5);
        const restrike = Math.exp(-(((fadeAge - .17) * 24) ** 2)) * .52;
        const flash = Math.min(1, ignition * (peak + restrike) * (1 - fadeAge / .34) ** .56);
        const {path, branches} = bolt(tick, track, reach);
        ctx.shadowBlur = Math.max(canvas.width, canvas.height) * .054;
        ctx.shadowColor = colors.shadow;
        ctx.strokeStyle = colors.arc;
        ctx.globalAlpha = Math.min(1, flash * .79 * intensity);
        ctx.lineWidth = .021 * intensity;
        ctx.stroke(path);
        ctx.shadowBlur = 0;
        ctx.strokeStyle = colors.channel;
        ctx.globalAlpha = flash;
        ctx.lineWidth = .008;
        ctx.stroke(path);
        ctx.lineWidth = .0038;
        ctx.stroke(branches);
        ctx.strokeStyle = colors.core;
        ctx.lineWidth = .0036;
        ctx.stroke(path);
        light.shadowBlur = Math.max(canvas.width, canvas.height) * .105;
        light.shadowColor = colors.reflectionShadow;
        light.strokeStyle = colors.reflection;
        light.globalAlpha = flash * .87;
        light.lineWidth = .039;
        light.stroke(path);
      }
      light.globalAlpha = 1;
      light.shadowBlur = 0;
      light.globalCompositeOperation = "destination-in";
      light.drawImage(mask ?? image, 0, 0, width, height);
      light.globalCompositeOperation = "source-over";
      ctx.globalAlpha = 1;
      ctx.globalCompositeOperation = "screen";
      ctx.drawImage(reflection, 0, 0, width, height);
      ctx.globalCompositeOperation = "source-over";
    },
    destroy() { canvas.width = canvas.height = reflection.width = reflection.height = 0; },
  };
}
