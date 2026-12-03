const TAU = Math.PI * 2;
const SEGMENTS = 224;

// Cross-section of a metal band with a crowned face and a rounded, milled lip.
// The first coordinate spans the face; the second is the thickness in model units.
const PROFILE = [
  [-1, 0], [-.996, .028], [-.978, .048], [-.94, .060],
  [-.76, .078], [-.38, .101], [0, .109], [.38, .101],
  [.76, .078], [.94, .060], [.978, .048], [.996, .028],
  [1, 0], [.996, -.028], [.975, -.046], [.92, -.054],
  [.50, -.060], [0, -.063], [-.50, -.060], [-.92, -.054],
  [-.975, -.046], [-.996, -.028],
];

function unit(x, y, z) {
  const length = Math.hypot(x, y, z) || 1;
  return [x / length, y / length, z / length];
}

function cross(a, b) {
  return [
    a[1] * b[2] - a[2] * b[1],
    a[2] * b[0] - a[0] * b[2],
    a[0] * b[1] - a[1] * b[0],
  ];
}

function frameAt(t) {
  const s = Math.sin(t), c = Math.cos(t);
  const s2 = Math.sin(2 * t), c2 = Math.cos(2 * t);
  const center = [1.74 * s, .87 * s2 * (1 - .11 * s) - .065 * s, .58 * c + .07 * s2];
  const tangent = unit(1.74 * c, .87 * (2 * c2 * (1 - .11 * s) - .11 * s2 * c) - .065 * c, -.58 * s + .14 * c2);
  const side = unit(-tangent[1], tangent[0], 0);
  const depth = cross(tangent, side);
  const twist = t + .32 + .33 * Math.sin(2 * t - .4) - .30 * Math.cos(t + .15);
  const radius = .295 + .036 * Math.cos(t + .3);
  const ct = Math.cos(twist), st = Math.sin(twist);
  const across = side.map((value, i) => radius * (value * ct + depth[i] * st));
  const outward = side.map((value, i) => depth[i] * ct - value * st);
  return { center, across, outward };
}

function pointOnBand(frame, width, height) {
  return frame.center.map((value, i) => value + frame.across[i] * width + frame.outward[i] * height);
}

function ribbonGeometry() {
  const count = PROFILE.length;
  const vertices = new Float32Array((SEGMENTS + 1) * count * 12);
  const indices = new Uint16Array(SEGMENTS * count * 6);
  let vertex = 0, index = 0;
  for (let i = 0; i <= SEGMENTS; i++) {
    const t = TAU * i / SEGMENTS;
    const frame = frameAt(t);
    const before = frameAt(t - .002);
    const after = frameAt(t + .002);
    const ring = PROFILE.map(([s, h]) => pointOnBand(frame, s, h));
    for (let j = 0; j < count; j++) {
      const [s, h] = PROFILE[j];
      const p = ring[j];
      const next = (j + 1) % count;
      const prev = (j + count - 1) % count;
      const into = unit(p[0] - ring[prev][0], p[1] - ring[prev][1], p[2] - ring[prev][2]);
      const out = unit(ring[next][0] - p[0], ring[next][1] - p[1], ring[next][2] - p[2]);
      const p0 = pointOnBand(before, s, h), p1 = pointOnBand(after, s, h);
      const along = p1.map((value, k) => value - p0[k]);
      const around = into.map((value, k) => value + out[k]);
      const normal = unit(...cross(along, around));
      vertices.set([...p, ...normal, i / SEGMENTS, s, h / .109, ...unit(...along)], vertex);
      vertex += 12;
      if (i === SEGMENTS) continue;
      const a = i * count + j, b = i * count + next;
      indices.set([a, a + count, b, b, a + count, b + count], index);
      index += 6;
    }
  }
  return { vertices, indices };
}

