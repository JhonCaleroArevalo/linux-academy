import {createBaseFire, createCanvasEffects, createLightning} from "./rank-vfx-canvas.js";
import {quadVertex, medalFragment, emberVertex, emberFragment} from "./rank-vfx-shaders.js";

const frames = new Set();
let frameRequest = 0;

function tick(now) {
  frameRequest = 0;
  for (const paint of frames) paint(now);
  if (frames.size) frameRequest = requestAnimationFrame(tick);
}

function addFrame(paint) {
  frames.add(paint);
  if (!frameRequest) frameRequest = requestAnimationFrame(tick);
}

function removeFrame(paint) {
  frames.delete(paint);
  if (!frames.size && frameRequest) {
    cancelAnimationFrame(frameRequest);
    frameRequest = 0;
  }
}

function outlineMask(host, source) {
  const bounds = host.getBoundingClientRect();
  if (!bounds.width || !bounds.height) return null;
  // Match the canvas inset so branches and glow can extend past the art.
  const padding = 8;
  const width = bounds.width + 2 * padding;
  const height = bounds.height + 2 * padding;
  const scale = Math.min(192 / Math.max(width, height), Math.min(1.15, devicePixelRatio));
  const mask = document.createElement("canvas");
  mask.width = Math.max(1, Math.round(width * scale));
  mask.height = Math.max(1, Math.round(height * scale));
  const ctx = mask.getContext("2d");
  if (!ctx) return null;
  ctx.scale(scale, scale);
  ctx.translate(padding, padding);
  const art = source.getBoundingClientRect();
  if (source instanceof HTMLImageElement) {
    if (!source.complete || !source.naturalWidth) return null;
    ctx.drawImage(source, art.left - bounds.left, art.top - bounds.top, art.width, art.height);
  } else {
    const style = getComputedStyle(source);
    ctx.font = `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
    const metrics = ctx.measureText(source.textContent);
    const baseline = (bounds.height + metrics.fontBoundingBoxAscent - metrics.fontBoundingBoxDescent) / 2;
    ctx.fillStyle = style.color;
    ctx.fillText(source.textContent, art.left - bounds.left, baseline);
  }
  return mask;
}

export function watchOutlineLightning(host, source, activeAttribute, profile) {
  const motion = matchMedia("(prefers-reduced-motion: reduce)");
  let visible = false;
  let previous;
  let elapsed = 0;
  let effect;
  const interval = 1000 / 30;

  function paint(now) {
    const delta = previous === undefined ? interval : now - previous;
    if (delta < interval - 1) return;
    previous = now;
    elapsed += Math.min(delta, 80) / 1000;
    effect.draw(elapsed);
  }

  function stop() {
    removeFrame(paint);
    previous = undefined;
    elapsed = 0;
    effect?.destroy();
    effect?.canvas.remove();
    effect = undefined;
  }

  function sync() {
    if (!visible || document.hidden || motion.matches ||
        (activeAttribute && host.getAttribute(activeAttribute) !== "true")) {
      stop();
      return;
    }
    if (effect) return;
    const mask = outlineMask(host, source);
    if (!mask) return;
    effect = createLightning(null, {mask, ...profile});
    if (!effect) return;
    effect.resize(Math.max(mask.width, mask.height));
    effect.canvas.className = "outline-electricity";
    effect.canvas.setAttribute("aria-hidden", "true");
    host.append(effect.canvas);
    addFrame(paint);
  }

  let disposed = false;
  const intersection = new IntersectionObserver(([entry]) => {
    if (disposed) return;
    visible = entry.isIntersecting;
    sync();
  });
  const resize = new ResizeObserver(() => {
    if (disposed) return;
    stop();
    sync();
  });
  intersection.observe(host);
  resize.observe(host);
  const mutation = activeAttribute ? new MutationObserver(sync) : null;
  mutation?.observe(host, {attributeFilter: [activeAttribute]});
  if (source instanceof HTMLImageElement) source.addEventListener("load", sync);
  else document.fonts.ready.then(() => { if (!disposed) sync(); });
  motion.addEventListener("change", sync);
  document.addEventListener("visibilitychange", sync);
  return () => {
    disposed = true;
    visible = false;
    intersection.disconnect();
    resize.disconnect();
    mutation?.disconnect();
    source.removeEventListener("load", sync);
    motion.removeEventListener("change", sync);
    document.removeEventListener("visibilitychange", sync);
    stop();
  };
}

function compile(gl, type, source) {
  const shader = gl.createShader(type);
  gl.shaderSource(shader, source);
  gl.compileShader(shader);
  if (gl.getShaderParameter(shader, gl.COMPILE_STATUS)) return shader;
  gl.deleteShader(shader);
  throw new Error("Rank medal shader compilation failed.");
}

function program(gl, vertexSource, fragmentSource, names) {
  const program = gl.createProgram();
  const vertex = compile(gl, gl.VERTEX_SHADER, vertexSource);
  gl.attachShader(program, vertex);
  gl.deleteShader(vertex);
  const fragment = compile(gl, gl.FRAGMENT_SHADER, fragmentSource);
  gl.attachShader(program, fragment);
  gl.deleteShader(fragment);
  gl.linkProgram(program);
  if (!gl.getProgramParameter(program, gl.LINK_STATUS)) throw new Error("Rank medal shader linking failed.");
  return {program, uniforms: Object.fromEntries(names.map(name => [name, gl.getUniformLocation(program, name)]))};
}

function createQuad(gl, image, visual) {
  const {program: pass, uniforms: u} = program(gl, quadVertex, medalFragment,
    ["medal", "strength", "auraColor", "smokeColor", "eyeColor", "eyeCore", "leftEye", "rightEye",
      "socketEyes", "time", "seed"]);
  const vao = gl.createVertexArray();
  const vertices = gl.createBuffer();
  const texture = gl.createTexture();
  gl.bindVertexArray(vao);
  gl.bindBuffer(gl.ARRAY_BUFFER, vertices);
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
  gl.enableVertexAttribArray(0);
  gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
  gl.bindTexture(gl.TEXTURE_2D, texture);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, image);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
  gl.generateMipmap(gl.TEXTURE_2D);
  gl.useProgram(pass);
  gl.uniform1i(u.medal, 0);
  gl.uniform4fv(u.strength, visual.intensity);
  gl.uniform3fv(u.auraColor, visual.aura);
  gl.uniform3fv(u.smokeColor, visual.smoke);
  gl.uniform1i(u.socketEyes, Number(Boolean(visual.socketEyes)));
  if (visual.eyes) {
    gl.uniform3fv(u.eyeColor, visual.eyeColor);
    gl.uniform3fv(u.eyeCore, visual.eyeCore ?? [1, .94, .87]);
    gl.uniform4fv(u.leftEye, visual.eyes[0]);
    gl.uniform4fv(u.rightEye, visual.eyes[1]);
  }
  gl.uniform1f(u.seed, visual.seed);
  return {
    draw(time) {
      gl.useProgram(pass);
      gl.bindVertexArray(vao);
      gl.uniform1f(u.time, time);
      gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
    },
    destroy() {
      gl.deleteVertexArray(vao);
      gl.deleteBuffer(vertices);
      gl.deleteTexture(texture);
      gl.deleteProgram(pass);
    },
  };
}

function createSparks(visual, compact) {
  const strength = visual.embers ?? visual.intensity[2];
  if (!strength) return null;
  let state = visual.seed;
  const random = () => {
    state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
    return state / 4294967296;
  };
  const count = Math.ceil((compact ? 10 : 38) * strength);
  const [x, y] = visual.base;
  const sparks = Array.from({length: count}, () => ({
    startX: x + (random() - .5) * visual.spread, startY: y + (random() - .5) * .047,
    phase: random(), lifetime: .72 + random() * 1.5, wander: random() * 10,
    drift: (random() - .5) * (.37 + .52 * strength),
    rise: .08 + random() * (.09 + strength * .25), size: .55 + random() ** 2 * 1.2,
    brightness: .74 + random() * .25,
  }));
  function draw(time, emit) {
    for (const spark of sparks) {
      const age = (time / spark.lifetime + spark.phase) % 1;
      const rise = age * (1.25 - .25 * age);
      const bend = spark.wander + age * 6;
      const wind = Math.sin(bend) * .037 * age;
      emit(spark.startX + spark.drift * age + wind, spark.startY - spark.rise * rise,
        spark.size * (1 - .45 * age), spark.drift * 2 + Math.cos(bend) * .33,
        Math.min(age * 9, 1) * (1 - age) ** 1.19 * spark.brightness, (1 - age) * .81);
    }
  }
  return {count, draw};
}

function createEmbers(gl, visual, field) {
  if (!field) return null;
  const {count} = field;
  const data = new Float32Array(count * 6);
  const {program: pass, uniforms: u} = program(gl, emberVertex, emberFragment, ["heatColor", "medal", "size"]);
  const vao = gl.createVertexArray();
  const vertices = gl.createBuffer();
  gl.bindVertexArray(vao);
  gl.bindBuffer(gl.ARRAY_BUFFER, vertices);
  gl.bufferData(gl.ARRAY_BUFFER, data.byteLength, gl.DYNAMIC_DRAW);
  for (let i = 0; i < 3; i++) {
    gl.enableVertexAttribArray(i);
    gl.vertexAttribPointer(i, 2, gl.FLOAT, false, 24, i * 8);
  }
  gl.useProgram(pass);
  gl.uniform1i(u.medal, 0);
  gl.uniform3fv(u.heatColor, visual.heat);
  let index = 0;
  let pixels = 0;
  function emit(x, y, size, angle, opacity, temperature) {
    data[index++] = x;
    data[index++] = y;
    data[index++] = Math.max(2, pixels * .082 * size);
    data[index++] = angle;
    data[index++] = opacity;
    data[index++] = temperature;
  }
  return {
    draw(time, width) {
      index = 0;
      pixels = width;
      field.draw(time, emit);
      gl.useProgram(pass);
      gl.bindVertexArray(vao);
      gl.bindBuffer(gl.ARRAY_BUFFER, vertices);
      gl.bufferSubData(gl.ARRAY_BUFFER, 0, data);
      gl.drawArrays(gl.POINTS, 0, count);
    },
    destroy() {
      gl.deleteVertexArray(vao);
      gl.deleteBuffer(vertices);
      gl.deleteProgram(pass);
    },
  };
}

function createWebGLEffects(image, visual, field, contextLost) {
  const canvas = document.createElement("canvas");
  let gl;
  try {
    gl = canvas.getContext("webgl2", {
      alpha: true, premultipliedAlpha: true, antialias: false, depth: false, stencil: false,
      failIfMajorPerformanceCaveat: true, powerPreference: "low-power",
    });
  } catch {
    return null;
  }
  if (!gl) return null;
  const release = gl.getExtension("WEBGL_lose_context");
  let quad, embers;
  function destroy() {
    canvas.removeEventListener("webglcontextlost", contextLost);
    if (!gl.isContextLost()) {
      quad?.destroy();
      embers?.destroy();
      release?.loseContext();
    }
  }

  try {
    quad = createQuad(gl, image, visual);
    embers = createEmbers(gl, visual, field);
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
  } catch {
    destroy();
    return null;
  }
  canvas.addEventListener("webglcontextlost", contextLost);
  return {
    canvas, kind: "webgl2", destroy,
    resize(size) {
      canvas.width = canvas.height = size;
      gl.viewport(0, 0, size, size);
    },
    draw(time) {
      gl.clear(gl.COLOR_BUFFER_BIT);
      quad.draw(time);
      embers?.draw(time, canvas.width);
    },
  };
}

export function renderMedal(host, image, visual, preferCanvas, useCanvasNextTime) {
  const compact = host.classList.contains("rank-medal-compact");
  const interval = compact ? 1000 / 24 : 1000 / 30;
  const field = createSparks(visual, compact);
  let width, before, size = 0, elapsed = 0;
  let resolutionScale = 1, sampleMs = 0, sampleFrames = 0;
  let surface;
  const layers = [];

  function attach(next) {
    surface = next;
    if (!next) return;
    next.canvas.setAttribute("aria-hidden", "true");
    next.canvas.className = "rank-atmosphere";
    host.prepend(next.canvas);
  }

  function releaseSurface() {
    if (!surface) return;
    surface.destroy();
    surface.canvas.remove();
    surface = null;
    delete host.dataset.vfx;
    delete host.dataset.renderer;
  }

  function contextLost() {
    useCanvasNextTime();
    releaseSurface();
    size = 0;
    attach(canvasEffects());
    if (!surface) pause();
  }

  function canvasEffects() {
    return createCanvasEffects(image, visual, compact, field?.draw);
  }

  function pause() {
    before = undefined;
    sampleMs = sampleFrames = 0;
    removeFrame(paint);
  }

  function paint(now) {
    if (!width || !surface) return;
    const delta = before === undefined ? interval : now - before;
    if (delta < interval - 1) return;
    before = now;
    elapsed += Math.min(delta, 80) / 1000;
    sampleMs += delta;
    sampleFrames++;
    if (sampleMs >= 900) {
      const cadence = sampleMs / sampleFrames;
      if (cadence > interval * 1.26) resolutionScale = Math.max(.53, resolutionScale * .79);
      else if (cadence <= interval * 1.035) resolutionScale = Math.min(1, resolutionScale + .06);
      sampleMs = sampleFrames = 0;
    }
    const budget = Math.min(surface.kind === "webgl2" ? 160 : 192, width * Math.min(1.15, devicePixelRatio));
    const pixels = Math.round(Math.max(Math.min(28, budget), budget * resolutionScale));
    if (pixels !== size) {
      size = pixels;
      surface.resize(pixels);
      for (const layer of layers) layer.resize(pixels);
    }
    surface.draw(elapsed);
    for (const layer of layers) layer.draw(elapsed);
    if (host.dataset.renderer !== surface.kind) {
      host.dataset.renderer = surface.kind;
      host.dataset.vfx = "painted";
    }
  }

  function resume() {
    if (!surface || frames.has(paint)) return;
    addFrame(paint);
  }

  const gpu = preferCanvas ? null : createWebGLEffects(image, visual, field, contextLost);
  if (!gpu) useCanvasNextTime();
  attach(gpu ?? canvasEffects());
  if (!surface) return null;
  function addLayer(layer, className) {
    if (!layer) return;
    layer.canvas.setAttribute("aria-hidden", "true");
    layer.canvas.className = className;
    host.append(layer.canvas);
    layers.push(layer);
  }
  if (visual.intensity[2]) addLayer(createBaseFire(image, visual, compact), "rank-base-fire");
  if (visual.lightning) addLayer(createLightning(image), "rank-electricity");
  const resize = new ResizeObserver(([entry]) => { width = entry.contentRect.width; });
  resize.observe(host);
  return {
    resume, pause,
    destroy() {
      pause();
      resize.disconnect();
      releaseSurface();
      for (const layer of layers) {
        layer.destroy();
        layer.canvas.remove();
      }
    },
  };
}
