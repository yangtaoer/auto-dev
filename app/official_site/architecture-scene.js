// Waypoints were measured on the 1586 × 992 master photograph. Convert once to
// image UVs so a resized image, its crop container and the canvas share one transform.
const PHOTO_WIDTH = 1586, PHOTO_HEIGHT = 992;
const PHOTO_ASPECT = PHOTO_WIDTH / PHOTO_HEIGHT;
const uv = ([x, y]) => [x / PHOTO_WIDTH, y / PHOTO_HEIGHT];
const STAGES = [
  {
    period: 4.9,
    // Follow the cover's front-right rim; the signal reappears below the opaque cover.
    paths: [
      { window: [.04,.47], gain: 1, points: [[790,361],[816,356],[1162,250],[1200,237],[1238,210]] },
      { window: [.51,.77], gain: .8, points: [[1239,300],[1241,441]] },
      { window: [.77,.92], gain: .85, points: [[1241,441],[1216,449],[1196,450],[1168,460]] },
    ],
    ports: [[790,361,.04,.9],[1238,210,.47,.76],[1241,441,.77,1],[1168,460,.92,.60]],
  },
  {
    period: 4.1,
    // Feed the front die pad and fan out to three etched buses across the copper wafer.
    paths: [
      { window: [.04,.30], gain: 1, points: [[790,586],[790,530],[790,526]] },
      { window: [.32,.86], gain: 1, points: [[678,464],[596,435],[562,425],[532,425],[508,416]] },
      { window: [.32,.92], gain: .92, points: [[901,462],[984,434],[1035,434],[1066,423],[1100,420]] },
      { window: [.35,.79], gain: .7, points: [[728,507],[658,531],[658,548],[647,554]] },
    ],
    ports: [[790,586,.04,.66],[790,493,.30,1.2],[508,416,.86,.70],[1100,420,.92,.73]],
  },
  {
    period: 4.6,
    // Return along the base's lit bevel and rise through the aligned left mounting bores.
    paths: [
      { window: [.04,.52], gain: 1, points: [[1275,715],[820,897],[803,904],[790,907],[773,906],[750,897],[299,714],[282,706]] },
      { window: [.52,.62], gain: .75, points: [[282,706],[282,633],[293,626],[322,621]] },
      { window: [.62,.78], gain: .9, points: [[322,621],[325,486]] },
      { window: [.80,.95], gain: .92, points: [[325,444],[330,298]] },
    ],
    ports: [[1275,715,.04,.75],[790,907,.28,.75],[322,621,.62,.75],[326,444,.80,.77],[329,209,.96,1]],
  },
];

const STRIDE = 9;
const FRAME_MS = 1000 / 30;
const MAX_PIXELS = 680000;

const VERTEX = `
  attribute vec2 aPoint;
  attribute vec2 aTangent;
  attribute vec2 aLocal;
  attribute vec3 aStyle;
  uniform vec2 uSize;
  uniform vec2 uBeacon;
  uniform float uWidth;
  varying mediump vec2 vLocal;
  varying mediump vec3 vStyle;
  void main() {
    vec2 point = aPoint, offset;
    if (aStyle.z < 0.) {
      point = uBeacon;
      offset = aLocal * uWidth * 2.05;
    } else if (aStyle.z > 0.) {
      offset = aLocal * uWidth * 2.8 * aStyle.z;
    } else {
      vec2 tangent = normalize(aTangent * uSize);
      offset = vec2(-tangent.y, tangent.x) * aLocal.y * uWidth;
    }
    vec2 uv = point + offset / uSize;
    gl_Position = vec4(2. * uv.x - 1., 1. - 2. * uv.y, 0., 1.);
    vLocal = aLocal;
    vStyle = aStyle;
  }
`;