const VERTEX = `
  attribute vec3 aPosition;
  attribute vec3 aNormal;
  attribute vec3 aSurface;
  attribute vec3 aTangent;
  uniform mat3 uRotation;
  uniform vec2 uScale;
  uniform mediump float uMirror;
  uniform mediump float uFloor;
  varying mediump vec3 vNormal;
  varying mediump vec3 vPosition;
  varying mediump vec3 vSurface;
  varying mediump vec3 vTangent;

  void main() {
    vec3 p = uRotation * aPosition;
    vPosition = p;
    vNormal = uRotation * aNormal;
    vSurface = aSurface;
    vTangent = uRotation * aTangent;
    // The real object and its soft reflection share the same perspective.
    if (uMirror > .5) p.y = uFloor - .68 * (p.y - uFloor);
    p.y += .09;
    gl_Position = vec4(p.xy * uScale, -.15 * p.z, 1. - p.z / 7.);
  }
`;

const FRAGMENT = `
  #ifdef GL_FRAGMENT_PRECISION_HIGH
  precision highp float;
  #else
  precision mediump float;
  #endif

  varying mediump vec3 vNormal;
  varying mediump vec3 vPosition;
  varying mediump vec3 vSurface;
  varying mediump vec3 vTangent;
  uniform sampler2D uBrushing;
  uniform vec2 uLightTurn;
  uniform vec2 uTraces;
  uniform mediump float uMirror;
  uniform mediump float uFloor;

  float softbox(vec3 ray, vec3 direction, vec2 spread) {
    vec3 forward = normalize(direction);
    vec3 across = normalize(vec3(forward.z, 0., -forward.x));
    vec3 up = cross(forward, across);
    float z = dot(ray, forward);
    vec2 uv = vec2(dot(ray, across), dot(ray, up)) / (max(z, .08) * spread);
    float radius = dot(uv, uv);
    return (.76 * exp2(-1.7 * radius) + .24 * exp2(-.46 * radius)) * smoothstep(.05,.24,z);
  }

  vec3 studio(vec3 ray) {
    // Long, narrow strip lights and broad neutral cards produce different
    // reflections on the face, chamfer and graphite underside of the band.
    ray.xz = vec2(uLightTurn.x * ray.x + uLightTurn.y * ray.z,
                   uLightTurn.x * ray.z - uLightTurn.y * ray.x);
    vec3 light = mix(vec3(.023,.019,.021), vec3(.16,.175,.195), .5 + .5 * ray.y);
    light += vec3(.28,.27,.27) * pow(max(dot(ray, normalize(vec3(-.48,.63,.61))), 0.), 2.);
    light += vec3(2.7,2.57,2.44) * softbox(ray, vec3(-.49,.68,.59), vec2(.95,.32));
    light += vec3(1.95,2.,2.12) * softbox(ray, vec3(.64,.27,.68), vec2(.27,.82));
    light += vec3(1.91,1.,.62) * softbox(ray, vec3(-.72,-.37,.58), vec2(.18,.98));
    light += vec3(1.45,1.54,1.68) * softbox(ray, vec3(.26,.60,-.76), vec2(.79,.30));
    return light;
  }

  float tracer(float coordinate, float phase) {
    float d = fract(phase - coordinate + .5) - .5;
    float head = 1. - smoothstep(0., .023, abs(d));
    float tail = (1. - smoothstep(0., .12, max(0., d))) * smoothstep(-.008, .014, d);
    return head + .43 * tail;
  }

  void main() {
    vec3 n = normalize(vNormal);
    float u = vSurface.x, w = vSurface.y;
    vec3 tangent = normalize(vTangent);
    vec3 across = normalize(cross(tangent, n));
    float grain = texture2D(uBrushing, vec2(5. * u + .12 * w, 1.1 * w)).r - .5;
    n = normalize(n + across * (.042 * grain));
    vec3 view = normalize(vec3(0., 0., 7.) - vPosition);
    vec3 r = reflect(-view, n);
    float copper = smoothstep(-.52, .49, vSurface.z);
    float bevel = smoothstep(.905,.993,abs(w));
    float facet = .5 + .5 * sin(6.28318 * (3. * u + .12));

    vec3 base = mix(vec3(.021,.024,.029), mix(vec3(.56,.105,.035), vec3(.73,.166,.057),facet), copper);
    vec3 metal = mix(vec3(.26,.29,.32), vec3(.93,.29,.093), copper);
    metal = mix(metal, vec3(.89,.46,.235), bevel * .78);
    float fresnel = pow(1. - clamp(dot(n, view),0.,1.), 4.);
    metal = mix(metal, vec3(.91,.87,.79), fresnel * .72);
    vec3 keyLight = normalize(vec3(-.45,.72,.52));
    float key = max(dot(n, keyLight), 0.);
    vec3 halfVector = normalize(view + keyLight);
    vec2 brushLobe = vec2(dot(halfVector, tangent) / .55, dot(halfVector, across) / .21);
    float anisotropic = exp2(-dot(brushLobe,brushLobe)) * key;
    vec3 color = base * (.09 + .29 * key)
               + metal * (studio(r) + .46 * anisotropic) * (1. + grain * .31);
    color *= 1. + grain * .135;
    float segment = abs(fract(5. * u + .045 + .5) - .5);
    color *= mix(.77, 1., smoothstep(0., .0038, segment));
    float inlay = 1. - smoothstep(.002,.017,abs(w + .78));
    color *= 1. - .27 * inlay * copper;

    float lipA = 1. - smoothstep(.025,.11,abs(w - .90));
    float lipB = 1. - smoothstep(.015,.072,abs(w + .91));
    float phase = abs(fract(u - uTraces.x + .5) - .5);
    vec2 spot = vec2(phase / .012, (w - .88) / .22);
    float glow = exp2(-dot(spot, spot));
    color += vec3(3.1,1.26,.43) * lipA * tracer(u, uTraces.x);
    color += vec3(5.6,3.3,1.5) * glow;
    color += vec3(1.13,.69,.38) * lipB * tracer(1. - u, uTraces.y);

    // Gentle filmic compression leaves room for bright copper highlights.
    color = pow(1. - exp(-1.03 * color), vec3(.45455));
    float opacity = 1.;
    if (uMirror > .5) {
      opacity = .14 * (1. - smoothstep(.015,.60,abs(vPosition.y - uFloor)));
      color *= vec3(.80,.69,.59);
    }
    gl_FragColor = vec4(color * opacity, opacity);
  }
`;

