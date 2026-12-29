/* Shared, authored GLB. Each visible stage owns its mixer and GPU resources.
 * The CSS portrait remains in place until the model has actually rendered. */
import * as THREE from './vendor/three/three.module.js';
import {GLTFLoader} from './vendor/three/GLTFLoader.js';

const {sin, cos, PI} = Math;
const TAU = 2 * PI;
let source;

export async function loadCitrus(data) {
  const loader = new GLTFLoader();
  const gltf = data ? await loader.parseAsync(data, '') :
    await loader.loadAsync(new URL('./citrus/companion.glb', import.meta.url).href);
  for (const name of ['Mandarin', 'Heart_Inset', 'Sprout', 'Torso', 'Eye_L', 'Eye_R', 'Bean_L', 'Bean_R']) {
    if (!gltf.scene.getObjectByName(name)) throw new Error('Missing Citrus part: ' + name);
  }
  for (const name of ['Idle', 'Hello', 'Curious', 'Celebrate']) {
    if (!gltf.animations.some(clip => clip.name === name)) throw new Error('Missing Citrus clip: ' + name);
  }
  source = gltf;
}

export class OrangeCompanion {
  constructor(host) {
    const model = source.scene.clone(true);
    this.model = model;
    this.host = host;
    const materials = new Map(), textures = new Map();
    model.traverse(obj => {
      if (!obj.isMesh) return;
      obj.geometry = obj.geometry.clone();
      obj.geometry.setDrawRange(0, obj.geometry.index.count);
      host.resources.add(obj.geometry);
      const original = obj.material;
      if (!materials.has(original)) {
        const mat = original.clone();
        if (mat.map) {
          if (!textures.has(mat.map)) {
            const map = mat.map.clone();
            map.needsUpdate = true;
            textures.set(mat.map, map);
            host.resources.add(map);
          }
          mat.map = textures.get(mat.map);
        }
        mat.toneMapped = false;
        materials.set(original, mat);
        host.resources.add(mat);
      }
      obj.material = materials.get(original);
      obj.castShadow = obj.receiveShadow = true;
    });
    const get = key => model.getObjectByName(key);
    host.ball.add(model);
    // GLB is Y-up with the origin at the soles. The host uses a centered pivot.
    model.position.y = -1;
    model.scale.setScalar(.95);
    host.body = get('Mandarin');
    this.sprout = get('Sprout');
    this.eyes = [get('Bean_L'), get('Bean_R')];
    this.lids = [get('Eye_L'), get('Eye_R')];
    this.leaves = [get('Blade_0'), get('Blade_1')];
    this.sides = ['L', 'R'].map(s => ({paw:get('Paw_'+s),foot:get('Foot_'+s)}));
    this.mixer = new THREE.AnimationMixer(model);
    this.actions = Object.fromEntries(source.animations.map(clip => [clip.name,this.mixer.clipAction(clip)]));
    this.current = this.actions.Idle.play();
    this.mixer.addEventListener('finished', () => this.play('Idle'));
  }

  play(name) {
    const next = this.actions[name];
    if (!next || next === this.current) return;
    if (name !== 'Idle') {
      next.setLoop(THREE.LoopOnce,1);
      next.clampWhenFinished = true;
    }
    this.current.fadeOut(.18);
    this.current = next.reset().fadeIn(.18).play();
  }

  animate(frame, time, strength, deltaMs) {
    if (!strength) {
      if (this.current !== this.actions.Idle || this.mixer.time) {
        this.mixer.stopAllAction();
        this.current = this.actions.Idle.reset().play();
      }
      this.mixer.setTime(0);
    } else {
      this.mixer.update(Math.min(deltaMs,100)*.001*(strength < 1 ? .56 : 1));
    }
    if (!frame) return;
    const {body,hat=0,crown=0} = frame;
    const {garden} = this.host;
    const tuck = Math.max(garden.heroLeaf || garden.ornament ? hat : 0, garden.crown ? crown : 0);
    this.sprout.scale.setScalar(1 - .84 * Math.min(1,tuck));
    // Animation owns the eyelid joints. Extra cues only affect their children.
    for (const [i,eye] of this.eyes.entries()) {
      const shut = Math.max(body.squeeze || 0, i === 0 ? 1-(body.wink ?? 1) : 0);
      eye.scale.y = 1-.82*strength*shut;
    }
  }

  dispose() {
    this.mixer.stopAllAction();
    this.mixer.uncacheRoot(this.model);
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
