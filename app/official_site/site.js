import { createMotionScenes } from "./motion.js?v=111";
import { createDeliveryStory } from "./story.js?v=54";

const byId = (id) => document.getElementById(id);
const asset = (frame) => window.officialAsset?.(frame.file + ".webp") || "./assets/" + frame.file + ".webp";
const reduced = matchMedia("(prefers-reduced-motion: reduce)");
const effects = createMotionScenes();
const story = createDeliveryStory(byId("workflow"));
const toggle = byId("motion-toggle");
const lightbox = byId("lightbox");
const sheet = byId("download-sheet");
const preferenceKey = "autodev-official-motion";

const desktopFrames = [
  { file: "windows-workspace", title: "Windows 原生工作台", alt: "Windows 版任务总览，项目经理查看进行中的任务和交付进展" },
  { file: "windows-stories", title: "需求助手", alt: "Windows 上的需求对话、待确认问题和同步草稿" },
  { file: "windows-qa", title: "系统问答", alt: "Windows 上的历史会话、多轮项目问答和常驻输入框" },
  { file: "windows-settings", title: "启动与声音", alt: "桌面设置，开机自启动、托盘、任务提示音、语音与夜间静音开关" },
  { file: "windows-update", title: "在线升级", alt: "客户端检查新版本，校验文件，确认后重启安装" },
  { file: "tour-desktop", title: "任务总览", alt: "团队任务总览，需求卡片显示任务编号、当前进展和执行阶段" },
  { file: "desk-execution", title: "研发验证", alt: "需求 2048 正在研发验证，详情页列出执行阶段、耗时和回复" },
  { file: "desk-delivery", title: "交付回执", alt: "需求 2048 的交付详情，含组件 ZIP、索引 SQL、配置 YML 和回执" },
];
const mobileFrames = [
  { file: "tour-submit", title: "提交任务", alt: "手机提交任务，TFS 需求编号为 2048" },
  { file: "tour-board", title: "我的任务", alt: "项目经理的看板，交付清单导出需求正在研发中" },
  { file: "tour-delivery", title: "交付结果", alt: "手机任务详情，展示需求 2048 的交付结果和执行阶段" },
];
const adminFrame = { file: "tour-admin", title: "管理员任务看板", alt: "管理员看板同步展示多位提交人的任务和进度" };
const mobileGallery = [mobileFrames[0], mobileFrames[1], adminFrame, mobileFrames[2]];

let paused = false;
try { paused = localStorage.getItem(preferenceKey) === "paused"; } catch { /* Use this visit's preference. */ }
let pageActive = false;
let frameRequest = 0;
let lastTick = null;
let isAdmin = false;
let currentDownload = null;
const reels = [];

function wantsFrames() {
  return pageActive && reels.some((reel) => reel.visible && reel.playing);
}
function syncClock() {
  if (wantsFrames()) {
    if (!frameRequest) frameRequest = requestAnimationFrame(tick);
  } else {
    cancelAnimationFrame(frameRequest);
    frameRequest = 0;
    lastTick = null;
  }
}
function tick(now) {
  frameRequest = 0;
  if (!wantsFrames()) { lastTick = null; return; }
  const dt = lastTick === null ? 0 : Math.min(120, now - lastTick);
  lastTick = now;
  for (const reel of reels) {
    if (!reel.playing || !reel.visible) continue;
    reel.elapsed += dt;
    if (reel.elapsed >= reel.duration) choose(reel, reel.index + 1);
    else reel.root.style.setProperty("--reel-progress", String(reel.elapsed / reel.duration));
  }
  syncClock();
}

function paintControl(reel) {
  const enabled = !paused && !reduced.matches;
  reel.button.hidden = !enabled;
  const playing = enabled && reel.playing;
  reel.button.dataset.playing = String(playing);
  const label = (playing ? "暂停" : "播放") + reel.name + "轮播";
  reel.button.setAttribute("aria-label", label);
  reel.button.title = label;
  if (!playing) reel.root.style.setProperty("--reel-progress", "1");
}

function choose(reel, index, manual = false) {
  if (manual) reel.playing = false;
  reel.index = (index + reel.count) % reel.count;
  reel.elapsed = 0;
  reel.root.style.setProperty("--reel-progress", "0");
  reel.render(reel.index);
  if (reel.button) paintControl(reel);
  syncClock();
}

