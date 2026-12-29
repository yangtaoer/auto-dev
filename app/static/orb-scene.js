/* The orange character and its physically connected miniature garden. */
import * as THREE from './vendor/three/three.module.js';
import {AutoDevGarden} from './orb-garden.js?v=1.0-Beta.122';
import {GardenDirector} from './garden-motion.js?v=1.0-Beta.122';
import {ThemeDiorama} from './theme-scenes.js?v=1.0-Beta.122';
import {ThemePerformanceDirector} from './theme-choreography.js?v=1.0-Beta.122';
import {OrangeCompanion, HabitatDrift, loadCitrus} from './orange-companion.js?v=1.0-Beta.122';

const clamp = (n, a, b) => Math.max(a, Math.min(b, n));
const instanceSeed = () => {
  if (window.crypto?.getRandomValues) return window.crypto.getRandomValues(new Uint32Array(1))[0];
  return Math.floor(Math.random() * 0x100000000);
};

// One fruit rig and lighting setup for the dashboard and the login mark.
class OrangeStage {
  constructor() {
    this.scene = new THREE.Scene();
    this.resources = new Set();
    this.origin = new THREE.Vector3();
    this.radius = 1;
    this.gaze = {x: 0, y: 0};
    this.garden = {};
  }

  mesh(geometry, material, parent = this.scene) {
    this.resources.add(geometry);
    (Array.isArray(material) ? material : [material]).forEach(item => this.resources.add(item));
    const mesh = new THREE.Mesh(geometry, material);
    parent.add(mesh);
    return mesh;
  }

  buildFruit(shadows = false) {
    this.ambientLight = new THREE.HemisphereLight(0xfff9e9, 0xe9a583, 1.27);
    this.scene.add(this.ambientLight);
    const key = new THREE.DirectionalLight(0xfff4df, 2.7);
    this.keyLight = key;
    key.position.set(-4.3, 5.4, 3.8);
    key.castShadow = shadows;
    Object.assign(key.shadow.camera, {left: -3.1, right: 3.1, top: 3.1, bottom: -2, near: .1, far: 16});
    key.shadow.mapSize.set(1024, 1024);
    key.shadow.normalBias = .025;
    key.shadow.bias = -.00015;
    this.scene.add(key);
    this.ball = new THREE.Group();
    this.ball.position.copy(this.origin);
    this.ball.scale.setScalar(this.radius);
    this.scene.add(this.ball);
    this.companion = new OrangeCompanion(this);
    this.eyes = this.companion.eyes;
  }

  disposeStage() {
    this.companion?.dispose();
    this.resources.forEach(resource => resource.dispose());
    this.resources.clear();
    this.scene.traverse(object => { if (object.isLight) object.shadow?.dispose(); });
  }
}

