/* The skin, stem and expression are local to the fruit. Ambient props live
 * in the habitat, so moving behind a cheek or a leaf gives real occlusion. */
import * as THREE from './vendor/three/three.module.js';

const {sin, cos, PI} = Math;
const TAU = 2 * PI;
const clamp = value => Math.max(0, Math.min(1, value));
const pulse = (t, start, end) => sin(PI * clamp((t - start) / (end - start))) ** 2;

function leafBlade() {
  const positions = [], colors = [], indices = [];
  const green = new THREE.Color(0x21763a), yellow = new THREE.Color(0xb5db4b);
  const tint = new THREE.Color();
  const rows = 14, cols = 6;
  for (let row = 0; row <= rows; row++) {
    const u = row / rows;
    const width = sin(PI * u) ** .82;
    for (let column = 0; column <= cols; column++) {
      const v = 2 * column / cols - 1;
      const arch = .16 * sin(PI * u) + .16 * u;
      const ridge = width * (.062 - .068 * Math.abs(v));
      positions.push(u * .71, arch + v * width * .145, ridge + u * v * .108 + .13 * u);
      tint.copy(green).lerp(yellow, clamp(.14 + u * .45 + v * .27 + (column === 3 ? .24 : 0)));
      colors.push(tint.r, tint.g, tint.b);
      if (row < rows && column < cols) {
        const a = row * (cols + 1) + column, b = a + cols + 1;
        indices.push(a, b, a + 1, a + 1, b, b + 1);
      }
    }
  }
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute('position', new THREE.Float32BufferAttribute(positions, 3));
  geometry.setAttribute('color', new THREE.Float32BufferAttribute(colors, 3));
  geometry.setIndex(indices);
  geometry.computeVertexNormals();
  return geometry;
}

function peelTexture() {
  // A small repeatable height field prevents highlights from looking like plastic.
  const width = 128, height = 64;
  const pixels = new Uint8Array(width * height);
  let seed = 6827;
  for (let i = 0; i < pixels.length; i++) {
    seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
    pixels[i] = 255 - Math.floor((seed / 4294967296) ** 5 * 152);
  }
  const texture = new THREE.DataTexture(pixels, width, height, THREE.RedFormat);
  texture.wrapS = THREE.RepeatWrapping;
  texture.magFilter = THREE.LinearFilter;
  texture.minFilter = THREE.LinearMipmapLinearFilter;
  texture.generateMipmaps = true;
  texture.needsUpdate = true;
  return texture;
}

// All expressions share the same spherical strips. The upper and lower
// contours can meet without changing eye spacing, winding or vertex count.
const columns = 28, bands = 4;
const arc = Array.from({length: columns + 1}, (_, i) => {
  const angle = PI * i / columns;
  return {u: -cos(angle), radius: sin(angle)};
});
function facePatch() {
  const geometry = new THREE.BufferGeometry();
  const indices = [];
  for (let i = 0; i < columns; i++) {
    for (let j = 0; j < bands; j++) {
      const a = i * (bands + 1) + j, b = a + bands + 1;
      indices.push(a, b, a + 1, b, b + 1, a + 1);
    }
  }
  geometry.setIndex(indices);
  geometry.setDrawRange(0, indices.length);
  for (const name of ['position', 'normal']) {
    const data = new Float32Array(3 * arc.length * (bands + 1));
    geometry.setAttribute(name, new THREE.BufferAttribute(data, 3).setUsage(THREE.DynamicDrawUsage));
  }
  // Bounds stay valid even as the gaze crosses the face.
  geometry.boundingSphere = new THREE.Sphere(new THREE.Vector3(0, 0, 1), .8);
  return geometry;
}

function shape(mesh, cx, cy, width, height, curve, lift = 1.012) {
  const {position, normal} = mesh.geometry.attributes;
  let index = 0;
  for (const {u, radius} of arc) {
    const x = cx + u * width;
    const center = cy + curve * (.5 - u * u);
    for (let j = 0; j <= bands; j++) {
      const y = center + radius * height * (2 * j / bands - 1);
      const z = Math.sqrt(1 - x * x - y * y);
      normal.setXYZ(index, x, y, z);
      position.setXYZ(index++, x * lift, y * lift, z * lift);
    }
  }
  position.needsUpdate = normal.needsUpdate = true;
}

function ease(value) {
  const t = clamp(value);
  return t * t * (3 - 2 * t);
}

// Close quickly, hold briefly and take a little longer to reopen.
function blink(t) {
  return ease(t / .088) * (1 - ease((t - .112) / .147));
}

