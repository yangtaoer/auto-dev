/* The two crowns of the logo are the only landing sites. Units are orange
 * radii. The orthographic camera's bottom edge is the top of the logo. */
import * as THREE from './vendor/three/three.module.js';

const left = .323, right = 1 - left, span = 8;
const {PI, sin, cos} = Math;
const clamp = t => Math.min(1, Math.max(0, t));
const ease = t => t * t * (3 - 2 * t);
const bell = t => sin(PI * clamp(t)) ** 2;
// Start, flight time, target, height. Short hops stay on the same arch.
const jumps = [
  [.67, .84, right, 1.11],
  [2.19, .44, right, .31],
  [3.28, .8, left, .97],
  [5.25, .99, right, 1.28, 'twirl'],
  [7.22, .79, left, .95],
  [8.84, .43, left, .30],
  [9.56, .77, right, .91],
  [10.66, .81, left, 1.02],
];

export function hopPose(seconds, strength = 1) {
  const t = seconds % 12;
  let x = left, lift = 0, roll = 0, yaw = 0, stretch = 1;
  let contact = 1, spark = 0, drift = 0, joy = 0, tuck = 0;
  for (const [start, duration, end, height, trick] of jumps) {
    const elapsed = t - start;
    if (elapsed < -.23) break;
    const p = clamp(elapsed / duration);
    const rising = 4 * p * (1 - p);
    const direction = Math.sign(end - x);
    const prep = bell((elapsed + .23) / .23);
    const landing = bell((elapsed - duration) / .23);
    const rebound = bell((elapsed - duration - .19) / .19);
    const weight = Math.max(prep, landing);
    stretch += strength * (.088 * sin(PI * p * 3) - .154 * weight + .036 * rebound);
    lift += height * rising * strength;
    tuck += weight;
    roll += strength * direction * (.085 * prep - .19 * sin(2 * PI * p) + .058 * landing);
    yaw += direction * (.24 * (prep + rising) - .1 * landing);
    if (trick === 'twirl' && strength === 1) yaw += PI * 2 * ease(p);
    joy = Math.max(joy, .66 * rising, .45 * landing);
    contact *= (1 - rising * .96);
    const since = elapsed - duration;
    if (since >= 0 && since < .42) {
      drift = since / .42;
      spark = bell(drift) * strength;
    }
    x += (end - x) * ease(p);
  }
  const nod = bell((t - 4.48) / .54);
  const wink = bell((t - 1.59) / .46) + bell((t - 7.98) / .55);
  const look = sin(t * PI / 2);
  return {
    x, contact, lift, spark, drift, nod, look,
    roll: roll + strength * (.033 * look - .097 * wink),
    yaw: yaw + strength * .096 * look,
    stretch: stretch + strength * (.014 * sin(t * PI) - .052 * nod),
    wink: 1 - wink, joy: Math.max(joy, wink * .95), squeeze: tuck * .54,
  };
}

// Contact uses the actual Citrus meshes, including the inset forward feet.
export function underside(part) {
  const mesh = part.isMesh ? part : part.children[0];
  const m = mesh.matrixWorld.elements, p = mesh.geometry.attributes.position;
  let bottom = Infinity;
  for (let i = 0; i < p.count; ++i) {
    bottom = Math.min(bottom, m[1]*p.getX(i) + m[5]*p.getY(i) + m[9]*p.getZ(i));
  }
  return bottom + m[13];
}