function makeProgram(gl) {
  const program = gl.createProgram();
  const shaders = [];
  if (!program) throw new Error("WebGL program allocation failed");
  try {
    for (const [type, source] of [[gl.VERTEX_SHADER, VERTEX], [gl.FRAGMENT_SHADER, FRAGMENT]]) {
      const shader = gl.createShader(type);
      if (!shader) throw new Error("WebGL shader allocation failed");
      shaders.push(shader);
      gl.shaderSource(shader, source);
      gl.compileShader(shader);
      if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(shader));
      gl.attachShader(program, shader);
    }
    gl.linkProgram(program);
    if (!gl.getProgramParameter(program, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(program));
    return program;
  } catch (error) {
    gl.deleteProgram(program);
    throw error;
  } finally {
    shaders.forEach(shader => gl.deleteShader(shader));
  }
}

function brushTexture(gl) {
  // A seamless, mipmapped grain stays attached to the metal during movement.
  let seed = 14731;
  const noise = () => {
    seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
    return seed / 4294967296;
  };
  const size = 128;
  const pixels = new Uint8Array(size * size);
  for (let y = 0; y < size; y++) {
    const line = 50 + 148 * noise();
    for (let x = 0; x < size; x++) pixels[y * size + x] = line + 32 * noise();
  }
  const texture = gl.createTexture();
  if (!texture) throw new Error("WebGL texture allocation failed");
  gl.bindTexture(gl.TEXTURE_2D, texture);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.LUMINANCE, size, size, 0, gl.LUMINANCE, gl.UNSIGNED_BYTE, pixels);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
  gl.generateMipmap(gl.TEXTURE_2D);
  return texture;
}