export class AutoDevOrbScene extends OrangeStage {
  static prepare = loadCitrus;
  constructor(orb) {
    super();
    this.orb = orb;
    this.root = orb.root;
    this.disposed = false;
    this.visible = true;
    this.frame = 0;
    this.last = 0;
    this.sceneLastAt = null;
    this.shadowLastAt = null;
    this.theme = window.__THEME__?.scene ? window.__THEME__ : {id:'mint-garden',scene:'garden'};
    this.environmentResources = new Set();
    // Each mounted component grows its own, reproducible motion sequence. It is
    // never tied to wall-clock time or shared with the character on another page.
    this.motionSeed = Number.isFinite(orb.options?.gardenSeed) ? orb.options.gardenSeed : instanceSeed();
    this.solo = Boolean(orb.options?.solo);
    this.director = this.solo ? null : new GardenDirector({seed: this.motionSeed});
    this.isLogin = Boolean(this.root.closest('.login-character-stage'));
    this.isSidebar = Boolean(this.root.closest('.sidebar-character-stage'));
    this.radius = this.isSidebar ? 1.06 : .83;
    this.origin.set(0, -.04, .12);
    this.canvas = document.createElement('canvas');
    this.canvas.className = 'autodev-orb-scene';
    this.canvas.setAttribute('aria-hidden', 'true');
    try {
      this.renderer = new THREE.WebGLRenderer({canvas: this.canvas, alpha: true,
        antialias: true, premultipliedAlpha: true, powerPreference: 'low-power'});
      this.renderer.setPixelRatio(this.pixelRatio());
      this.renderer.setClearColor(0xd3e8d9, 0);
      this.renderer.outputColorSpace = THREE.SRGBColorSpace;
      this.renderer.toneMapping = THREE.ACESFilmicToneMapping;
      this.renderer.toneMappingExposure = 1.06;
      this.renderer.shadowMap.enabled = !this.solo;
      this.renderer.shadowMap.type = THREE.PCFShadowMap;
      // The silhouette and face follow every display frame. Costly shadow maps
      // refresh independently at 30 Hz; contact shadows still move every frame.
      this.renderer.shadowMap.autoUpdate = false;
      this.camera = new THREE.PerspectiveCamera(23, 1, .1, 30);
      this.camera.position.set(0, .96, 9);
      this.camera.lookAt(0, .35, 0);
      this.buildScene();
      this.onAppearance = event => {
        this.orb.setAppearanceMotion?.(event.detail.appearance.motion);
        this.setTheme(event.detail.theme);
      };
      document.addEventListener?.('autodev:appearance', this.onAppearance);
      this.root.append(this.canvas);
      this.resizeObserver = new ResizeObserver(() => this.resize());
      this.resizeObserver.observe(this.root);
      this.onLost = event => {
        event.preventDefault();
        this.destroy();
        if (orb.scene === this) orb.scene = null;
        this.root.dataset.renderer = this.root.classList.contains('orange-host') ? 'sprite' : 'svg';
        orb.motionDriver?.setPaused(document.hidden || orb.manualPaused || orb.reducedMotion || !orb.visible);
        orb._scheduleAmbient?.();
      };
      this.canvas.addEventListener('webglcontextlost', this.onLost);
      this.intersection = new IntersectionObserver(entries => {
        this.visible = entries[0]?.isIntersecting !== false;
        orb.setVisible(this.visible);
        this.invalidate();
      });
      this.intersection.observe(this.root);
      this.resize();
    } catch (error) {
      this.destroy();
      throw error;
    }
  }

  pixelRatio() { return Math.min(Math.max(window.devicePixelRatio || 1, 1.75), 2.5); }

  buildScene() {
    this.buildFruit(!this.solo);
    if (this.solo) {
      this.camera = new THREE.OrthographicCamera(-1,1,1,-1,.1,30);
      this.camera.position.set(0,.46,9);
      this.camera.lookAt(0,.16,0);
      this.ambientLight.intensity = 1.65;
      this.keyLight.intensity = 2.25;
      const fill = new THREE.DirectionalLight(0xfff6eb,1.07);
      fill.position.set(3.4,.8,3.6);
      this.scene.add(fill);
      return;
    }
    this.groundY = this.origin.y - this.radius - .025;
    this.floor = this.mesh(new THREE.PlaneGeometry(6, 4), new THREE.ShadowMaterial({color: 0x527d60, opacity: .13}));
    this.floor.rotation.x = -Math.PI / 2;
    this.floor.position.y = this.groundY;
    this.floor.receiveShadow = true;
    this.buildContactShadow();
    this.buildEnvironment();
  }

  buildEnvironment() {
    const before = new Set(this.resources);
    const host = {scene:this.scene,ball:this.ball,radius:this.radius,groundY:this.groundY,
      resources:this.resources,mesh:this.mesh.bind(this),theme:this.theme,seed:this.motionSeed};
    const kind = this.theme.scene;
    this.garden = ['garden','moon','autumn'].includes(kind) ? new AutoDevGarden(host) : new ThemeDiorama(host);
    this.scenery = ['moon','garden','autumn'].includes(kind) ? new ThemeDiorama(host) : null;
    this.performance = new ThemePerformanceDirector(kind, this.motionSeed);
    this.drift = new HabitatDrift(this);
    this.environmentResources = new Set([...this.resources].filter(item=>!before.has(item)));
    const palette = this.theme.scenePalette;
    if (palette) {
      this.ambientLight.color.set(palette.ambient);
      this.ambientLight.intensity = kind === 'moon' ? .98 : 1.27;
      this.keyLight.color.set(palette.key);this.keyLight.intensity=palette.intensity;
      this.floor.material.color.set(palette.ground);
    }
  }