function register(root, name, count, duration, render) {
  const reel = { root, name, count, duration, render, button: root.querySelector("[data-play]"), index: 0, elapsed: 0, visible: false, playing: true };
  reels.push(reel);
  reel.button.addEventListener("click", () => {
    reel.playing = !reel.playing;
    paintControl(reel);
    syncClock();
  });
  root.addEventListener("focusin", (event) => {
    if (event.target !== reel.button && event.target.matches(":focus-visible")) {
      reel.playing = false;
      paintControl(reel);
      syncClock();
    }
  });
  choose(reel, 0);
  return reel;
}

function bindTabs(tabs, reel) {
  tabs.forEach((tab, index) => {
    tab.addEventListener("click", (event) => {
      if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      choose(reel, index, true);
    });
    tab.addEventListener("keydown", (event) => {
      const keys = { ArrowLeft: index - 1, ArrowRight: index + 1, Home: 0, End: tabs.length - 1, " ": index };
      if (tab.parentElement.getAttribute("aria-orientation") === "vertical") {
        keys.ArrowUp = index - 1;
        keys.ArrowDown = index + 1;
      }
      if (!(event.key in keys)) return;
      event.preventDefault();
      choose(reel, keys[event.key], true);
      tabs[reel.index].focus();
    });
  });
}
function showScreen(root, image, panel, tabs, index, frame) {
  const url = asset(frame);
  if (image.getAttribute("src") !== url) {
    image.src = url;
    if (!paused && !reduced.matches) {
      image.classList.remove("screen-change");
      void image.offsetWidth;
      image.classList.add("screen-change");
    }
  }
  image.alt = frame.alt;
  root.querySelectorAll("[data-enlarge]").forEach((link) => {
    link.href = url;
    link.setAttribute("aria-label", "放大" + frame.title);
  });
  tabs.forEach((tab, i) => {
    tab.setAttribute("aria-selected", String(i === index));
    tab.tabIndex = i === index ? 0 : -1;
  });
  panel.setAttribute("aria-labelledby", tabs[index].id);
}

// Windows feature previews change on demand and never rotate away while reading.
const windowsRoot = byId("windows");
const winTabs = [...windowsRoot.querySelectorAll('[role="tab"]')];
const windowsTour = {
  root: windowsRoot, index: 0, count: winTabs.length,
  render(index) {
    const selected = winTabs[index];
    windowsRoot.querySelector(".win-description").textContent = selected.querySelector("span").textContent;
    selected.parentElement.scrollLeft = selected.offsetLeft - (selected.parentElement.clientWidth - selected.offsetWidth) / 2;
    showScreen(windowsRoot, windowsRoot.querySelector(".win-screen"), byId("win-view"),
      winTabs, index, desktopFrames[index]);
  },
};
bindTabs(winTabs, windowsTour);
windowsTour.render(0);

const engineRoot = byId("platform");
const phaseInputs = [...engineRoot.querySelectorAll('input[name="engine-phase"]')];
const engine = register(engineRoot, "环节", phaseInputs.length, 6200, (index) => {
  phaseInputs[index].checked = true;
  byId("relay").dataset.phase = String(index);
  effects.setEngineStage(index);
});
phaseInputs.forEach((input, index) => {
  input.addEventListener("change", () => { if (input.checked) choose(engine, index, true); });
  input.addEventListener("click", () => { if (engine.index === index && engine.playing) choose(engine, index, true); });
});

const mobileRoot = byId("download");
const mobileTabs = [...mobileRoot.querySelectorAll("[data-tab]")];
const roles = byId("roles");
const currentPhone = (index) => index === 1 && isAdmin ? adminFrame : mobileFrames[index];
const phone = register(mobileRoot, "手机", mobileFrames.length, 6800, (index) => {
  showScreen(mobileRoot, byId("tour-image"), byId("tour-view"), mobileTabs, index, currentPhone(index));
  roles.hidden = index !== 1;
  for (const button of roles.querySelectorAll("button")) {
    button.setAttribute("aria-pressed", String((button.dataset.role === "admin") === isAdmin));
  }
});
bindTabs(mobileTabs, phone);
roles.addEventListener("click", (event) => {
  const button = event.target.closest("[data-role]");
  if (!button) return;
  isAdmin = button.dataset.role === "admin";
  choose(phone, 1, true);
});