class OrangeFace {
  constructor(host) {
    const eyes = new THREE.MeshPhysicalMaterial({color: 0x2b1813, roughness: .39,
      clearcoat: .09, specularIntensity: .14});
    this.eyes = [-1, 1].map(() => host.mesh(facePatch(), eyes, host.ball));
    this.mouth = host.mesh(facePatch(), new THREE.MeshBasicMaterial({color: 0x592419}), host.ball);
    this.tongue = host.mesh(facePatch(), new THREE.MeshBasicMaterial({color: 0xff8874}), host.ball);
    this.joy = this.squeeze = this.wink = this.focus = 0;
  }

  update(host, sides, frame, time, strength, deltaMs) {
    const {body, work = 0} = frame;
    const settle = strength ? 1 - Math.exp(-deltaMs / 88) : 1;
    // Only smooth incoming cues. The blink already has its own timing.
    this.joy += (clamp(body.joy) * strength - this.joy) * settle;
    this.squeeze += (clamp(body.squeeze) * strength - this.squeeze) * settle;
    this.wink += (clamp(1 - body.wink) * strength - this.wink) * settle;
    this.focus += (clamp(work) * strength - this.focus) * settle;
    const t = time % 24;
    const lid = strength * (blink(t - 1.86) + blink(t - 6.4) + blink(t - 6.74)
      + blink(t - 11.25) + blink(t - 15.79) + blink(t - 20.87));
    const rest = strength * (1 - this.joy) * (1 - this.squeeze) * (1 - this.focus * .65);
    const smile = pulse(t, 2.04, 4.62) + pulse(t, 12.05, 14.56) + pulse(t, 21.1, 23.65);
    const wonder = rest * (pulse(t, 4.96, 6.38) + pulse(t, 17.15, 19.6));
    const shy = rest * pulse(t, 9.13, 10.84);
    const happy = clamp(this.joy + rest * smile);
    const crescent = rest * (pulse(t, 2.6, 3.69) + pulse(t, 21.72, 22.95))
      + this.joy * (.62 + .38 * cos(time * 3.24));
    const wink = Math.max(this.wink, rest * pulse(t, 12.95, 13.65));
    const gx = host.gaze.x * .085;
    const gy = host.gaze.y * .076 + .014 * wonder - .022 * shy;
    for (const [i, {side, highlights, cheek}] of sides.entries()) {
      const squeeze = Math.max(this.squeeze, crescent, i === 0 ? wink : 0);
      const close = 1 - (1 - lid) * (1 - squeeze) * (1 - .37 * shy - .1 * this.focus);
      const cx = side * .24 + gx;
      const cy = .105 + gy + .012 * happy - .024 * lid;
      const width = .098 + .019 * close + .007 * wonder;
      const height = .021 + (.118 + .015 * wonder) * (1 - close);
      const curve = .069 * close * close * squeeze - .022 * lid * (1 - squeeze);
      shape(this.eyes[i], cx, cy, width, height, curve);
      const glint = ease((height - .043) / .081);
      highlights.forEach((light, k) => {
        light.visible = glint > .01;
        if (!light.visible) return;
        const x = cx + width * (k ? .35 : -.28);
        const y = cy + height * (k ? -.3 : .35) + curve * .4;
        light.position.set(x, y, Math.sqrt(1 - x * x - y * y)).multiplyScalar(1.019);
        light.scale.setScalar((k ? .015 : .034) * glint);
      });
      cheek.material.opacity = .44 + .16 * happy + .22 * shy;
      cheek.scale.y = .055 + happy * .014 + shy * .012;
    }

    const width = .103 + .035 * happy - .054 * wonder - .015 * this.focus;
    const height = .022 + .043 * happy + .033 * wonder;
    const curve = -.056 * (1 - wonder) * (1 - .38 * this.focus);
    const mx = gx * .75, my = -.14 + gy * .74 - .009 * happy;
    shape(this.mouth, mx, my, width, height, curve);
    const laugh = ease((happy - .23) / .77);
    this.tongue.visible = laugh > .01;
    if (this.tongue.visible) {
      shape(this.tongue, mx, my + curve * .5 - height * .52, width * .56 * laugh,
        height * .29 * laugh, curve * .14, 1.021);
    }
    return {happy, shy, wonder, wink};
  }
}