function prepare(gl, mesh) {
  const program = makeProgram(gl);
  const vertex = gl.createBuffer(), index = gl.createBuffer();
  let brush;
  try {
    if (!vertex || !index) throw new Error("WebGL buffer allocation failed");
    gl.useProgram(program);
    gl.bindBuffer(gl.ARRAY_BUFFER, vertex);
    gl.bufferData(gl.ARRAY_BUFFER, mesh.vertices, gl.STATIC_DRAW);
    gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, index);
    gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, mesh.indices, gl.STATIC_DRAW);
    for (const [i, name] of ["aPosition", "aNormal", "aSurface", "aTangent"].entries()) {
      const location = gl.getAttribLocation(program, name);
      gl.enableVertexAttribArray(location);
      gl.vertexAttribPointer(location, 3, gl.FLOAT, false, 48, i * 12);
    }
    gl.activeTexture(gl.TEXTURE0);
    brush = brushTexture(gl);
    gl.uniform1i(gl.getUniformLocation(program, "uBrushing"), 0);
    gl.clearColor(0, 0, 0, 0);
    gl.enable(gl.DEPTH_TEST);
    // The nearest reflected fragment writes its own premultiplied alpha.
    // Accumulating translucent back faces would expose the triangle order.
    gl.disable(gl.BLEND);
    const uniforms = {};
    for (const name of ["Rotation", "Scale", "LightTurn", "Traces", "Mirror", "Floor"]) {
      uniforms[name] = gl.getUniformLocation(program, "u" + name);
    }
    if (gl.getError() !== gl.NO_ERROR) throw new Error("WebGL resources unavailable");
    return uniforms;
  } catch (error) {
    gl.deleteProgram(program);
    if (vertex) gl.deleteBuffer(vertex);
    if (index) gl.deleteBuffer(index);
    if (brush) gl.deleteTexture(brush);
    throw error;
  }
}

function rotate(matrix, pitch, yaw, roll) {
  const sx = Math.sin(pitch), cx = Math.cos(pitch);
  const sy = Math.sin(yaw), cy = Math.cos(yaw);
  const sz = Math.sin(roll), cz = Math.cos(roll);
  matrix.set([
    cz * cy, sz * cy, -sy,
    cz * sy * sx - sz * cx, sz * sy * sx + cz * cx, cy * sx,
    cz * sy * cx + sz * sx, sz * sy * cx - cz * sx, cy * cx,
  ]);
}