const FRAGMENT = `
  precision mediump float;
  varying mediump vec2 vLocal;
  varying mediump vec3 vStyle;
  uniform float uPhase;
  uniform float uWeight;
  void main() {
    float delta = uPhase - vStyle.x;
    float opacity;
    float incandescent;
    if (vStyle.z < 0.) {
      float r = length(vLocal);
      float core = 1. - smoothstep(.075, .28, r);
      opacity = .9 * core + .44 * exp(-6. * r * r) * (1. - smoothstep(.75, 1., r));
      incandescent = .35 + .65 * core;
    } else if (vStyle.z > 0.) {
      float r = length(vLocal);
      float ignition = exp(-30. * abs(delta));
      float advance = clamp(delta / .19, 0., 1.);
      float ring = 1. - smoothstep(.022, .080, abs(r - (.16 + .63 * advance)));
      ring *= smoothstep(0., .014, delta) * (1. - advance);
      float pin = 1. - smoothstep(.055, .205, r);
      opacity = pin * (.45 + .52 * ignition) + .48 * ring + .28 * ignition * exp(-9. * r * r);
      incandescent = .48 * pin + .45 * ignition;
    } else {
      float y = abs(vLocal.y);
      float ridge = 1. - smoothstep(.035, .235, y);
      float halo = exp(-5. * y * y) * (1. - smoothstep(.78, 1., y));
      float head = exp(-.5 * (delta / .015) * (delta / .015));
      float tail = exp(-max(0., delta) / .067) * smoothstep(-.006, .013, delta);
      opacity = .24 * ridge + tail * (.52 * ridge + .13 * halo)
              + head * (.68 * ridge + .52 * halo);
      incandescent = (.96 * head + .24 * tail) * (1. - smoothstep(.05, .82, y));
    }
    float a = min(1., opacity * vStyle.y) * uWeight;
    vec3 color = mix(vec3(.96, .55, .255), vec3(1., .955, .77), clamp(incandescent, 0., 1.));
    gl_FragColor = vec4(color * a, a);
  }
`;

function distance(a, b) {
  return Math.hypot((b[0] - a[0]) * PHOTO_ASPECT, b[1] - a[1]);
}

function mixPoint(a, b, t) {
  return [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t];
}

// A small bend at each change of direction keeps the traces on the milled edges.
function roundedPath(points) {
  const result = [points[0]];
  for (let i = 1; i < points.length - 1; i++) {
    const center = points[i];
    const before = distance(center, points[i - 1]);
    const after = distance(center, points[i + 1]);
    const radius = Math.min(.009, .22 * before, .22 * after);
    if (!radius) continue;
    const entry = mixPoint(center, points[i - 1], radius / before);
    const exit = mixPoint(center, points[i + 1], radius / after);
    result.push(entry);
    for (let step = 1; step <= 4; step++) {
      const t = step / 4;
      result.push(mixPoint(mixPoint(entry, center, t), mixPoint(center, exit, t), t));
    }
  }
  result.push(points[points.length - 1]);
  return result;
}

function addTrace(vertices, path) {
  const chain = roundedPath(path.points.map(uv));
  const lengths = [0];
  for (let i = 1; i < chain.length; i++) lengths.push(lengths[i - 1] + distance(chain[i - 1], chain[i]));
  const total = lengths[lengths.length - 1];
  if (!total) return;
  const edges = chain.map((p, i) => {
    const a = chain[Math.max(0, i - 1)], b = chain[Math.min(i + 1, chain.length - 1)];
    const dx = b[0] - a[0], dy = b[1] - a[1];
    const phase = path.window[0] + (path.window[1] - path.window[0]) * lengths[i] / total;
    const edge = (side) => [p[0],p[1], dx,dy, 0,side, phase,path.gain,0];
    return [edge(-1), edge(1)];
  });
  for (let i = 1; i < edges.length; i++) {
    const [a, b] = edges[i - 1], [c, d] = edges[i];
    vertices.push(...a, ...b, ...c, ...c, ...b, ...d);
  }
  return { chain, lengths, total, window: path.window, gain: path.gain };
}

