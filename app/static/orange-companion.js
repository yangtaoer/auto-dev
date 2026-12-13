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
      return {side, paw, foot, highlights};
    });
    const smile = new THREE.QuadraticBezierCurve3(
      new THREE.Vector3(-.089, .028, 0), new THREE.Vector3(0, -.065, .015),
      new THREE.Vector3(.089, .028, 0));
    this.mouth = host.mesh(new THREE.TubeGeometry(smile, 16, .020, 8, false),
      new THREE.MeshStandardMaterial({color: 0x4a1e13, roughness: .58}), fruit);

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

  catchlight(index, points, gaze, openness) {
    let left = 1, right = -1, top = -1, bottom = 1;
    for (const p of points) {
      left = Math.min(left, p.x);
      right = Math.max(right, p.x);
      top = Math.max(top, p.y);
      bottom = Math.min(bottom, p.y);
    }
    const {highlights} = this.sides[index];
    const width = right - left, height = top - bottom;
    const strength = clamp((height - .09) * 8) * clamp(openness);
    highlights.forEach((light, i) => {
      light.visible = strength > .1;
      if (!light.visible) return;
      const x = left + width * (i ? .68 : .36) + gaze.x * .11;
      const y = bottom + height * (i ? .34 : .68) + .12 + gaze.y * .10;
      light.position.set(x, y, Math.sqrt(Math.max(.09, 1 - x * x - y * y))).multiplyScalar(1.036);
      light.scale.setScalar((i ? .016 : .035) * strength);
    });
  }

  animate(frame, time, strength) {
    const {body, themeMoment} = frame;
    const joy = clamp(body.joy);
    const wave = pulse(time % 9.8, 1.7, 4.4) * strength;
    const cheer = Math.max(wave, themeMoment.reaction, .65 * joy);
    const swing = sin(time * 2.08);
    const {garden} = this.host;
    const tuck = Math.min(1, Math.max(garden.heroLeaf || garden.ornament ? frame.hat : 0,
      garden.crown ? frame.crown : 0));
    this.sprout.rotation.set(.07 * swing * strength, -.22 + .11 * sin(1.4 * time) * strength,
      (.16 * sin(2.08 * time - .7) - body.roll * .7) * strength);
    this.sprout.scale.setScalar(1 - .83 * tuck);
    this.leaves.forEach((leaf, i) => {
      leaf.rotation.set(-.34 + .14 * sin(time * 2.08 - .91 - i) * strength,
        i ? PI - .18 : -.18, (i ? -.15 : -.26) + .15 * swing * strength);
    });
    this.mouth.position.set(this.host.gaze.x * .088, -.153 + this.host.gaze.y * .051, .997);
    this.mouth.scale.set(1 + .43 * joy, .9 + joy + .22 * wave, 1);
    for (const {side, paw, foot} of this.sides) {
      const moving = (side === 1 ? cheer : joy * .48);
      paw.position.set(side * (.868 + moving * .102), -.278 + .48 * moving + .032 * swing * side * strength,
        .373 + .052 * side * cos(time * 2.08) * strength);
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
