/* Shared by the desktop console, Q&A and the mobile workspace. */
(() => {
  'use strict';

  const html = document.documentElement;
  const media = matchMedia('(prefers-reduced-motion: reduce)');
  const tau = Math.PI * 2;
  const {sin, cos, abs, min, max} = Math;
  const clamp = (value, low, high) => min(high, max(low, value));
  const surfaces = new Map();
  const animations = new Set();
  const sceneByTheme = {
    'mint-garden': 'garden', 'moon-courtyard': 'moon', 'sky-atelier': 'sky', 'autumn-court': 'autumn',
    'paper-workshop': 'paper', 'deep-ocean': 'ocean', 'orbital-station': 'space',
    'porcelain-studio': 'porcelain', 'pixel-arcade': 'arcade', 'ink-gallery': 'gallery',
  };
  let habitat = 'garden';
  let pulse = 0;
  const cursor = {x: .5, y: .5, goalX: .5, goalY: .5};
  let mode, frameId = 0, previousFrame = 0, elapsed = 0, impulse = 0;

  function colors(canvas) {
    const css = getComputedStyle(canvas);
    const token = (key, fallback) => css.getPropertyValue(key).trim() || fallback;
    return {
      sea: token('--motion-sea', '#11896e'),
      sun: token('--motion-sun', '#ff6635'),
      glint: token('--motion-glint', '#ffc15d'),
      sky: token('--motion-sky', '#49bbb0'),
    };
  }

  function gradient(ctx, width, stops) {
    const stroke = ctx.createLinearGradient(0, 0, width, 0);
    for (const [offset, color] of stops) stroke.addColorStop(offset, color);
    return stroke;
  }

  function measure(surface) {
    const {canvas, ctx} = surface;
    const width = canvas.clientWidth, height = canvas.clientHeight;
    surface.width = width;
    surface.height = height;
    if (!width || !height) return;
    const ratio = min(window.devicePixelRatio || 1, 2, Math.sqrt(850000 / (width * height)));
    canvas.width = Math.round(width * ratio);
    canvas.height = Math.round(height * ratio);
    ctx.setTransform(canvas.width / width, 0, 0, canvas.height / height, 0, 0);
    const ink = surface.ink = colors(canvas);
    surface.paints = [
      gradient(ctx, width, [[0, ink.sea], [.28, ink.sky], [.52, ink.sea], [.78, ink.sky], [1, ink.sea]]),
      gradient(ctx, width, [[0, ink.sun], [.33, ink.glint], [.55, ink.sun], [.8, ink.glint], [1, ink.sun]]),
    ];
    surface.dirty = true;
  }

  function glimmer(ctx, x, y, size, color, alpha) {
    ctx.save();
    ctx.translate(x, y);
    ctx.globalAlpha = alpha;
    ctx.fillStyle = color;
    ctx.beginPath();
    ctx.arc(0, 0, size * .45, 0, tau);
    ctx.fill();
    ctx.beginPath();
    ctx.moveTo(0, -size * 1.7);
    ctx.quadraticCurveTo(size * .06, 0, size * 1.45, 0);
    ctx.quadraticCurveTo(size * .06, 0, 0, size * 1.7);
    ctx.quadraticCurveTo(-size * .06, 0, -size * 1.45, 0);
    ctx.quadraticCurveTo(-size * .06, 0, 0, -size * 1.7);
    ctx.fill();
    ctx.fillStyle = '#fff';
    ctx.beginPath();
    ctx.arc(0, 0, size * .26, 0, tau);
    ctx.fill();
    ctx.restore();
  }

  function tracer(ctx, color, radius, coordinates) {
    const [x, y] = coordinates[0];
    ctx.save();
    // Use the same ink at every radius, including on transparent WebView canvases.
    ctx.fillStyle = color;
    for (let ring = 12; ring > 0; ring--) {
      ctx.globalAlpha = .042 * (1 - ring / 14);
      ctx.beginPath();
      ctx.arc(x, y, radius * (.5 + ring * .29), 0, tau);
      ctx.fill();
    }
    ctx.strokeStyle = color;
    ctx.lineCap = 'round';
    for (let i = 1; i < coordinates.length; i++) {
      const fade = 1 - i / coordinates.length;
      ctx.globalAlpha = fade * .92;
      ctx.lineWidth = .65 + radius * .58 * fade;
      ctx.beginPath();
      ctx.moveTo(...coordinates[i - 1]);
      ctx.lineTo(...coordinates[i]);
      ctx.stroke();
    }
    glimmer(ctx, x, y, radius, color, 1);
    ctx.restore();
  }

  // Match the silhouettes drifting around the 3D fruit, at a much lower density.
  function mote(ctx, x, y, radius, color, angle, alpha) {
    if (habitat === 'space' || habitat === 'moon') {
      glimmer(ctx, x, y, radius, color, alpha);
      return;
    }
    ctx.save();
    ctx.translate(x, y);
    ctx.globalAlpha = alpha;
    ctx.strokeStyle = ctx.fillStyle = color;
    ctx.lineWidth = 1;
    ctx.beginPath();
    if (habitat === 'arcade') {
      const n = Math.round(radius / 2);
      ctx.fillRect(-n * 2, -n / 2, n * 4, n);
      ctx.fillRect(-n / 2, -n * 2, n, n * 4);
    } else if (habitat === 'gallery' || habitat === 'ocean') {
      ctx.arc(0, 0, radius, 0, tau);
      ctx.stroke();
      ctx.beginPath();
      ctx.arc(-radius * .28, -radius * .32, radius * .22, 0, tau);
      ctx.fill();
    } else if (habitat === 'sky') {
      ctx.arc(0, 0, radius, -.2, Math.PI * 1.4);
      ctx.quadraticCurveTo(-radius, -radius, -radius * 3, 0);
      ctx.stroke();
    } else if (habitat === 'paper') {
      ctx.rotate(angle * .4);
      ctx.moveTo(-radius, -radius);
      ctx.lineTo(1.7 * radius, 0);
      ctx.lineTo(-radius, radius);
      ctx.lineTo(-radius * .42, 0);
      ctx.fill();
    } else {
      ctx.rotate(angle);
      ctx.scale(radius, radius * (.58 + .24 * cos(angle)));
      ctx.moveTo(-1.4, 0);
      ctx.quadraticCurveTo(0, -1.86, 1.4, 0);
      ctx.quadraticCurveTo(0, 1.86, -1.4, 0);
      ctx.fill();
    }
    ctx.restore();
  }

  function signature(surface, t) {
    const {ctx, width, height, ink, paints} = surface;
    const amp = height * (.21 + .053 * pulse);
    const path = (u, lane) => {
      const angle = u * 7.1 - t * .73;
      const y = height * .5 + amp * sin(angle) * sin(u * Math.PI)
        + lane * height * .13 * cos(angle * 1.55 + t * .4);
      return [u * width, y];
    };
    for (let i = -5; i <= 5; i++) {
      ctx.strokeStyle = paints[i < 0 ? 1 : 0];
      ctx.globalAlpha = i === 0 ? .7 : .24;
      ctx.lineWidth = i === 0 ? 1.2 : .75;
      ctx.beginPath();
      for (let step = 0; step <= 60; step++) ctx.lineTo(...path(step / 60, i / 5));
      ctx.stroke();
    }
    for (let i = 0; i < 5; i++) {
      const u = (t * .068 + i * .2) % 1;
      const [x, y] = path(u, cos(i * 3.8) * 1.4);
      mote(ctx, x, y, 3.8 + pulse, i % 2 ? ink.sun : ink.sea, t * 1.2 + i, sin(u * Math.PI) * .9);
    }
  }

  function loop(surface, t) {
    const {ctx, width, height, ink, paints} = surface;
    const reach = min(width * .43, height * 2.1);
    const lift = min(height * .31, reach * .34);
    const center = width * .5 + reach * (cursor.x - .5) * .09;
    const twist = .23 * sin(t * .64) + (cursor.y - .5) * .23;
    const thickness = lift * (.32 + .065 * sin(t * 1.1) + pulse * .06 + impulse * .09);
    const travel = t * .66;
    const point = (angle, lane) => {
      const spread = thickness * lane;
      const depth = sin(angle);
      return [
        center + cos(angle) * (reach + spread * sin(2 * angle + t)),
        height / 2 + lift * sin(2 * angle) + lift * twist * cos(angle)
          + spread * (1.15 * cos(3 * angle + t * .75) + .38 * depth),
      ];
    };
    const count = 14;
    for (let side = 0; side < 2; side++) {
      const start = Math.PI * side;
      ctx.strokeStyle = paints[side];
      for (let line = -count; line <= count; line++) {
        const lane = line / count;
        ctx.beginPath();
        for (let j = 0; j <= 74; j++) {
          const [x, y] = point(start + Math.PI * j / 74, lane);
          if (j) ctx.lineTo(x, y);
          else ctx.moveTo(x, y);
        }
        ctx.globalAlpha = line === 0 ? .72 : .13 + .19 * (1 - abs(lane));
        ctx.lineWidth = line === 0 ? 1.2 : .65;
        ctx.stroke();
      }
      for (let i = 0; i < 17; i++) {
        const a = start + ((i * .619 + travel / tau) % 1) * Math.PI;
        const [x, y] = point(a, sin(i * 43.1) * 1.6);
        ctx.globalAlpha = .35 + .35 * cos(t * 1.8 + i);
        ctx.fillStyle = side ? ink.sun : ink.sea;
        ctx.beginPath();
        ctx.arc(x, y, .8 + .45 * sin(i), 0, tau);
        ctx.fill();
      }
    }
    for (let i = 0; i < 2; i++) {
      const a = travel + Math.PI * i;
      const radius = 4.8 + .75 * cos(a) + pulse * .45 + impulse * 1.6;
      const path = Array.from({length: 22}, (_, j) => point(a - j * .027, .27 * sin(t + i)));
      tracer(ctx, sin(a) < 0 ? ink.sun : ink.sea, radius, path);
    }
  }

  // Sample each spine once. Vary the cross section along it to fold the
  // parallel strands into a translucent ribbon, then run lights along the crest.
  function tide(surface, t) {
    const {ctx, width, height, ink, paints, kind} = surface;
    const banner = kind === 'banner';
    const steps = Math.ceil(clamp(width / 11, 52, 170));
    const bands = 2;
    const amplitude = .135 + .018 * pulse + .038 * impulse;
    const pointer = (cursor.y - .5) * .17;
    for (let band = 0; band < bands; band++) {
      const phase = t * (.32 + band * .046) + band * 2.08;
      const spine = [];
      for (let j = 0; j <= steps; j++) {
        const u = j / steps;
        const a = u * 5.45 + phase;
        const crest = .59 + band * .046 + amplitude * sin(a)
          + .095 * cos(2.14 * a - phase * 1.48) + pointer * cos((u - cursor.x) * 5);
        const fold = .145 * sin(a * 1.37 - phase * .83) + .053 * cos(a * 3 + t * .37);
        spine.push([u * width, height * crest, height * fold]);
      }
      ctx.strokeStyle = paints[band % 2];
      const strands = banner ? 10 : 16;
      ctx.beginPath();
      for (const [x, y, spread] of spine) ctx.lineTo(x, y + spread);
      for (let j = steps; j >= 0; j--) {
        const [x, y, spread] = spine[j];
        ctx.lineTo(x, y - spread);
      }
      ctx.closePath();
      ctx.fillStyle = paints[band % 2];
      ctx.globalAlpha = .06;
      ctx.fill();
      for (let i = 0; i <= strands; i++) {
        const lane = i / strands * 2 - 1;
        ctx.globalAlpha = i % 6 === 0 ? .32 : .14;
        ctx.lineWidth = i % 6 === 0 ? 1.15 : .7;
        ctx.beginPath();
        for (const [x, y, spread] of spine) ctx.lineTo(x, y + spread * lane);
        ctx.stroke();
      }
      const direction = band === 1 ? -1 : 1;
      const distance = ((t * (.054 + band * .011) + .11 + band * .23) % 1) * 1.32 - .16;
      const path = [];
      for (let j = 0; j < 22; j++) {
        const u = distance - j * .007;
        const index = (direction === 1 ? u : 1 - u) * steps;
        if (index < 0 || index >= steps) continue;
        const base = Math.floor(index);
        const a = spine[base], b = spine[base + 1];
        const y = a[1] + a[2] * .56;
        path.push([index * width / steps, y + (b[1] + b[2] * .56 - y) * (index - base)]);
      }
      if (path.length && distance <= 1) {
        tracer(ctx, band === 1 ? ink.sun : ink.sea, banner ? 3.5 : 5.4 + impulse * 3, path);
      }
      for (let i = 0; i < (banner ? 8 : 19); i++) {
        const u = (t * (.026 + (i % 5) * .006) + i * .618 + band * .271) % 1;
        const j = Math.floor(steps * u);
        const blend = steps * u - j;
        const y = spine[j][1] * (1 - blend) + spine[j + 1][1] * blend
          + spine[j][2] * sin(i * 18.4) - (.5 + .5 * sin(i * 7.3)) * height * .22;
        const alpha = min(1, u * 16, (1 - u) * 16) * (.55 + .4 * sin(t * 1.24 + i * 2));
        const color = band === 1 ? ink.sun : ink.sea;
        if (i % 3 === 0) {
          const drift = (t * .083 + i * .37) % 1;
          const rising = ['ocean', 'moon', 'sky', 'space'].includes(habitat);
          const altitude = (rising ? drift : 1 - drift) * height * .23;
          mote(ctx, width * u, y - altitude, (banner ? 2.8 : 4.4) + .8 * sin(i + t) + pulse,
            color, i + t * .85, alpha * sin(Math.PI * drift));
        }
        else {
          ctx.globalAlpha = alpha * .73;
          ctx.fillStyle = color;
          ctx.beginPath();
          ctx.arc(width * u, y, .95 + .55 * sin(i), 0, tau);
          ctx.fill();
        }
      }
    }
  }

  function visible(surface) {
    return surface.inView && surface.width && surface.height && !surface.covered;
  }

  function draw(now) {
    frameId = 0;
    if (document.hidden) return;
    const delta = previousFrame ? now - previousFrame : 0;
    if (mode === 'full' && previousFrame && delta < 31) {
      frameId = requestAnimationFrame(draw);
      return;
    }
    previousFrame = now;
    elapsed += min(delta, 75) * .001 * (1 + impulse * 1.6);
    const scene = window.sidebarCharacter?.scene;
    const beat = scene && !scene.paused() ? scene.pulse : max(0, sin(elapsed * 2.08 - .38)) ** 2;
    pulse = mode === 'full' ? beat : 0;
    impulse *= .93;
    cursor.x += (cursor.goalX - cursor.x) * .09;
    cursor.y += (cursor.goalY - cursor.y) * .09;
    let moving = false;
    for (const surface of surfaces.values()) {
      if (!visible(surface) || (mode !== 'full' && !surface.dirty)) continue;
      const {ctx, width, height, kind} = surface;
      ctx.clearRect(0, 0, width, height);
      ctx.save();
      const time = mode === 'full' ? elapsed : 0;
      if (kind === 'signature') signature(surface, time);
      else if (kind === 'horizon' || kind === 'banner') tide(surface, time);
      else loop(surface, time);
      ctx.restore();
      surface.dirty = false;
      moving = true;
    }
    if (moving && mode === 'full') frameId = requestAnimationFrame(draw);
  }

  function resume() {
    if (!frameId && !document.hidden && Array.from(surfaces.values()).some(visible)) {
      previousFrame = 0;
      frameId = requestAnimationFrame(draw);
    }
  }

  function configure() {
    habitat = window.__THEME__?.scene || html.dataset.habitat || sceneByTheme[html.dataset.theme] || 'garden';
    mode = media.matches ? 'static' : html.dataset.motion || 'full';
    html.dataset.effects = mode;
    if (mode !== 'full') {
      impulse = 0;
      cursor.x = cursor.y = cursor.goalX = cursor.goalY = .5;
      for (const animation of animations) animation.cancel();
    }
    for (const surface of surfaces.values()) measure(surface);
    resume();
  }

  function play(target, frames, timing, dispose = false) {
    if (!target?.animate || mode !== 'full' || document.hidden) {
      if (dispose) target.remove();
      return;
    }
    const animation = target.animate(frames, timing);
    animations.add(animation);
    animation.oncancel = animation.onfinish = () => {
      animations.delete(animation);
      if (dispose) target.remove();
    };
  }

  function spark(parent, kind) {
    const bit = document.createElement('i');
    bit.className = kind;
    bit.setAttribute('aria-hidden', 'true');
    parent.append(bit);
    return bit;
  }

  // A finite fan of petals with drag and gravity. No particle layer runs at rest.
  function burst(target, large = false) {
    if (mode !== 'full' || document.hidden || !target?.isConnected) return;
    const box = target.getBoundingClientRect();
    if (!box.width || !box.height || box.bottom < 0 || box.top >= innerHeight) return;
    const layer = spark(document.body, 'motion-burst');
    layer.style.left = (box.left + box.width * .5) + 'px';
    layer.style.top = (box.top + box.height * .5) + 'px';
    const radius = large ? 128 : 65;
    const count = large ? 32 : 15;
    for (let index = 0; index < count; index++) {
      const petal = spark(layer, 'motion-petal');
      const direction = tau * index / count;
      const speed = radius * (.55 + Math.random() * .62);
      const frames = [];
      for (let j = 0; j <= 12; j++) {
        const u = j / 12;
        const distance = speed * (1 - Math.exp(-3.3 * u));
        const x = cos(direction) * distance + sin(6 * u + index) * 6 * u;
        const y = (sin(direction) - .52) * distance + radius * .82 * u * u;
        frames.push({
          transform: 'translate(' + x + 'px,' + y + 'px) rotate(' + (index * 36 + 235 * u) + 'deg) rotateY(' +
            (u * (index % 2 ? 470 : 210)) + 'deg) scale(' + (1.12 - .52 * u) + ')',
          opacity: min(1, (1 - u) * 3, u * 9),
        });
      }
      play(petal, frames, {duration: 840 + (index % 6) * 72, delay: index % 5 * 16, fill: 'both'});
    }
    play(layer, [{opacity: 1}, {opacity: 1}], {duration: 1300}, true);
  }

  function signal(source, target, tone) {
    if (mode !== 'full' || document.hidden || !source || !target?.isConnected) return;
    const start = source.getBoundingClientRect(), end = target.getBoundingClientRect();
    if (!start.width || !end.width || end.bottom < 0 || end.top > innerHeight) return;
    const x = start.left + start.width / 2, y = start.top + start.height / 2;
    const dx = end.left + min(end.width / 2, 110) - x;
    const dy = end.top + min(end.height / 2, 48) - y;
    const layer = spark(document.body, 'motion-flight');
    layer.dataset.tone = tone;
    const frames = [];
    for (let j = 0; j <= 26; j++) {
      const u = j / 26;
      const px = x + u * dx;
      const py = y + u * dy - 4 * u * (1 - u) * min(105, abs(dx) * .17);
      frames.push({transform: 'translate(' + px + 'px,' + py + 'px)', opacity: min(1, 9 * u, 10 * (1 - u))});
    }
    for (let i = 0; i < 12; i++) {
      const dot = spark(layer, 'motion-comet');
      dot.style.scale = String(1 - i * .073);
      play(dot, frames, {duration: 720, delay: 15 * i, easing: 'cubic-bezier(.35,.07,.37,1)', fill: 'both'});
    }
    play(layer, [{opacity: 1}, {opacity: 1}], {duration: 900}, true);
    play(target, [
      {boxShadow: '0 0 0 0 transparent'},
      {boxShadow: '0 0 0 3px var(--motion-sea)', offset: .25},
      {boxShadow: '0 0 0 10px transparent'},
    ], {duration: 620, delay: 620});
  }

  function reveal(node, index = 0) {
    if (index > 11) return;
    play(node, [
      {opacity: 0, translate: '0 14px', scale: '.986'},
      {opacity: 1, translate: '0 0', scale: '1'},
    ], {duration: 475, delay: index * 44, fill: 'backwards', easing: 'cubic-bezier(.19,.78,.21,1)'});
  }

  function advance(card) {
    if (mode !== 'full') return;
    impulse = .84;
    const step = card.querySelector('[aria-current="step"] i');
    if (!step) return;
    play(step, [{scale: '.7'}, {scale: '1.48', offset: .45}, {scale: '1'}], {duration: 580, easing: 'ease-out'});
  }

  function metrics(group, values) {
    const previous = group.dataset.motionValues?.split(',');
    group.dataset.motionValues = values.join(',');
    if (mode !== 'full') return;
    group.querySelectorAll('.metric-value b, .metric strong').forEach((node, i) => {
      if (!node.getClientRects().length || previous?.[i] === String(values[i])) return;
      play(node, [
        {opacity: .25, transform: 'perspective(230px) translateY(10px) rotateX(-62deg)'},
        {opacity: 1, transform: 'perspective(230px) translateY(-2px) rotateX(10deg)', offset: .68},
        {opacity: 1, transform: 'none'},
      ], {duration: 590, delay: i * 42, fill: 'backwards', easing: 'cubic-bezier(.22,.8,.28,1)'});
    });
  }

  const observer = new IntersectionObserver(entries => {
    for (const entry of entries) surfaces.get(entry.target).inView = entry.isIntersecting;
    resume();
  });
  const size = new ResizeObserver(entries => {
    for (const entry of entries) measure(surfaces.get(entry.target));
    resume();
  });
  for (const canvas of document.querySelectorAll('[data-ribbon]')) {
    const ctx = canvas.getContext('2d');
    if (!ctx) continue;
    surfaces.set(canvas, {canvas, ctx, kind: canvas.dataset.ribbon, inView: false});
    size.observe(canvas);
    observer.observe(canvas);
  }

  const horizon = surfaces.get(document.querySelector('.motion-horizon'));
  function fitHorizon() {
    if (!horizon) return;
    const panel = document.querySelector('.main-stage > .view.active');
    const content = panel?.querySelectorAll(':scope > :is(.dashboard-fold, .active-pipeline, .system-release-history):not([hidden])');
    const bottom = content?.[content.length - 1]?.getBoundingClientRect().bottom;
    horizon.covered = Boolean(bottom && bottom >= innerHeight - 10);
    horizon.canvas.classList.toggle('is-covered', horizon.covered);
    resume();
  }
  if (horizon) {
    const layout = new ResizeObserver(fitHorizon);
    for (const node of document.querySelectorAll('.dashboard-fold, #active-pipeline, .system-release-history')) layout.observe(node);
    for (const panel of document.querySelectorAll('#view-dashboard, #view-system-releases')) {
      panel.addEventListener('scroll', fitHorizon, {passive: true});
    }
    document.addEventListener('autodev:view', fitHorizon);
  }
  document.addEventListener('pointermove', event => {
    if (mode !== 'full' || event.pointerType === 'touch') return;
    cursor.goalX = event.clientX / innerWidth;
    cursor.goalY = event.clientY / innerHeight;
  }, {passive: true});
  document.addEventListener('click', event => {
    if (mode !== 'full') return;
    const button = event.target.closest('button, .nav-item, summary, [role="button"], .tabbar a');
    if (!button || button.disabled) return;
    if (button.id === 'sidebar-orb-character') {
      impulse = 1;
      burst(button, true);
    } else {
      play(button, [{scale: '.96'}, {scale: '1.018', offset: .64}, {scale: '1'}],
        {duration: 290, easing: 'cubic-bezier(.2,.6,.3,1)'});
    }
  }, true);
  document.addEventListener('autodev:task-stage', event => {
    const panel = document.getElementById('task-panel-' + event.detail.stage);
    if (panel && !panel.hidden) reveal(panel);
  });
  document.getElementById('dashboard-statistics')?.addEventListener('toggle', event => {
    if (!event.target.open) return;
    const group = document.getElementById('metrics');
    if (group.dataset.motionValues) {
      const values = group.dataset.motionValues.split(',');
      delete group.dataset.motionValues;
      metrics(group, values);
    }
  });
  document.addEventListener('autodev:appearance', configure);
  media.addEventListener('change', configure);
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) {
      cancelAnimationFrame(frameId);
      frameId = 0;
      for (const animation of animations) animation.cancel();
    } else resume();
  });
  window.addEventListener('pageshow', resume);
  configure();
  window.AutoDevMotion = {signal, burst, reveal, advance, metrics};
})();