  setTheme(theme) {
    if(this.disposed || !theme || this.solo) return;
    if(this.theme.id !== theme.id || this.theme.revision_id !== theme.revision_id) {
      this.garden?.destroy();this.scenery?.destroy();
      this.drift.destroy();
      this.environmentResources.forEach(resource=>{resource.dispose();this.resources.delete(resource);});
      this.theme=theme;this.buildEnvironment();
    }
    this.invalidate();
  }

  buildContactShadow() {
    const canvas = document.createElement('canvas');
    canvas.width = canvas.height = 128;
    const context = canvas.getContext('2d');
    const gradient = context.createRadialGradient(64, 64, 4, 64, 64, 62);
    gradient.addColorStop(0, 'rgba(69,48,23,.87)');
    gradient.addColorStop(.38, 'rgba(77,63,35,.43)');
    gradient.addColorStop(1, 'rgba(83,75,43,0)');
    context.fillStyle = gradient;
    context.fillRect(0, 0, 128, 128);
    const texture = new THREE.CanvasTexture(canvas);
    texture.colorSpace = THREE.SRGBColorSpace;
    this.resources.add(texture);
    this.contactShadow = this.mesh(new THREE.PlaneGeometry(2.15, 1.65),
      new THREE.MeshBasicMaterial({map: texture, transparent: true, depthWrite: false,
        opacity: .58, premultipliedAlpha: true}));
    this.contactShadow.rotation.x = -Math.PI / 2;
    this.contactShadow.position.set(this.origin.x, this.groundY + .012, this.origin.z);
  }

  resize() {
    if (this.disposed) return;
    const box = this.root.getBoundingClientRect();
    if (!box.width || !box.height) return;
    this.renderer.setPixelRatio(this.pixelRatio());
    this.renderer.setSize(box.width, box.height, false);
    const aspect = box.width / box.height;
    if (this.solo) {
      const span = Math.max(1.62, 1.55/aspect);
      Object.assign(this.camera,{left:-span*aspect,right:span*aspect,top:span,bottom:-span});
      this.camera.updateProjectionMatrix();
      this.sized = true;
      this.invalidate();
      return;
    }
    const width = Math.max(3.8, 3.08 * aspect), height = width / aspect;
    this.camera.aspect = aspect;
    this.camera.fov = THREE.MathUtils.radToDeg(2 * Math.atan(height / (2 * this.camera.position.z)));
    this.camera.updateProjectionMatrix();
    this.sized = true;
    this.invalidate();
  }

