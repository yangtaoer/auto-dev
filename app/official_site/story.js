const clamp = (value, low, high) => Math.max(low, Math.min(high, value));
function ease(a, b, position) {
  const t = clamp((position - a) / (b - a), 0, 1);
  return t * t * (3 - 2 * t);
}

// A chapter sits at an integer. Intermediate positions are measured between the
// actual text blocks, so font changes and the taller receipt need no fixed offsets.
export function chapterPosition(stops, readingPoint) {
  for (let i = 1; i < stops.length; i++) {
    if (readingPoint <= stops[i]) {
      return i - 1 + clamp((readingPoint - stops[i - 1]) / Math.max(1, stops[i] - stops[i - 1]), 0, 1);
    }
  }
  return stops.length - 1;
}

export function createDeliveryStory(root) {
  const track = root?.querySelector(".story-track");
  if (!track) return null;
  const aside = root.querySelector(".story-aside");
  const open = root.querySelector(".story-open");
  const chapters = [...root.querySelectorAll(".story-chapter")];
  const copies = chapters.map((chapter) => chapter.querySelector(".story-copy"));
  const links = [...root.querySelectorAll(".story-nav a")];
  const compact = matchMedia("(max-width: 780px)");
  const roomy = matchMedia("(min-height: 560px) and (min-width: 300px)");
  const canPin = window.CSS?.supports?.("position", "sticky") && CSS.supports("clip-path", "inset(0)");
  const initialTarget = chapters.find((chapter) => "#" + chapter.id === location.hash);
  let mode = "";
  let enabled = false;
  let suspended = false;
  let inView = !("IntersectionObserver" in window);
  let dirty = true;
  let frame = 0;
  let current = -1;
  let lastPosition = -1;
  let stops = [];
  let line = 0;
  let prepared = false;

  function prepareFrames() {
    if (prepared || !inView || root.dataset.storyLayout !== "pinned") return;
    prepared = true;
    // A fully clipped final scene may otherwise defer its photo until the wipe is already visible.
    for (const image of aside.querySelectorAll("img[loading=lazy]")) image.loading = "eager";
  }

  function measure() {
    const pinned = root.dataset.storyLayout === "pinned";
    const html = document.documentElement;
    const clearance = parseFloat(getComputedStyle(html).scrollPaddingBlockStart) || 0;
    const paneHeight = aside.offsetHeight;
    if (pinned && compact.matches) {
      const height = paneHeight + "px";
      if (track.style.getPropertyValue("--story-pane-h") !== height) track.style.setProperty("--story-pane-h", height);
    }
    const pinTop = pinned ? parseFloat(getComputedStyle(aside).top) || 0 : clearance;
    const remaining = Math.max(0, html.clientHeight - pinTop);
    const rects = chapters.map((chapter) => chapter.getBoundingClientRect());
    const copyRects = copies.map((copy) => copy.getBoundingClientRect());
    const centers = copyRects.map((r, i) => r.top - rects[i].top + r.height * .48);
    if (pinned && compact.matches) {
      const textRoom = Math.max(...copyRects.map((r) => r.height * .48)) + 14;
      line = pinTop + paneHeight + Math.max(textRoom, (remaining - paneHeight) * .30);
    } else if (pinned) {
      line = pinTop + Math.min(remaining * .5, paneHeight * .48);
    } else {
      line = clearance + remaining * .3;
    }

    if (pinned) {
      // Give the first and final shot their complete dwell, even when the media
      // panel is taller than a chapter. The final monitor must clear the masthead.
      const firstInset = compact.matches ? paneHeight : 0;
      const last = rects.length - 1;
      const lead = Math.max(0, line - pinTop - firstInset - centers[0] + 10);
      const tail = Math.max(0, pinTop + paneHeight - line - (rects[last].height - centers[last]) + 20);
      track.style.setProperty("--story-lead", Math.ceil(lead) + "px");
      track.style.setProperty("--story-tail", Math.ceil(tail) + "px");
    }
    const top = root.getBoundingClientRect().top;
    stops = chapters.map((chapter, i) => chapter.getBoundingClientRect().top - top + centers[i]);
    // Native fragment links land the selected chapter beneath the pinned art.
    chapters.forEach((chapter, i) => {
      const offset = Math.max(0, line - clearance - centers[i]);
      chapter.style.setProperty("--chapter-offset", Math.round(offset) + "px");
    });
    dirty = false;
  }

  function highlight(index) {
    current = index;
    root.dataset.chapter = chapters[index].id;
    links.forEach((link, i) => {
      if (i === index) link.setAttribute("aria-current", "step");
      else link.removeAttribute("aria-current");
      link.toggleAttribute("data-read", i <= index);
      chapters[i].toggleAttribute("data-current", i === index);
    });
    const reference = chapters[index].querySelector(".story-inline");
    open.href = reference.href;
    open.title = reference.getAttribute("aria-label");
    open.setAttribute("aria-label", open.title);
  }

  function paint() {
    frame = 0;
    if (suspended || document.hidden || !mode) return;
    if (dirty) measure();
    const bounds = root.getBoundingClientRect();
    root.toggleAttribute("data-reading", bounds.top < 1 && bounds.bottom > 0);
    const position = chapterPosition(stops, line - bounds.top);
    const index = Math.round(position);
    if (current !== index) highlight(index);
    if (Math.abs(position - lastPosition) < .0001) return;
    lastPosition = position;
    root.style.setProperty("--story-route", (position / (stops.length - 1)).toFixed(5));
    if (root.dataset.storyLayout !== "pinned") return;
    const push = ease(0, 1.08, position);
    const verify = ease(.36, .64, position);
    const receipt = ease(1.34, 1.66, position);
    const style = track.style;
    style.setProperty("--camera-scale", (1 + push * .22).toFixed(4));
    style.setProperty("--camera-lift", (push * 1.8).toFixed(2) + "%");
    style.setProperty("--verify-edge", (verify * 100).toFixed(2) + "%");
    style.setProperty("--verify-light", (4 * verify * (1 - verify)).toFixed(3));
    style.setProperty("--archive-edge", ((1 - receipt) * 100).toFixed(2) + "%");
    style.setProperty("--archive-light", (4 * receipt * (1 - receipt)).toFixed(3));
    style.setProperty("--archive-scale", (1 + (1 - ease(1.35, 2, position)) * .08).toFixed(4));
  }

  function queue() {
    if (!frame && !suspended && !document.hidden && (inView || dirty)) frame = requestAnimationFrame(paint);
  }
  function invalidate() { dirty = true; queue(); }

  function configure() {
    const pinned = enabled && canPin && roomy.matches;
    const next = pinned ? (compact.matches ? "narrow" : "wide") : "linear";
    if (next === mode) { queue(); return; }
    const previous = mode;
    const bounds = track.getBoundingClientRect();
    const keepChapter = previous && current >= 0 && bounds.top <= line && bounds.bottom >= line && inView;
    const keepIndex = current;
    mode = next;
    root.dataset.storyLayout = pinned ? "pinned" : "linear";
    prepareFrames();
    lastPosition = -1;
    measure();
    if (keepChapter) {
      chapters[keepIndex].scrollIntoView({ block: "start", behavior: "instant" });
    } else if (!previous && initialTarget && performance.getEntriesByType("navigation")[0]?.type !== "back_forward") {
      // The browser may have resolved this fragment using the plain HTML geometry.
      initialTarget.scrollIntoView({ block: "start", behavior: "instant" });
    }
    paint();
  }

  if ("IntersectionObserver" in window) {
    const observer = new IntersectionObserver(([entry]) => {
      inView = entry.isIntersecting;
      if (inView) { prepareFrames(); invalidate(); }
      else root.removeAttribute("data-reading");
    });
    observer.observe(root);
  }
  if ("ResizeObserver" in window) {
    const observer = new ResizeObserver(invalidate);
    for (const node of [track, aside, ...copies]) observer.observe(node);
  }
  window.addEventListener("scroll", queue, { passive: true });
  window.addEventListener("resize", invalidate);
  window.addEventListener("hashchange", invalidate);
  window.addEventListener("pageshow", invalidate);
  window.addEventListener("popstate", (event) => {
    const destination = chapters.find((chapter) => "#" + chapter.id === location.hash);
    if (!destination || event.state?.autoDevChapter !== destination.id) return;
    // Native history may restore a position sampled during the earlier smooth
    // scroll. Align only entries created by the chapter navigation, after restoration.
    requestAnimationFrame(() => {
      if (location.hash !== "#" + destination.id || suspended) return;
      if (dirty) measure();
      destination.scrollIntoView({ block: "start", behavior: "instant" });
      queue();
    });
  });
  compact.addEventListener("change", configure);
  roomy.addEventListener("change", configure);
  document.fonts?.ready.then(invalidate);

  root.addEventListener("focusin", (event) => {
    const target = event.target;
    const chapter = target.closest(".story-chapter");
    if (!chapter || !target.matches(":focus-visible") || root.dataset.storyLayout !== "pinned") return;
    requestAnimationFrame(() => {
      if (document.activeElement !== target || suspended) return;
      const rect = target.getBoundingClientRect();
      const top = compact.matches ? aside.getBoundingClientRect().bottom : parseFloat(getComputedStyle(aside).top);
      if (rect.top >= top + 3 && rect.bottom <= document.documentElement.clientHeight - 3) return;
      // A keyboard focus scroll can leave a chapter link underneath the sticky stage.
      if (dirty) measure();
      chapter.scrollIntoView({ block: "start", behavior: "instant" });
      queue();
    });
  });

  links.forEach((link, index) => {
    link.addEventListener("click", (event) => {
      if (event.defaultPrevented || event.button !== 0 || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
      event.preventDefault();
      const destination = chapters[index];
      const hash = "#" + destination.id;
      if (dirty) measure();
      const entry = { ...history.state, autoDevChapter: destination.id };
      if (location.hash !== hash) history.pushState(entry, "", hash);
      else if (history.state?.autoDevChapter !== destination.id) history.replaceState(entry, "", hash);
      destination.scrollIntoView({ block: "start", behavior: enabled ? "smooth" : "instant" });
      queue();
    });
    link.addEventListener("keydown", (event) => {
      if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
      const destinations = { ArrowLeft: index - 1, ArrowRight: index + 1, Home: 0, End: links.length - 1 };
      if (!(event.key in destinations)) return;
      event.preventDefault();
      const destination = links[clamp(destinations[event.key], 0, links.length - 1)];
      destination.focus({ preventScroll: true });
      destination.click();
    });
  });

  return {
    sync(allowMotion, inactive) {
      enabled = allowMotion;
      suspended = inactive;
      if (suspended) { cancelAnimationFrame(frame); frame = 0; return; }
      configure();
    },
  };
}
