const clamp = (value) => Math.max(0, Math.min(1, value));

// One scroll read per paint. Only the hero's visible WebGL canvas needs a continuous frame loop.
export function createMotionScenes() {
  const root = document.documentElement;
  const masthead = document.querySelector(".masthead");
  const hero = document.querySelector(".hero");
  const art = hero.querySelector(".hero-art");
  const canvas = document.getElementById("hero-loop");
  const product = document.getElementById("workflow");
  const gallery = product.querySelector(".gallery");
  const architecture = document.getElementById("platform");
  const relay = document.getElementById("relay");
  const downloads = document.getElementById("download");
  const spread = downloads.querySelector(".download-spread");
  const sections = [hero, product, architecture, downloads];
  const finePointer = matchMedia("(hover: hover) and (pointer: fine)");
  const hasObserver = "IntersectionObserver" in window;
  let active = false;
  let scrollFrame = 0;
  let heroVisible = false;
  let renderer;
  let factory;
  let loadingRenderer = false;
  let exit = 0;
  let pointerX = 0;
  let pointerY = 0;

  function syncRenderer() {
    const running = active && heroVisible;
    if (running && renderer === undefined) {
      if (factory) {
        renderer = factory(canvas);
      } else if (!loadingRenderer) {
        loadingRenderer = true;
        import("./copper-loop.js?v=51").then((module) => {
          factory = module.createCopperLoop;
          syncRenderer();
        }).catch(() => {
          renderer = null;
        });
      }
    }
    if (renderer) {
      renderer.setView(exit, pointerX, pointerY);
      renderer.setActive(running);
    }
  }

  function paintScroll() {
    scrollFrame = 0;
    if (!active) return;
    const height = root.clientHeight;
    const distance = root.scrollHeight - height;
    const header = masthead.offsetHeight;
    const heroBox = hero.getBoundingClientRect();
    const galleryBox = gallery.getBoundingClientRect();
    const relayBox = relay.getBoundingClientRect();
    const downloadBox = spread.getBoundingClientRect();
    if (!hasObserver) {
      const inView = (box) => box.bottom > 0 && box.top < height;
      heroVisible = inView(art.getBoundingClientRect());
      for (const section of sections) section.classList.toggle("in-view", inView(section.getBoundingClientRect()));
      syncRenderer();
    }
    // Progress reverses naturally on scroll-up, including jumps from anchor links.
    const entry = (box) => clamp((height * .98 - box.top) / (height * .53));
    const travel = (box) => clamp((height - box.top) / (height + box.height));
    const galleryArrival = entry(galleryBox);
    const relayArrival = entry(relayBox);
    exit = clamp((header - heroBox.top) / Math.max(1, heroBox.height));
    root.style.setProperty("--page-read", distance > 0 ? clamp(window.scrollY / distance) : 0);
    hero.style.setProperty("--hero-lift", (exit * 38).toFixed(1) + "px");
    product.style.setProperty("--console-enter", ((1 - galleryArrival) * 34).toFixed(1) + "px");
    product.style.setProperty("--phone-enter", ((1 - galleryArrival) * 60).toFixed(1) + "px");
    architecture.style.setProperty("--relay-scale", (.946 + relayArrival * .054).toFixed(4));
    architecture.style.setProperty("--relay-lift", ((1 - relayArrival) * 23).toFixed(1) + "px");
    downloads.style.setProperty("--metal-travel", ((travel(downloadBox) - .5) * 38).toFixed(1) + "px");
    renderer?.setView(exit, pointerX, pointerY);
  }

  function queueScroll() {
    if (active && !scrollFrame) scrollFrame = requestAnimationFrame(paintScroll);
  }

  if (hasObserver) {
    const visible = new IntersectionObserver((entries) => {
      for (const entry of entries) {
        entry.target.classList.toggle("in-view", entry.isIntersecting);
        if (entry.target === art) heroVisible = entry.isIntersecting;
      }
      syncRenderer();
      queueScroll();
    });
    for (const node of [...sections, art]) visible.observe(node);
  }

  hero.addEventListener("pointermove", (event) => {
    if (!active || !finePointer.matches) return;
    const box = hero.getBoundingClientRect();
    pointerX = clamp((event.clientX - box.left) / box.width) * 2 - 1;
    pointerY = clamp((event.clientY - box.top) / box.height) * 2 - 1;
    renderer?.setView(exit, pointerX, pointerY);
  });
  hero.addEventListener("pointerleave", () => {
    pointerX = pointerY = 0;
    renderer?.setView(exit, 0, 0);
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
      syncRenderer();
      queueScroll();
    },
  };
}