export class OrangeCompanion {
  constructor(host) {
    this.host = host;
    const skin = host.body.material;
    skin.bumpMap = peelTexture();
    skin.bumpScale = .013;
    skin.sheen = .28;
    skin.sheenRoughness = .58;
    skin.sheenColor.set(0xffc051);
    host.resources.add(skin.bumpMap);
    this.rim = new THREE.Color();
    // Wrap the warm reflected light around the shadowed rind. The broad
    // habitat reflection changes with the viewing angle, without a second key.
    skin.onBeforeCompile = shader => {
      shader.uniforms.habitatLight = {value: this.rim};
      shader.fragmentShader = 'uniform vec3 habitatLight;\n' + shader.fragmentShader.replace(
        '#include <opaque_fragment>',
        `float facing = clamp(dot(normal, normalize(vViewPosition)), 0.0, 1.0);
         float edge = pow(1.0 - facing, 3.15);
         float bounce = 1.0 - smoothstep(-0.72, 0.18, dot(normal, normalize(vec3(-0.6, 0.76, 0.47))));
         outgoingLight += (0.036 + 0.19 * bounce) * vec3(0.95, 0.24, 0.025);
         outgoingLight += edge * (vec3(0.39, 0.126, 0.009) + 0.235 * habitatLight);
         outgoingLight *= 0.91 + 0.11 * texture2D(bumpMap, vBumpMapUv).r;
         #include <opaque_fragment>`
      );
    };

    const fruit = host.ball;
    const round = new THREE.SphereGeometry(1, 28, 18);
    const peel = new THREE.MeshStandardMaterial({color: 0xff7516, roughness: .52});
    const leather = new THREE.MeshStandardMaterial({color: 0xd9430e, roughness: .58});
    const white = new THREE.MeshBasicMaterial({color: 0xfff9db, toneMapped: false});
    const blush = new THREE.MeshStandardMaterial({color: 0xff4326, roughness: .87, transparent: true, opacity: .52});
    const dot = new THREE.MeshBasicMaterial({color: 0xffbf79});
    this.sides = [-1, 1].map(side => {
      const paw = host.mesh(round, peel, fruit);
      paw.castShadow = true;
      paw.scale.set(.147, .211, .17);
      const foot = host.mesh(round, leather, fruit);
      foot.scale.set(.205, .123, .224);
      foot.castShadow = true;
      const cheek = host.mesh(round, blush, fruit);
      cheek.position.set(side * .438, -.092, .888);
      cheek.rotation.y = side * .435;
      cheek.scale.set(.12, .057, .032);
      const highlights = [.037, .017].map(radius => {
        const light = host.mesh(round, white, fruit);
        light.scale.setScalar(radius);
        return light;
      });
      for (const [x, y] of [[.414, -.083], [.475, -.074]]) {
        const freckle = host.mesh(round, dot, fruit);
        freckle.position.set(side * x, y, Math.sqrt(1 - x * x - y * y) + .013);
        freckle.scale.setScalar(.014);
      }
      return {side, paw, foot, cheek, highlights};
    });
    this.face = new OrangeFace(host);

    this.sprout = new THREE.Group();
    this.sprout.position.set(.01, .916, .055);
    fruit.add(this.sprout);
    const twig = new THREE.QuadraticBezierCurve3(
      new THREE.Vector3(0, 0, 0), new THREE.Vector3(.042, .18, 0), new THREE.Vector3(-.075, .30, -.02));
    const stem = host.mesh(new THREE.TubeGeometry(twig, 10, .037, 7, false),
      new THREE.MeshStandardMaterial({color: 0x79542a, roughness: .85}), this.sprout);
    stem.castShadow = true;
    const blade = leafBlade();
    const material = new THREE.MeshPhysicalMaterial({
      vertexColors: true, side: THREE.DoubleSide, roughness: .54, sheen: .28, sheenColor: 0xeeffab,
    });
    this.leaves = [1, -1].map(side => {
      const leaf = host.mesh(blade, material, this.sprout);
      leaf.position.set(-.025, .16, 0);
      leaf.scale.setScalar(side === 1 ? .94 : .63);
      leaf.castShadow = true;
      return leaf;
    });
  }

  animate(frame, time, strength, deltaMs) {
    const {body, themeMoment} = frame;
    const {happy, shy, wonder, wink} = this.face.update(this.host, this.sides, frame, time, strength, deltaMs);
    const wave = (pulse(time % 24, 1.96, 4.5) + pulse(time % 24, 12.21, 14.63)) * strength;
    const cheer = Math.max(wave, themeMoment.reaction * strength, .65 * happy, .77 * wink);
    const swing = sin(time * 2.08);
    const {garden} = this.host;
    const tuck = Math.min(1, Math.max(garden.heroLeaf || garden.ornament ? frame.hat : 0,
      garden.crown ? frame.crown : 0));
    this.sprout.rotation.set(.07 * swing * strength, -.22 + .11 * sin(1.4 * time) * strength,
      (.12 * sin(2.08 * time - .7) - body.roll * .7) * strength + .15 * wonder - .13 * shy);
    this.sprout.scale.setScalar(1 - .83 * tuck);
    this.leaves.forEach((leaf, i) => {
      leaf.rotation.set(-.34 + .14 * sin(time * 2.08 - .91 - i) * strength,
        i ? PI - .18 : -.18, (i ? -.15 : -.26) + .15 * swing * strength);
    });
    for (const {side, paw, foot} of this.sides) {
      const moving = Math.max(side === 1 ? cheer : happy * .48, shy * .64, wonder * .39);
      paw.position.set(side * (.868 + moving * .102 - shy * .19), -.278 + .48 * moving + .032 * swing * side * strength,
        .373 + .34 * shy + .052 * side * cos(time * 2.08) * strength);
      paw.rotation.z = side * (.54 - moving * 1.13 + wave * sin(time * 9.5) * .54);
      foot.position.set(.319 * side, -.917 + body.hop * .17, .295 + side * swing * .035 * strength);
      foot.rotation.x = body.hop * 1.16;
    }
  }
}

