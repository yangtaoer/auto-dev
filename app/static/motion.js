/* Shared by the desktop console, Q&A and the mobile workspace. */
(() => {
  'use strict';

  const html = document.documentElement;
  const media = matchMedia('(prefers-reduced-motion: reduce)');
  const tau = Math.PI * 2;
  const {sin, cos, abs, min} = Math;
  const animations = new Set();
  let mode;

  // Only short, event-driven feedback lives here. No canvas or animation loop at rest.
  function configure() {
    mode = media.matches ? 'static' : html.dataset.motion || 'full';
    html.dataset.effects = mode;
    if (mode !== 'full') {
      for (const animation of animations) animation.cancel();
    }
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

  document.addEventListener('click', event => {
    if (mode !== 'full') return;
    const button = event.target.closest('button, .nav-item, summary, [role="button"], .tabbar a');
    if (!button || button.disabled) return;
    if (button.id === 'sidebar-orb-character') {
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
  document.addEventListener('autodev:appearance', configure);
  media.addEventListener('change', configure);
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) for (const animation of animations) animation.cancel();
  });
  configure();
  window.AutoDevMotion = {signal, burst, reveal, advance, metrics};
})();
