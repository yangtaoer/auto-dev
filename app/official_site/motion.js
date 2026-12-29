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

export function brandMotion(art) {
  const film = brandFilm(art);
  let enabled = false;
  let visible = true;
  const observer = new IntersectionObserver(([entry]) => {
    visible = entry.isIntersecting;
    film.setActive(visible && enabled);
  });
  observer.observe(art);
  return (active) => {
    enabled = active;
    film.setActive(visible && enabled);
  };
}

// Each stop has a real scroll coordinate, so dragging the scrollbar, wheel,
// PageDown and button navigation all select the same chapter.
export function scrollTrack(root, render) {
  const stage = root.querySelector(".pin-stage");
  function metrics() {
    const y = root.getBoundingClientRect().top;
    const top = parseFloat(getComputedStyle(stage).top) || 0;
    return { start: window.scrollY + y - top, travel: Math.max(1, root.offsetHeight - stage.offsetHeight) };
  }
  return {
    paint(active) {
      const { start, travel } = metrics();
      const progress = Math.min(1, Math.max(0, (window.scrollY - start) / travel));
      render(progress, active);
    },
    seek(progress, animate) {
      const { start, travel } = metrics();
      window.scrollTo({ top: start + travel * progress, behavior: animate ? "smooth" : "instant" });
    }
  };
}