const climates = {
  garden:    ['leaf', 0x8acf59, 0xffcb46, .109],
  moon:      ['star', 0xffef98, 0xb6f9fa, .076],
  sky:       ['curl', 0x82d7ff, 0xf9f4c7, .118],
  autumn:    ['leaf', 0xff982e, 0xffdb60, -.087],
  paper:     ['fold', 0x37b68d, 0xf77e53, -.097],
  ocean:     ['ring', 0x75edf3, 0xb3e1ff, .142],
  space:     ['star', 0xffb959, 0x8fcafd, .086],
  porcelain: ['leaf', 0x74bdae, 0xf5adac, -.075],
  arcade:    ['pixel', 0xffce4d, 0x88edb0, .133],
  gallery:   ['ring', 0x414443, 0xad8954, .064],
};

function floatingShape(kind) {
  if (kind === 'ring') return new THREE.TorusGeometry(1, .092, 6, 18);
  if (kind === 'fold') return new THREE.OctahedronGeometry(1);
  if (kind === 'pixel') return new THREE.BoxGeometry(1.35, 1.35, .72);
  if (kind === 'leaf') {
    const blade = new THREE.SphereGeometry(1, 10, 7);
    blade.scale(.58, 1.23, .21);
    return blade;
  }
  if (kind === 'curl') return new THREE.TorusGeometry(1, .11, 5, 18, PI * 1.22);
  const star = new THREE.Shape();
  for (let i = 0; i < 8; i++) {
    const a = i * PI / 4, radius = i % 2 ? .30 : 1;
    if (i === 0) star.moveTo(radius, 0);
    else star.lineTo(cos(a) * radius, sin(a) * radius);
  }
  star.closePath();
  return new THREE.ExtrudeGeometry(star, {depth: .17, bevelEnabled: false});
}

export class HabitatDrift {
  constructor(host) {
    const [shape, first, second, speed] = climates[host.theme.scene] || climates.garden;
    this.shape = shape;
    this.speed = speed;
    this.seed = host.motionSeed % 997 / 997;
    this.model = new THREE.Object3D();
    const geometry = floatingShape(shape);
    const material = new THREE.MeshStandardMaterial({
      roughness: .43, metalness: .05, emissive: first, emissiveIntensity: shape === 'star' ? .43 : .12,
    });
    this.cloud = new THREE.InstancedMesh(geometry, material, 13);
    this.cloud.frustumCulled = false;
    this.cloud.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
    const tint = new THREE.Color(first), gold = new THREE.Color(second);
    for (let i = 0; i < this.cloud.count; i++) this.cloud.setColorAt(i, i % 3 ? tint : gold);
    for (const resource of [geometry, material, this.cloud]) host.resources.add(resource);
    host.scene.add(this.cloud);
  }

  update(time, strength, accent) {
    const object = this.model;
    for (let i = 0; i < this.cloud.count; i++) {
      const phase = this.seed + i * .618034;
      const p = (phase + time * Math.abs(this.speed) * (.8 + .1 * (i % 5))) % 1;
      const a = TAU * p;
      const drift = this.speed > 0 ? p : 1 - p;
      const x = (i % 2 ? 1 : -1) * (1.34 + .26 * sin(a + i)) + .11 * cos(time * .8 + i);
      const y = -.97 + drift * 2.87 + .1 * sin(a * 2 + i);
      const z = .23 + .88 * cos(a + i * .89);
      const scale = (.036 + (i % 4) * .012) * sin(PI * p) ** .65 * (1 + accent * .32);
      object.position.set(x, y, z);
      if (this.shape === 'ring') object.rotation.set(.41 * sin(a + i), .42 * cos(a * 2), a);
      else object.rotation.set(.46 * sin(a * 2 + i), .32 + a * 1.5, a - .41 * i);
      object.scale.setScalar(scale * (.48 + .52 * strength));
      object.updateMatrix();
      this.cloud.setMatrixAt(i, object.matrix);
    }
    this.cloud.instanceMatrix.needsUpdate = true;
  }

  destroy() {
    this.cloud.removeFromParent();
  }
}
