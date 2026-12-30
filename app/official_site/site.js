import { brandMotion, scrollTrack } from "./motion.js?v=125";
import { createDeliveryStory } from "./story.js?v=125";
import { createAssembly } from "./architecture-scene.js?v=125";

const byId = (id) => document.getElementById(id);
const asset = (file) => window.officialAsset?.(file + ".webp") || "./assets/" + file + ".webp";
const reduced = matchMedia("(prefers-reduced-motion: reduce)");
const story = createDeliveryStory(byId("workflow"));
const toggle = byId("motion-toggle");
const lightbox = byId("lightbox");
const brand = brandMotion(document.querySelector(".hero-art"));
const home = document.querySelector(".back-top");
const preferenceKey = "autodev-official-motion";
let paused = false;
try { paused = localStorage.getItem(preferenceKey) === "paused"; } catch { /* Session only. */ }
const moving = () => !paused && !reduced.matches;

const assembly = createAssembly(byId("relay"), asset);
const layers = [...document.querySelectorAll("[data-layer]")];
let layer = -1;
const hardware = scrollTrack(byId("platform"), (progress, active) => {
  const next = Math.min(2, Math.floor(progress * 3));
  if (next !== layer) {
    layer = next;
    layers.forEach((button, i) => button.setAttribute("aria-pressed", String(i === layer)));
    byId("platform").dataset.layer = String(layer);
  }
  assembly(progress, active);
});
layers.forEach((button, i) => button.addEventListener("click", () => {
  hardware.seek([.02, .5, .98][i], moving());
}));

const shot = (file, title) => ({ file, title, alt: title });
const galleries = {
  desk: [
    shot("tour-desktop", "任务总览"), shot("desk-execution", "研发验证"), shot("desk-delivery", "交付回执"),
  ],
  windows: [
    shot("windows-workspace", "任务看板"), shot("windows-stories", "需求助手"), shot("windows-qa", "系统问答"),
  ],
  android: [
    shot("tour-home", "我的工作台"), shot("tour-home-admin", "管理工作台"),
    shot("tour-submit", "发起任务"), shot("tour-board", "我的任务"),
    shot("tour-admin", "团队看板"), shot("tour-delivery", "交付详情"),
  ],
  web: [
    shot("web-workspace", "任务总览"), shot("web-requests", "交付记录"), shot("web-analytics", "统计看板"),
  ],
};
const clients = byId("clients");
const tabs = byId("preview-tabs");
const shortcuts = [...clients.querySelectorAll(".client-links a")];
const devices = {
  windows: clients.querySelector(".desktop"),
  android: clients.querySelector(".phones"),
  web: clients.querySelector(".browser"),
};
const pages = [
  ...galleries.windows.map((frame, i) => ["windows", frame.title, [i]]),
  ["android", "工作台", [0, 1]],
  ["android", "发起任务", [2, 0]],
  ["android", "任务看板", [3, 4]],
  ["android", "交付详情", [5, 3]],
  ...galleries.web.map((frame, i) => ["web", frame.title, [i]]),
];
let pageIndex = -1;
function jumpTo(index) {
  const next = (index + pages.length) % pages.length;
  clientTour.seek((next + .5) / pages.length, moving());
}

const buttons = pages.map(([key, label], i) => {
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = label;
  button.dataset.for = key;
  button.addEventListener("click", () => jumpTo(i));
  tabs.append(button);
  return button;
});

function setScreen(link, frame, active) {
  const image = link.querySelector("img");
  const path = asset(frame.file);
  if (image.getAttribute("src") !== path) {
    image.src = path;
    if (active) {
      image.classList.remove("screen-change");
      void image.offsetWidth;
      image.classList.add("screen-change");
    }
  }
  image.alt = frame.alt;
  link.href = path;
  link.setAttribute("aria-label", "放大" + frame.title);
}

const clientTour = scrollTrack(clients, (progress, active) => {
  const index = Math.min(pages.length - 1, Math.floor(progress * pages.length));
  if (index === pageIndex) return;
  pageIndex = index;
  const [key, , frames] = pages[index];
  clients.dataset.client = key;
  clients.dataset.page = String(index);
  for (const a of shortcuts) a.toggleAttribute("data-current", a.dataset.client === key);
  for (const [name, device] of Object.entries(devices)) {
    device.inert = name !== key;
    device.setAttribute("aria-hidden", String(name !== key));
  }
  const refs = key === "android" ? devices.android.querySelectorAll("a") : [devices[key]];
  refs.forEach((ref, i) => setScreen(ref, galleries[key][frames[i]], active));
  buttons.forEach((btn, i) => {
    btn.hidden = btn.dataset.for !== key;
    btn.setAttribute("aria-pressed", String(i === index));
  });
});
byId("prev-preview").addEventListener("click", () => jumpTo(pageIndex - 1));
byId("next-preview").addEventListener("click", () => jumpTo(pageIndex + 1));
clients.addEventListener("keydown", (e) => {
  if (["ArrowRight","ArrowLeft"].includes(e.key)) {
    e.preventDefault();
    jumpTo(pageIndex + (e.key === "ArrowRight" ? 1 : -1));
  }
});