function buildTraces() {
  const vertices = [];
  const tracks = [];
  const corners = [[-1,-1],[1,-1],[-1,1],[-1,1],[1,-1],[1,1]];
  const ranges = STAGES.map((stage) => {
    const first = vertices.length / STRIDE;
    tracks.push(stage.paths.map(path => addTrace(vertices, path)).filter(Boolean));
    for (const [x,y,phase,radius] of stage.ports) {
      for (const [u,v] of corners) {
        vertices.push(x/PHOTO_WIDTH,y/PHOTO_HEIGHT, 0,0, u,v, phase,1,radius);
      }
    }
    return [first, vertices.length / STRIDE - first];
  });
  const beacon = vertices.length / STRIDE;
  for (const [u,v] of corners) vertices.push(0,0, 0,0, u,v, 0,1,-1);
  return { data: new Float32Array(vertices), ranges, tracks, beacon };
}

function drawBeacons(gl, uniforms, geometry, stage, phase, weight) {
  for (const track of geometry.tracks[stage]) {
    const [from, to] = track.window;
    if (phase < from || phase > to) continue;
    const distance = track.total * (phase - from) / (to - from);
    let i = 1;
    while (i + 1 < track.lengths.length && track.lengths[i] < distance) i++;
    const fraction = (distance - track.lengths[i - 1]) / (track.lengths[i] - track.lengths[i - 1]);
    const point = mixPoint(track.chain[i - 1], track.chain[i], fraction);
    const intensity = Math.min(1, (phase - from) / .012, (to - phase) / .012);
    gl.uniform2f(uniforms.beacon, point[0], point[1]);
    gl.uniform1f(uniforms.weight, weight * intensity * track.gain);
    gl.drawArrays(gl.TRIANGLES, geometry.beacon, 6);
  }
}

function prepare(gl, geometry) {
  const program = gl.createProgram();
  const buffer = gl.createBuffer();
  const shaders = [];
  try {
    if (!program || !buffer) throw new Error("Architecture scene allocation failed");
    for (const [kind, source] of [[gl.VERTEX_SHADER, VERTEX],[gl.FRAGMENT_SHADER, FRAGMENT]]) {
      const shader = gl.createShader(kind);
      if (!shader) throw new Error("Architecture shader allocation failed");
      shaders.push(shader);
      gl.shaderSource(shader, source);
      gl.compileShader(shader);
      if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(shader));
      gl.attachShader(program, shader);
    }
    gl.linkProgram(program);
    if (!gl.getProgramParameter(program, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(program));
    gl.useProgram(program);
    gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
    gl.bufferData(gl.ARRAY_BUFFER, geometry.data, gl.STATIC_DRAW);
    for (const [name, size, offset] of [["aPoint",2,0], ["aTangent",2,2], ["aLocal",2,4], ["aStyle",3,6]]) {
      const attribute = gl.getAttribLocation(program, name);
      gl.enableVertexAttribArray(attribute);
      gl.vertexAttribPointer(attribute, size, gl.FLOAT, false, STRIDE * 4, offset * 4);
    }
    gl.clearColor(0, 0, 0, 0);
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
    if (gl.getError() !== gl.NO_ERROR) throw new Error("Architecture geometry unavailable");
    return {
      size: gl.getUniformLocation(program, "uSize"), width: gl.getUniformLocation(program, "uWidth"),
      phase: gl.getUniformLocation(program, "uPhase"), weight: gl.getUniformLocation(program, "uWeight"),
      beacon: gl.getUniformLocation(program, "uBeacon"),
    };
  } catch (error) {
    if (buffer) gl.deleteBuffer(buffer);
    if (program) gl.deleteProgram(program);
    throw error;
  } finally {
    shaders.forEach(shader => gl.deleteShader(shader));
  }
}

