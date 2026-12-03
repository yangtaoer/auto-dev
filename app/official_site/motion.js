const clamp = (value) => Math.max(0, Math.min(1, value));

function lazyScene(canvas, load, applyView) {
  let renderer;
  let factory;
  let loading = false;
  let active = false;

  function sync() {
    if (active && renderer === undefined) {
      if (factory) {
        try { renderer = factory(canvas); } catch { renderer = null; }
      } else if (!loading) {
        loading = true;
        load().then((create) => {
          factory = create;
          sync();
        }).catch(() => { renderer = null; });
      }
    }
    if (renderer) {
      applyView(renderer);
      renderer.setActive(active);
    }
  }

  return {
    setActive(value) { active = value; sync(); },
    updateView() { if (renderer) applyView(renderer); },
  };
}

export function createMotionScenes() {
  const root = document.documentElement;
  const masthead = document.querySelector(".masthead");
  const hero = document.querySelector(".hero");
  const art = hero.querySelector(".hero-art");
  const product = document.getElementById("workflow");
  const desk = product.querySelector(".desk-crop");
  const architecture = document.getElementById("platform");
  const relay = document.getElementById("relay");
  const downloads = document.getElementById("download");
  const phone = downloads.querySelector(".mobile-crop");
  const sections = [hero, product, architecture, downloads];
  const finePointer = matchMedia("(hover: hover) and (pointer: fine)");
  const observed = "IntersectionObserver" in window;
  let active = false;
  let scrollFrame = 0;
  let heroVisible = false;
  let engineVisible = false;
  let exit = 0;
  let pointerX = 0;
  let pointerY = 0;
  let phase = 0;

  const copper = lazyScene(document.getElementById("hero-loop"),
    () => import("./copper-loop.js?v=51").then((module) => module.createCopperLoop),
    (scene) => scene.setView(exit, pointerX, pointerY));
  const optics = lazyScene(document.getElementById("engine-optics"),
    () => import("./architecture-scene.js?v=52").then((module) => module.createArchitectureScene),
    (scene) => scene.setStage(phase));

  function syncScenes() {
    copper.setActive(active && heroVisible);
    optics.setActive(active && engineVisible);
  }

  // Read layout before writing transforms. The studio photo and its live screen move together.
  function paintScroll() {
    scrollFrame = 0;
    if (!active) return;
    const height = root.clientHeight;
    const distance = root.scrollHeight - height;
    const header = masthead.offsetHeight;
    const heroBox = hero.getBoundingClientRect();
    const deskBox = desk.getBoundingClientRect();
    const relayBox = relay.getBoundingClientRect();
    const phoneBox = phone.getBoundingClientRect();
    if (!observed) {
      const inView = (box) => box.bottom > 0 && box.top < height;
      heroVisible = inView(art.getBoundingClientRect());
      engineVisible = inView(relayBox);
      for (const section of sections) section.classList.toggle("in-view", inView(section.getBoundingClientRect()));
      syncScenes();
    }
    const travel = (box) => clamp((height - box.top) / (height + box.height));
    const arrival = clamp((height * .98 - relayBox.top) / (height * .53));
    exit = clamp((header - heroBox.top) / Math.max(1, heroBox.height));
    root.style.setProperty("--page-read", distance > 0 ? clamp(window.scrollY / distance) : 0);
    hero.style.setProperty("--hero-lift", (exit * 38).toFixed(1) + "px");
    product.style.setProperty("--desk-travel", ((travel(deskBox) - .5) * Math.min(17, deskBox.height * .025)).toFixed(1) + "px");
    architecture.style.setProperty("--engine-zoom", (.973 + arrival * .027).toFixed(4));
    architecture.style.setProperty("--engine-lift", ((1 - arrival) * 12).toFixed(1) + "px");
    downloads.style.setProperty("--metal-travel", ((travel(phoneBox) - .5) * Math.min(18, phoneBox.height * .025)).toFixed(1) + "px");
    copper.updateView();
  }

  function queueScroll() {
    if (active && !scrollFrame) scrollFrame = requestAnimationFrame(paintScroll);
  }

  if (observed) {
    const visibility = new IntersectionObserver((entries) => {
      for (const entry of entries) {
        entry.target.classList.toggle("in-view", entry.isIntersecting);
        if (entry.target === art) heroVisible = entry.isIntersecting;
        if (entry.target === relay) engineVisible = entry.isIntersecting;
      }
      syncScenes();
      queueScroll();
    });
    for (const node of [...sections, art, relay]) visibility.observe(node);
  }

  hero.addEventListener("pointermove", (event) => {
    if (!active || !finePointer.matches) return;
    const box = hero.getBoundingClientRect();
    pointerX = clamp((event.clientX - box.left) / box.width) * 2 - 1;
    pointerY = clamp((event.clientY - box.top) / box.height) * 2 - 1;
    copper.updateView();
  });
  hero.addEventListener("pointerleave", () => {
    pointerX = pointerY = 0;
    copper.updateView();
  });
  window.addEventListener("scroll", queueScroll, { passive: true });
  window.addEventListener("resize", queueScroll);
  if ("ResizeObserver" in window) new ResizeObserver(queueScroll).observe(document.body);
  document.fonts?.ready.then(queueScroll);

  return {
    setActive(value) {
      active = value;
      root.classList.toggle("motion-live", active);
      if (!active) {
        cancelAnimationFrame(scrollFrame);
        scrollFrame = 0;
      }
      syncScenes();
      queueScroll();
    },
    setEngineStage(value) {
      phase = value;
      optics.updateView();
    },
  };
}