export function createCopperLoop(canvas) {
  const art = canvas.closest(".hero-art");
  if (!art) return null;
  let gl, mesh, uniforms;
  try {
    gl = canvas.getContext("webgl", {
      alpha: true, depth: true, stencil: false, antialias: true,
      premultipliedAlpha: true, preserveDrawingBuffer: false, powerPreference: "low-power",
    });
    if (!gl) return null;
    mesh = ribbonGeometry();
    uniforms = prepare(gl, mesh);
  } catch {
    return null;
  }

  const rotation = new Float32Array(9);
  let active = false, ready = false, frame = 0, last = null, elapsed = 0;
  let resized = true, ratio = 0, scaleX = 1, scaleY = 1;
  let scroll = 0, pointerX = 0, pointerY = 0;
  let viewX = 0, viewY = 0, viewScroll = 0;

  function fit() {
    const width = canvas.clientWidth, height = canvas.clientHeight;
    if (!width || !height) return false;
    ratio = window.devicePixelRatio || 1;
    const dpr = Math.min(ratio, 1.6, Math.sqrt(920000 / (width * height)));
    const w = Math.max(1, Math.round(width * dpr)), h = Math.max(1, Math.round(height * dpr));
    if (canvas.width !== w) canvas.width = w;
    if (canvas.height !== h) canvas.height = h;
    gl.viewport(0, 0, gl.drawingBufferWidth, gl.drawingBufferHeight);
    const pixelsPerUnit = Math.min(width / 4.44, height / 2.73);
    scaleX = 2 * pixelsPerUnit / width;
    scaleY = 2 * pixelsPerUnit / height;
    resized = false;
    return true;
  }

  function wake() {
    if (active && uniforms && !frame) frame = requestAnimationFrame(render);
  }

  function render(now) {
    frame = 0;
    if (!active || !uniforms || gl.isContextLost()) return;
    const dt = last === null ? 0 : now - last;
    if (last !== null && dt < 1000 / 32 && !resized) { wake(); return; }
    if ((resized || ratio !== window.devicePixelRatio) && !fit()) return;
    last = now;
    const seconds = Math.min(dt * .001, .09);
    elapsed += seconds;
    const follow = 1 - Math.exp(-8 * seconds);
    viewX += (pointerX - viewX) * follow;
    viewY += (pointerY - viewY) * follow;
    viewScroll += (scroll - viewScroll) * follow;
    const orbit = elapsed * TAU / 13;
    rotate(rotation,
      -.065 + .125 * Math.sin(orbit + .4) - .17 * viewY + .10 * viewScroll,
      -.14 + .45 * Math.sin(orbit) + .28 * viewX + .66 * viewScroll,
      .025 + .055 * Math.sin(orbit * 2 - .45) - .065 * viewScroll);

    // Place the reflection below the lowest point of the tilted metal.
    let floor = Infinity;
    for (let i = 0; i < mesh.vertices.length; i += PROFILE.length * 12 * 4) {
      for (const side of [0, 10]) {
        const p = i + side * 12;
        const y = rotation[1] * mesh.vertices[p] + rotation[4] * mesh.vertices[p + 1] + rotation[7] * mesh.vertices[p + 2];
        floor = Math.min(floor, y);
      }
    }

    const light = .15 + .31 * Math.sin(elapsed * TAU / 7);
    gl.uniformMatrix3fv(uniforms.Rotation, false, rotation);
    gl.uniform2f(uniforms.Scale, scaleX, scaleY);
    gl.uniform2f(uniforms.LightTurn, Math.cos(light), Math.sin(light));
    gl.uniform2f(uniforms.Traces, (elapsed / 5.8 + .09) % 1, (elapsed / 7.7 + .45) % 1);
    gl.uniform1f(uniforms.Floor, floor - .045);
    gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
    gl.uniform1f(uniforms.Mirror, 1);
    gl.drawElements(gl.TRIANGLES, mesh.indices.length, gl.UNSIGNED_SHORT, 0);
    gl.uniform1f(uniforms.Mirror, 0);
    gl.drawElements(gl.TRIANGLES, mesh.indices.length, gl.UNSIGNED_SHORT, 0);
    if (!ready) {
      if (gl.isContextLost() || gl.getError() !== gl.NO_ERROR) return;
      ready = true;
      art.dataset.renderer = "webgl";
    }
    wake();
  }

  function resize() {
    resized = true;
    wake();
  }
  if ("ResizeObserver" in window) new ResizeObserver(resize).observe(canvas);
  else window.addEventListener("resize", resize, { passive: true });

  canvas.addEventListener("webglcontextlost", event => {
    event.preventDefault();
    cancelAnimationFrame(frame);
    frame = 0;
    last = null;
    ready = false;
    uniforms = null;
    delete art.dataset.renderer;
  });
  canvas.addEventListener("webglcontextrestored", () => {
    try { uniforms = prepare(gl, mesh); } catch { return; }
    resize();
  });

  return {
    setActive(value) {
      if (active === value) return;
      active = value;
      last = null;
      if (active) { resize(); return; }
      cancelAnimationFrame(frame);
      frame = 0;
    },
    setView(amount, x, y) {
      scroll = Math.max(0, Math.min(1, amount));
      pointerX = Math.max(-1, Math.min(1, x));
      pointerY = Math.max(-1, Math.min(1, y));
    },
  };
}