let frameId = 0;
function paint() {
  frameId = 0;
  const root = document.documentElement;
  const top = window.scrollY;
  const active = moving() && !document.hidden && !lightbox.open;
  root.style.setProperty("--page-read", Math.max(0, Math.min(1, top / Math.max(1, root.scrollHeight-root.clientHeight))));
  root.style.setProperty("--hero-lift", active ? (Math.min(1, top / root.clientHeight) * 38) + "px" : "0px");
  const visible = top > Math.min(300, root.clientHeight * .36);
  home.classList.toggle("shown", visible);
  home.tabIndex = visible ? 0 : -1;
  hardware.paint(active);
  clientTour.paint(active);
}
function requestPaint() {
  if (!frameId) frameId = requestAnimationFrame(paint);
}
function syncPageMotion() {
  const enabled = moving();
  const inactive = document.hidden || lightbox.open;
  document.documentElement.dataset.motion = reduced.matches ? "reduced" : paused ? "paused" : "on";
  document.documentElement.classList.toggle("motion-live", enabled && !inactive);
  toggle.hidden = reduced.matches;
  toggle.dataset.playing = String(enabled);
  toggle.title = enabled ? "暂停页面动效" : "开启页面动效";
  toggle.setAttribute("aria-label", toggle.title);
  brand(enabled && !inactive);
  story?.sync(enabled, inactive);
  requestPaint();
}
toggle.addEventListener("click", () => {
  paused = !paused;
  try { localStorage.setItem(preferenceKey, paused ? "paused" : "on"); } catch { /* Session only. */ }
  syncPageMotion();
});
window.addEventListener("scroll", requestPaint, { passive: true });
window.addEventListener("resize", requestPaint);
window.addEventListener("hashchange", requestPaint);
window.addEventListener("pageshow", syncPageMotion);
document.fonts.ready.then(requestPaint);
new ResizeObserver(requestPaint).observe(document.body);
reduced.addEventListener("change", syncPageMotion);
document.addEventListener("visibilitychange", syncPageMotion);
syncPageMotion();

const zoom = byId("zoom-image");
const stage = byId("lightbox-stage");
const thumbnails = byId("lightbox-thumbs");
let slides = [];
let slide = 0;
let swipeStart = null;

function setZoom(value) {
  stage.classList.toggle("is-zoomed", value);
  zoom.setAttribute("aria-pressed", String(value));
  zoom.setAttribute("aria-label", value ? "适应窗口" : "查看原尺寸");
  zoom.title = zoom.getAttribute("aria-label");
  stage.scrollLeft = value ? (stage.scrollWidth - stage.clientWidth) / 2 : 0;
  stage.scrollTop = value ? (stage.scrollHeight - stage.clientHeight) / 2 : 0;
}
function showSlide(index) {
  slide = (index + slides.length) % slides.length;
  const frame = slides[slide];
  const image = byId("lightbox-image");
  image.src = asset(frame.file);
  image.alt = frame.alt;
  byId("lightbox-title").textContent = frame.title;
  byId("original-image").href = image.src;
  [...thumbnails.children].forEach((button, i) => button.setAttribute("aria-pressed", String(i === slide)));
  setZoom(false);
}
document.querySelectorAll("[data-enlarge]").forEach((link) => {
  link.addEventListener("click", (event) => {
    if (typeof lightbox.showModal !== "function" || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    slides = galleries[link.dataset.enlarge];
    const current = slides.find((frame) => new URL(asset(frame.file), document.baseURI).href === link.href);
    if (!current) return;
    event.preventDefault();
    lightbox.dataset.gallery = link.dataset.enlarge === "android" ? "phone" : "desk";
    thumbnails.replaceChildren(...slides.map((frame, index) => {
      const button = document.createElement("button");
      button.type = "button";
      button.setAttribute("aria-label", frame.title);
      button.title = frame.title;
      button.dataset.slide = String(index);
      const thumb = document.createElement("img");
      thumb.src = asset(frame.file);
      thumb.alt = "";
      button.append(thumb);
      return button;
    }));
    showSlide(slides.indexOf(current));
    lightbox.showModal();
    syncPageMotion();
  });
});
byId("previous-shot").addEventListener("click", () => showSlide(slide - 1));
byId("next-shot").addEventListener("click", () => showSlide(slide + 1));
thumbnails.addEventListener("click", (event) => {
  const button = event.target.closest("[data-slide]");
  if (button) showSlide(Number(button.dataset.slide));
});
lightbox.addEventListener("keydown", (event) => {
  if (stage.classList.contains("is-zoomed") && event.target === stage) return;
  if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
    event.preventDefault();
    showSlide(slide + (event.key === "ArrowRight" ? 1 : -1));
  }
});
zoom.addEventListener("click", () => setZoom(!stage.classList.contains("is-zoomed")));
stage.addEventListener("pointerdown", (event) => {
  swipeStart = event.pointerType === "touch" && event.isPrimary && !stage.classList.contains("is-zoomed") ? [event.clientX,event.clientY] : null;
});
stage.addEventListener("pointercancel", () => { swipeStart = null; });
stage.addEventListener("pointerup", (event) => {
  if (!swipeStart) return;
  const dx = event.clientX - swipeStart[0], dy = event.clientY - swipeStart[1];
  swipeStart = null;
  if (Math.abs(dx) > 45 && Math.abs(dx) > 1.5 * Math.abs(dy)) showSlide(slide + (dx < 0 ? 1 : -1));
});

lightbox.querySelector(".close-control").addEventListener("click", () => lightbox.close());
lightbox.addEventListener("click", (event) => { if (event.target === lightbox) lightbox.close(); });
lightbox.addEventListener("close", syncPageMotion);