export function createArchitectureScene(canvas) {
  let gl, geometry, uniforms;
  try {
    gl = canvas.getContext("webgl", {
      alpha: true, premultipliedAlpha: true, antialias: false, preserveDrawingBuffer: false,
      depth: false, stencil: false, powerPreference: "low-power",
    });
    if (!gl) return null;
    geometry = buildTraces();
    uniforms = prepare(gl, geometry);
  } catch {
    return null;
  }

  let stage = 0, active = false, frame = 0, last = null;
  let needsSize = true, pixelRatio = 0;
  const phases = [.08,.08,.08];
  const weights = [1,0,0];

  function fit() {
    const width = canvas.clientWidth, height = canvas.clientHeight;
    if (!width || !height) return false;
    pixelRatio = window.devicePixelRatio || 1;
    const dpr = Math.min(pixelRatio, 1.6, Math.sqrt(MAX_PIXELS / (width * height)));
    const w = Math.max(1, Math.floor(width * dpr)), h = Math.max(1, Math.floor(height * dpr));
    if (canvas.width !== w) canvas.width = w;
    if (canvas.height !== h) canvas.height = h;
    gl.viewport(0, 0, gl.drawingBufferWidth, gl.drawingBufferHeight);
    gl.uniform2f(uniforms.size, width, height);
    gl.uniform1f(uniforms.width, Math.max(2.8, Math.min(5.1, width / 172)));
    needsSize = false;
    return true;
  }

  function wake() {
    if (active && uniforms && !frame) frame = requestAnimationFrame(render);
  }

  function render(now) {
    frame = 0;
    if (!active || !uniforms || gl.isContextLost()) return;
    const elapsed = last === null ? 0 : now - last;
    if (last !== null && elapsed < FRAME_MS - .65 && !needsSize) { wake(); return; }
    if ((needsSize || pixelRatio !== (window.devicePixelRatio || 1)) && !fit()) return;
    last = now;
    const dt = Math.min(.10, elapsed / 1000);
    gl.clear(gl.COLOR_BUFFER_BIT);
    for (let i = 0; i < STAGES.length; i++) {
      const target = i === stage ? 1 : 0;
      weights[i] += (target - weights[i]) * (1 - Math.exp(-11 * dt));
      if (Math.abs(weights[i] - target) < .007) weights[i] = target;
      if (!weights[i]) continue;
      phases[i] = (phases[i] + dt / STAGES[i].period) % 1;
      gl.uniform1f(uniforms.phase, phases[i]);
      gl.uniform1f(uniforms.weight, weights[i]);
      gl.drawArrays(gl.TRIANGLES, ...geometry.ranges[i]);
      drawBeacons(gl, uniforms, geometry, i, phases[i], weights[i]);
    }
    if (!canvas.dataset.ready && !gl.isContextLost() && gl.getError() === gl.NO_ERROR) {
      canvas.dataset.ready = "true";
    }
    wake();
  }

  function cancel() {
    cancelAnimationFrame(frame);
    frame = 0;
    last = null;
  }
  function resize() { needsSize = true; wake(); }
  if ("ResizeObserver" in window) new ResizeObserver(resize).observe(canvas);
  else window.addEventListener("resize", resize, { passive: true });

  canvas.addEventListener("webglcontextlost", event => {
    event.preventDefault();
    cancel();
    uniforms = null;
    delete canvas.dataset.ready;
  });
  canvas.addEventListener("webglcontextrestored", () => {
    try { uniforms = prepare(gl, geometry); } catch { return; }
    resize();
  });

  return {
    setActive(value) {
      if (active === value) return;
      active = value;
      if (active) resize();
      else cancel();
    },
    setStage(next) {
      if (!Number.isInteger(next) || next < 0 || next >= STAGES.length || next === stage) return;
      stage = next;
      phases[stage] = .055;
      if (!active) {
        weights.fill(0);
        weights[stage] = 1;
        // The old path is no longer a valid still for the newly selected part.
        delete canvas.dataset.ready;
      }
      wake();
    },
  };
}