export function poseOrange(stage, time, delta, strength) {
  const pose = hopPose(time, strength);
  const {ball, body, companion, gaze} = stage;
  const {x, stretch, lift, roll, yaw} = pose;
  gaze.x = .42 * pose.look * strength;
  gaze.y = .18 * (lift - pose.nod);
  companion.animate({body: {...pose, hop: lift * .4}, work: 0, hat: 0, crown: 0,
    themeMoment: {reaction: Math.min(1, lift * .79)}}, time, strength, delta);
  ball.position.set(span * (x - .5), 0, 0);
  ball.rotation.set(.18 * pose.nod * strength - .075 * lift, yaw, roll);
  ball.scale.set(1 / Math.sqrt(stretch), stretch, 1 / Math.sqrt(stretch));
  ball.updateMatrixWorld(true);
  let floor = underside(body);
  for (const {foot, paw} of companion.sides) floor = Math.min(floor, underside(foot), underside(paw));
  ball.position.y = lift - floor;
  return pose;
}

export function mountLoginHop(root, stage) {
  const canvas = root.querySelector('canvas');
  const reduced = matchMedia('(prefers-reduced-motion: reduce)');
  let renderer, frame = 0, previous = null, clock = 0, inView = false;
  const camera = new THREE.OrthographicCamera(-span / 2, span / 2, 4, 0, .1, 20);
  camera.position.z = 8;
  try {
    renderer = new THREE.WebGLRenderer({canvas, alpha: true, antialias: true, powerPreference: 'low-power'});
    renderer.toneMapping = THREE.ACESFilmicToneMapping;
    renderer.toneMappingExposure = 1.12;
    stage.buildFruit();
  } catch (error) {
    renderer?.dispose();
    stage.disposeStage();
    return;
  }
  function draw(now) {
    frame = 0;
    if (document.hidden || !inView || !canvas.width || !canvas.height) return;
    const mode = document.documentElement.dataset.motion;
    const still = reduced.matches || mode === 'static';
    const gentle = mode === 'reduced';
    const delta = previous === null ? 0 : Math.max(0, Math.min(70, now - previous));
    previous = now;
    if (!still) clock += delta * (gentle ? .00071 : .001);
    const pose = poseOrange(stage, still ? 0 : clock, delta, still ? 0 : gentle ? .68 : 1);
    root.style.setProperty('--perch', pose.x * 100 + '%');
    root.style.setProperty('--contact', pose.contact);
    root.style.setProperty('--spark', pose.spark);
    root.style.setProperty('--lift', -pose.drift * 245 + '%');
    renderer.render(stage.scene, camera);
    root.classList.add('is-ready');
    if (!still) frame = requestAnimationFrame(draw);
  }
  function refresh() {
    cancelAnimationFrame(frame);
    frame = 0;
    previous = null;
    if (!document.hidden && inView) frame = requestAnimationFrame(draw);
  }
  const size = new ResizeObserver(() => {
    const {width, height} = root.getBoundingClientRect();
    if (!width || !height) return;
    camera.top = span * height / width;
    camera.updateProjectionMatrix();
    renderer.setPixelRatio(Math.min(2.5, Math.max(1.75, window.devicePixelRatio)));
    renderer.setSize(width, height, false);
    refresh();
  });
  const visibility = new IntersectionObserver(entries => {
    inView = entries[0].isIntersecting;
    refresh();
  });
  function dispose() {
    cancelAnimationFrame(frame);
    visibility.disconnect();
    size.disconnect();
    document.removeEventListener('visibilitychange', refresh);
    document.removeEventListener('autodev:appearance', refresh);
    reduced.removeEventListener('change', refresh);
    canvas.removeEventListener('webglcontextlost', dispose);
    window.removeEventListener('pagehide', leave);
    stage.disposeStage();
    renderer.dispose();
    root.classList.remove('is-ready');
    for (const property of ['--perch', '--contact', '--spark', '--lift']) root.style.removeProperty(property);
  }
  function leave(event) { if (!event.persisted) dispose(); }
  canvas.addEventListener('webglcontextlost', dispose);
  window.addEventListener('pagehide', leave);
  document.addEventListener('visibilitychange', refresh);
  document.addEventListener('autodev:appearance', refresh);
  reduced.addEventListener('change', refresh);
  size.observe(root);
  visibility.observe(root);
}
