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

// The geometry, moving reflection and turntable are rendered together in Blender.
// Scrubbing seeks the original frames. No frame decoding while offscreen.
function brandFilm(art) {
  const video = art.querySelector("video");
  let playing = false;
  let drag = null;
  let failed = false;

  function sync() {
    if (!playing || drag || failed) {
      video.pause();
      return;
    }
    if (!video.hasAttribute("src")) video.src = video.dataset.src;
    video.play().catch((error) => {
      // Interruption by a scroll or a dialog is normal. Keep the still on autoplay denial.
      if (error.name !== "AbortError") art.classList.remove("film-ready");
    });
  }
  video.addEventListener("playing", () => art.classList.add("film-ready"));
  video.addEventListener("error", () => {
    failed = true;
    art.classList.remove("film-ready");
  });
  art.addEventListener("pointerdown", (event) => {
    if (!playing || !event.isPrimary || event.button !== 0 || !Number.isFinite(video.duration)) return;
    drag = { id: event.pointerId, x: event.clientX, time: video.currentTime };
    art.setPointerCapture(event.pointerId);
    sync();
  });
  art.addEventListener("pointermove", (event) => {
    if (drag?.id !== event.pointerId) return;
    const dx = (event.clientX - drag.x) / art.clientWidth;
    video.currentTime = ((drag.time / video.duration + dx) % 1 + 1) % 1 * video.duration;
  });
  art.addEventListener("lostpointercapture", () => { drag = null; sync(); });

  return {
    setActive(active) {
      if (playing === active) return;
      playing = active;
      if (!active) drag = null;
      sync();
    },
  };
}

export function createMotionScenes() {
  const root = document.documentElement;
  const masthead = document.querySelector(".masthead");
  const hero = document.querySelector(".hero");
  const art = hero.querySelector(".hero-art");
  const product = document.getElementById("workflow");
  const architecture = document.getElementById("platform");
  const relay = document.getElementById("relay");
  const downloads = document.getElementById("download");
  const phone = downloads.querySelector(".mobile-crop");
  const sections = [hero, product, architecture, downloads];
  const observed = "IntersectionObserver" in window;
  let active = false;
  let scrollFrame = 0;
  let heroVisible = false;
  let engineVisible = false;
  let exit = 0;
  let phase = 0;

  const film = brandFilm(art);
  const optics = lazyScene(document.getElementById("engine-optics"),
    () => import("./architecture-scene.js?v=52").then((module) => module.createArchitectureScene),
    (scene) => scene.setStage(phase));

  function syncScenes() {
    film.setActive(active && heroVisible);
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
    architecture.style.setProperty("--engine-zoom", (.973 + arrival * .027).toFixed(4));
    architecture.style.setProperty("--engine-lift", ((1 - arrival) * 12).toFixed(1) + "px");
    downloads.style.setProperty("--metal-travel", ((travel(phoneBox) - .5) * Math.min(18, phoneBox.height * .025)).toFixed(1) + "px");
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