let phonePrefetched = false;
function setVisible(reel, value) {
  reel.visible = value;
  if (value && reel === phone && !phonePrefetched) {
    phonePrefetched = true;
    for (const frame of mobileGallery) new Image().src = asset(frame);
  }
}
if ("IntersectionObserver" in window) {
  const visibility = new IntersectionObserver((entries) => {
    for (const entry of entries) setVisible(reels.find((reel) => reel.root === entry.target), entry.isIntersecting);
    syncClock();
  }, { threshold: .16 });
  reels.forEach((reel) => visibility.observe(reel.root));
} else {
  const measure = () => {
    for (const reel of reels) {
      const rect = reel.root.getBoundingClientRect();
      setVisible(reel, rect.bottom > 0 && rect.top < document.documentElement.clientHeight);
    }
    syncClock();
  };
  window.addEventListener("scroll", measure, { passive: true });
  window.addEventListener("resize", measure);
  measure();
}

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
  image.src = asset(frame);
  image.alt = frame.alt;
  byId("lightbox-title").textContent = frame.title;
  byId("original-image").href = image.src;
  [...thumbnails.children].forEach((button, i) => button.setAttribute("aria-pressed", String(i === slide)));
  setZoom(false);
}
document.querySelectorAll("[data-enlarge]").forEach((link) => {
  link.addEventListener("click", (event) => {
    if (typeof lightbox.showModal !== "function" || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    const isDesk = link.dataset.enlarge === "desk";
    const current = isDesk ? desktopFrames.find((frame) => new URL(asset(frame), document.baseURI).href === link.href) : currentPhone(phone.index);
    if (!current) return;
    event.preventDefault();
    lightbox.dataset.gallery = isDesk ? "desk" : "phone";
    slides = isDesk
      ? (windowsRoot.contains(link) ? desktopFrames.slice(0, winTabs.length) : desktopFrames.slice(winTabs.length))
      : mobileGallery;
    thumbnails.replaceChildren(...slides.map((frame, index) => {
      const button = document.createElement("button");
      button.type = "button";
      button.setAttribute("aria-label", frame.title);
      button.title = frame.title;
      button.dataset.slide = String(index);
      const thumb = document.createElement("img");
      thumb.src = asset(frame);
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

for (const option of document.querySelectorAll("details.platform-option")) {
  const trigger = option.querySelector("summary");
  if (typeof sheet.showModal !== "function") continue;
  trigger.setAttribute("aria-haspopup", "dialog");
  trigger.addEventListener("click", (event) => {
    event.preventDefault();
    const content = option.querySelector(".platform-content");
    currentDownload = { option, trigger, content };
    byId("sheet-body").append(content);
    sheet.setAttribute("aria-label", content.querySelector("h3").textContent + "下载选项");
    sheet.showModal();
    syncPageMotion();
  });
}
for (const dialog of [lightbox, sheet]) {
  dialog.querySelector(".close-control").addEventListener("click", () => dialog.close());
  dialog.addEventListener("click", (event) => { if (event.target === dialog) dialog.close(); });
  dialog.addEventListener("close", () => {
    if (dialog === sheet && currentDownload) {
      const { option, trigger, content } = currentDownload;
      option.append(content);
      currentDownload = null;
      trigger.focus({ preventScroll: true });
    }
    syncPageMotion();
  });
}

function syncPageMotion() {
  const enabled = !paused && !reduced.matches;
  pageActive = enabled && !document.hidden && !lightbox.open && !sheet.open;
  document.documentElement.dataset.motion = reduced.matches ? "reduced" : paused ? "paused" : "on";
  toggle.hidden = reduced.matches;
  toggle.dataset.playing = String(enabled);
  toggle.title = enabled ? "暂停页面动效" : "开启页面动效";
  toggle.setAttribute("aria-label", toggle.title);
  reels.forEach(paintControl);
  effects.setActive(pageActive);
  story?.sync(enabled, document.hidden || lightbox.open || sheet.open);
  syncClock();
}
toggle.addEventListener("click", () => {
  paused = !paused;
  try {
    if (paused) localStorage.setItem(preferenceKey, "paused");
    else localStorage.removeItem(preferenceKey);
  } catch { /* Keep the in-memory preference. */ }
  syncPageMotion();
});
syncPageMotion();
reduced.addEventListener("change", syncPageMotion);
document.addEventListener("visibilitychange", syncPageMotion);
window.addEventListener("pageshow", syncPageMotion);
window.addEventListener("pagehide", () => {
  pageActive = false;
  effects.setActive(false);
  story?.sync(!paused && !reduced.matches, true);
  syncClock();
});
