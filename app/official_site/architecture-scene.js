// 145 original Blender/Cycles camera samples. The cover, captive screws,
// heat sink and processor move in object space. The page controls time only.
export function createAssembly(root, asset) {
  const film = root.querySelector("video");
  const still = root.querySelector("img");
  const posters = ["relay-closed", "relay-core", "relay-open"];
  let enabled = false;
  let visible = false;
  let target = 0;
  let poster = 0;
  let failed = false;
  let pending = false;

  function sync() {
    if (!visible || !enabled || failed) {
      root.removeAttribute("data-ready");
      const next = Math.round(target * 2);
      if (poster !== next) {
        poster = next;
        still.src = asset(posters[next]);
      }
      return;
    }
    if (!film.hasAttribute("src")) {
      film.preload = "auto";
      film.src = film.dataset.src;
      return;
    }
    if (film.readyState < 1 || film.seeking || pending) return;
    const time = Math.round(target * 144) / 30;
    if (Math.abs(film.currentTime - time) > .011) {
      film.currentTime = time;
    } else if (film.readyState >= 2) {
      root.toggleAttribute("data-ready", true);
    }
  }
  // While a seek is being decoded, retain only the latest scroll target.
  // Never queue a backlog of frames when the user reverses quickly.
  function decoded() {
    if (pending) return;
    pending = true;
    requestAnimationFrame(() => {
      pending = false;
      if (visible && enabled && !failed && film.readyState >= 2) root.toggleAttribute("data-ready", true);
      sync();
    });
  }
  film.addEventListener("loadedmetadata", sync);
  film.addEventListener("loadeddata", decoded);
  film.addEventListener("seeked", decoded);
  film.addEventListener("canplay", decoded);
  film.addEventListener("error", () => { failed = true; sync(); });
  film.addEventListener("playing", () => film.pause());
  new IntersectionObserver(([entry]) => {
    visible = entry.isIntersecting;
    sync();
  }, { rootMargin: "100% 0px" }).observe(root);

  return (progress, active) => {
    target = Math.max(0, Math.min(1, (progress - .045) / .91));
    enabled = active;
    sync();
  };
}