  paused() { return Boolean(this.orb.manualPaused || this.orb.reducedMotion || document.hidden || !this.visible); }
  invalidate() {
    if (this.disposed) return;
    if (this.frame) cancelAnimationFrame(this.frame);
    this.frame = 0;
    this.last = 0;
    this.sceneLastAt = null;
    this.shadowLastAt = null;
    this.draw(performance.now());
    if (!this.paused()) this.frame = requestAnimationFrame(now => this.tick(now));
  }
  tick(now) {
    this.frame = 0;
    if (this.disposed || this.paused()) return;
    this.draw(now);
    this.frame = requestAnimationFrame(time => this.tick(time));
  }
  mode() {
    if (this.orb.state === 'success') return 'success';
    if (this.root.classList.contains('is-running')) return 'working';
    if (['blocked', 'error', 'sleeping'].includes(this.orb.state)) return 'quiet';
    return 'idle';
  }
  react(kind) {
    if (this.disposed || this.paused()) return false;
    if (this.solo) {
      if (kind !== 'tap' || this.orb.appearanceMotion === 'reduced') return false;
      this.companion.play('Hello');
      return true;
    }
    // The running render loop picks up interaction intent. Restarting it on
    // pointer events would continually zero the elapsed time and freeze motion.
    const themed = this.performance?.react(kind, this.director.clock / 1000);
    return this.director.react(kind) || themed;
  }
  draw(now) {
    if (this.disposed || !this.renderer) return;
    const delta = this.sceneLastAt === null ? 0 : clamp(now - this.sceneLastAt, 0, 100);
    this.sceneLastAt = this.paused() ? null : now;
    if (this.solo) {
      const strength = this.orb.reducedMotion ? 0 : this.orb.appearanceMotion === 'reduced' ? .16 : 1;
      const follow = strength && this.orb.pointer.near ? strength : 0;
      const k = strength ? 1 - Math.exp(-delta / 125) : 1;
      this.gaze.x += (this.orb.pointer.targetX * follow - this.gaze.x) * k;
      this.gaze.y += (this.orb.pointer.targetY * follow - this.gaze.y) * k;
      this.ball.rotation.set(.09*this.gaze.y,.22*this.gaze.x,0);
      this.companion.animate(null,now/1000,strength,delta);
      this.present();
      return;
    }
    const frame = this.director.update(delta, {mode: this.mode(), paused: this.paused(),
      reduced: Boolean(this.orb.reducedMotion), successToken: this.orb.gardenSuccessToken || 0});
    this.renderGardenFrame(frame, now, delta);
  }
  renderGardenFrame(frame, now = performance.now(), deltaMs = 1000 / 60) {
    if(this.orb.appearanceMotion === 'reduced')frame={...frame,wind:frame.wind*.25,peek:0,hat:0,crown:0,petals:0,
      body:{...frame.body,hop:frame.body.hop*.15,sway:frame.body.sway*.25,roll:frame.body.roll*.25,stretch:1+(frame.body.stretch-1)*.2}};
    const moment = this.performance.sample({time:this.director.clock/1000,mode:this.director.mode,
      frozen:Boolean(this.orb.reducedMotion || this.orb.manualPaused || document.hidden || !this.visible),
      gentle:this.orb.appearanceMotion==='reduced',attachment:frame.hat});
    const body = {...frame.body};
    for(const key of ['hop','sway','depth','roll','pitch','yaw','gazeX','gazeY'])body[key]+=moment.pose[key];
    body.stretch=clamp(body.stretch+moment.pose.stretch,.78,1.19);
    body.joy=Math.max(body.joy,moment.pose.joy);body.squeeze=Math.max(body.squeeze,moment.pose.squeeze);
    body.wink=Math.min(body.wink,moment.pose.wink);
    const time = this.director.clock / 1000;
    // A single continuous beat carries the fruit and scenery through the rests
    // between stories. Reduce its amplitude while a prop is taking the lead.
    const strength = this.orb.reducedMotion ? 0 : this.orb.appearanceMotion === 'reduced' ? .16 : 1;
    const beat = time * 2.08;
    const sway = Math.sin(beat * .5);
    const rest = strength * (1 - .62 * Math.max(moment.amount, frame.hat, frame.crown, frame.peek));
    const leap = Math.max(0, Math.sin(beat - .38)) ** 2;
    body.hop += (.022 + .106 * leap) * rest;
    body.depth += .14 * Math.cos(beat * .5) * rest;
    body.stretch += .038 * Math.sin(beat - .83) * rest;
    body.sway += .115 * sway * rest;
    body.yaw += (.17 * sway + .046 * Math.cos(beat * 1.5)) * rest;
    body.roll += .069 * Math.sin(beat * .5 - .53) * rest;
    body.pitch += .054 * Math.cos(beat - .38) * rest;
    this.pulse = leap * rest;
    // The folded crown uses the same physical attachment path as a caught leaf.
    frame={...frame,hat:Math.max(frame.hat,moment.id==='folded-crown'?moment.reveal:0),body,themeMoment:moment};
    this.gardenFrame = frame;
    const pose = frame.body;
    const intent = Math.max(frame.peek, frame.hat, frame.crown, frame.work * .7);
    // Keep choreography readable while still acknowledging a nearby person,
    // even when a leaf is resting on the head. Attachments follow ball.matrixWorld.
    const nearby = Boolean(this.orb.pointer.near);
    const pointerWeight = nearby ? .64 - intent * .25 : .18 * (1 - intent * .6);
    const environmentFrame={...frame,absoluteTime:this.director.clock/1000,reduced:Boolean(this.orb.reducedMotion)};
    const focus=moment.amount>.03 && frame.hat<.01 ? moment.focus : (this.scenery||this.garden).focus?.(environmentFrame);
    const gazeX = clamp((focus?.x ?? pose.gazeX) + this.orb.pointer.targetX * pointerWeight, -1.2, 1.2);
    const gazeY = clamp((focus?.y ?? pose.gazeY) + this.orb.pointer.targetY * pointerWeight, -1.1, 1.1);
    const follow = 1 - Math.exp(-Math.max(0, deltaMs) / 95);
    this.gaze.x += (gazeX - this.gaze.x) * follow;
    this.gaze.y += (gazeY - this.gaze.y) * follow;
    const stretch = clamp(pose.stretch, .78, 1.19), yRadius = this.radius * stretch;
    this.ball.position.set(this.origin.x + pose.sway, this.origin.y + yRadius - this.radius + pose.hop, this.origin.z + pose.depth);
    this.ball.scale.set(this.radius / Math.sqrt(stretch), yRadius, this.radius / Math.sqrt(stretch));
    this.ball.rotation.set(pose.pitch + this.gaze.y * .08, pose.yaw + this.gaze.x * .15, pose.roll);
    this.ball.updateMatrixWorld(true);
    this.companion.animate(frame, time, strength, deltaMs);
    this.drift.update(time, strength, this.pulse);
    const altitude = Math.max(0, pose.hop);
    this.contactShadow.position.x = this.ball.position.x;
    this.contactShadow.position.z = this.ball.position.z;
    this.contactShadow.scale.setScalar(1 + altitude * .75);
    this.contactShadow.material.opacity = clamp(.82 - altitude * 1.25, .17, .82);
    this.garden.update(environmentFrame);
    this.scenery?.update(environmentFrame);
    this.root.dataset.gardenMode = this.mode();
    this.root.dataset.gardenPhase = frame.phase;
    this.root.dataset.gardenEpisode = frame.episode || frame.phase;
    this.root.dataset.themeStory = moment.id;
    this.root.dataset.themeBeat = moment.phase;
    const shadowInterval = 1000 / 30;
    this.renderer.shadowMap.needsUpdate = this.shadowLastAt === null || now - this.shadowLastAt >= shadowInterval - .5;
    if (this.renderer.shadowMap.needsUpdate) {
      this.shadowLastAt = now;
    }
    this.present();
  }
  present() {
    this.renderer.render(this.scene, this.camera);
    // Hidden login hosts can be mounted before they have a display size.
    if (this.sized && !this.disposed && !this.presented) {
      this.presented = true;
      this.root.dataset.renderer = 'three';
      this.root.classList.add('is-scene');
    }
  }
  destroy() {
    if (this.disposed) return;
    this.disposed = true;
    if (this.frame) cancelAnimationFrame(this.frame);
    this.resizeObserver?.disconnect();
    this.intersection?.disconnect();
    this.canvas?.removeEventListener('webglcontextlost', this.onLost);
    document.removeEventListener?.('autodev:appearance',this.onAppearance);
    this.garden?.destroy?.();
    this.scenery?.destroy?.();
    this.drift?.destroy();
    this.disposeStage();
    this.renderer?.dispose();
    this.renderer?.forceContextLoss?.();
    this.canvas?.remove();
    this.root.classList.remove('is-scene');
    for (const key of ['gardenMode', 'gardenPhase', 'gardenEpisode','themeStory','themeBeat']) delete this.root.dataset[key];
  }
}
// Install only after decoding. If loading fails or WebGL is unavailable, the
// matching pre-rendered Citrus avatar stays visible without a blank frame.
if (window.AutoDevOrb) {
  loadCitrus().then(() => {
    window.AutoDevOrbScene = AutoDevOrbScene;
    window.AutoDevOrb.instances.forEach(orb => orb.attachScene(AutoDevOrbScene));
    const perch = document.querySelector('.login-hop');
    if (perch) return import('./login-hop.js?v=1.0-Beta.122').then(({mountLoginHop}) => {
      if (perch.isConnected) mountLoginHop(perch, new OrangeStage());
    });
  }).catch(error => console.warn('Using the local Citrus portrait', error));
}
