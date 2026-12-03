"use strict";

const byId = (id) => document.getElementById(id);
const reduced = matchMedia("(prefers-reduced-motion: reduce)");
const compact = matchMedia("(max-width: 700px)");
const tour = byId("tour");
const tabs = Array.from(tour.querySelectorAll("[data-stage]"));
const stageDuration = 6800;
const screens = [
  { file: "tour-submit", title: "提交需求", alt: "提交页实拍，需求编号 2048，可选择自动发版与合并凭证" },
  { file: "tour-board", title: "项目经理 · 我的任务", alt: "项目经理的个人看板，交付清单导出正在研发中" },
  { file: "tour-delivery", title: "任务详情 · 已交付", alt: "需求 2048 的已交付详情，含任务结果和执行阶段" },
];
const adminScreen = { file: "tour-admin", title: "管理员 · 任务看板", alt: "管理员的全局看板，包含不同提交人的任务" };
const desktopScreen = { file: "tour-desktop", title: "桌面工作台", alt: "轨道工作站主题下的桌面任务工作台，展示示例任务的状态分布" };
const image = byId("tour-image");
const player = byId("tour-play");
const roleButtons = Array.from(byId("roles").querySelectorAll("button"));
const lightbox = byId("lightbox");
let stage = 0;
let role = "user";
let wantsPlay = !reduced.matches;
let elapsed = 0;
let previousFrame = null;
let animationFrame = 0;
let inView = false;
let enlarged = false;
let prefetched = false;

function activeScreen() {
  return stage === 1 && role === "admin" ? adminScreen : screens[stage];
}

function paintScreen(animate = true) {
  const screen = activeScreen();
  const url = "./assets/" + screen.file + ".webp";
  if (image.getAttribute("src") !== url) {
    image.src = url;
    if (animate && !reduced.matches) {
      const handset = image.parentElement;
      handset.classList.remove("frame-change");
      void handset.offsetWidth;
      handset.classList.add("frame-change");
    }
  }
  image.alt = screen.alt;
  byId("roles").hidden = stage !== 1;
  roleButtons.forEach((button) => button.setAttribute("aria-pressed", String(button.dataset.role === role)));
}

function setStage(index, manual = false) {
  if (manual) wantsPlay = false;
  stage = (index + tabs.length) % tabs.length;
  role = "user";
  elapsed = 0;
  previousFrame = null;
  tabs.forEach((button, i) => {
    button.setAttribute("aria-selected", String(i === stage));
    button.tabIndex = i === stage ? 0 : -1;
    button.querySelector(".step-progress").style.transform = "";
  });
  byId("tour-view").setAttribute("aria-labelledby", tabs[stage].id);
  paintScreen();
  syncPlayer();
}

function tick(now) {
  animationFrame = 0;
  if (previousFrame !== null) elapsed += Math.min(100, now - previousFrame);
  previousFrame = now;
  if (elapsed >= stageDuration) {
    setStage(stage + 1);
    return;
  }
  tabs[stage].querySelector(".step-progress").style.transform = "scaleX(" + elapsed / stageDuration + ")";
  animationFrame = requestAnimationFrame(tick);
}

function syncPlayer() {
  if (animationFrame) cancelAnimationFrame(animationFrame);
  animationFrame = 0;
  previousFrame = null;
  player.dataset.playing = String(wantsPlay);
  byId("tour-play-label").textContent = wantsPlay ? "暂停演示" : "播放演示";
  if (wantsPlay && inView && !document.hidden && !enlarged) {
    animationFrame = requestAnimationFrame(tick);
  }
}

tabs.forEach((button, index) => {
  button.addEventListener("click", () => setStage(index, true));
  button.addEventListener("keydown", (event) => {
    const keys = { ArrowLeft: index - 1, ArrowRight: index + 1, ArrowUp: index - 1, ArrowDown: index + 1, Home: 0, End: tabs.length - 1 };
    if (!(event.key in keys)) return;
    event.preventDefault();
    setStage(keys[event.key], true);
    tabs[stage].focus();
  });
});

byId("roles").addEventListener("click", (event) => {
  const button = event.target.closest("[data-role]");
  if (!button) return;
  wantsPlay = false;
  role = button.dataset.role;
  paintScreen();
  syncPlayer();
});

player.hidden = false;
player.addEventListener("click", () => {
  wantsPlay = !wantsPlay;
  syncPlayer();
});
byId("watch-demo").addEventListener("click", () => {
  wantsPlay = !reduced.matches;
  setStage(0);
});

function setOrientation() {
  tour.querySelector('[role="tablist"]').setAttribute("aria-orientation", compact.matches ? "horizontal" : "vertical");
}
setOrientation();
compact.addEventListener("change", setOrientation);
setStage(0);

function prefetchScreens() {
  if (prefetched) return;
  prefetched = true;
  for (const screen of [...screens.slice(1), adminScreen]) {
    new Image().src = "./assets/" + screen.file + ".webp";
  }
}

document.querySelectorAll("[data-enlarge]").forEach((button) => {
  button.addEventListener("click", () => {
    const screen = button.dataset.enlarge === "desktop" ? desktopScreen : activeScreen();
    const url = "./assets/" + screen.file + ".webp";
    if (typeof lightbox.showModal !== "function") {
      window.open(url, "_blank", "noopener");
      return;
    }
    byId("lightbox-title").textContent = screen.title;
    const enlargedImage = byId("lightbox-image");
    enlargedImage.src = url;
    enlargedImage.alt = screen.alt;
    enlarged = true;
    syncPlayer();
    lightbox.showModal();
  });
});
byId("lightbox-close").addEventListener("click", () => lightbox.close());
lightbox.addEventListener("click", (event) => {
  if (event.target === lightbox) lightbox.close();
});
lightbox.addEventListener("close", () => {
  enlarged = false;
  syncPlayer();
});

const relay = byId("relay");
const replay = byId("relay-replay");
const stops = Array.from(relay.querySelectorAll(".relay-stop"));
let currentStop = -1;
let relayStarted = false;
let relayTimers = [];

function selectStop(index) {
  currentStop = index;
  stops.forEach((node, i) => node.classList.toggle("current", i === index));
}

function clearRelay() {
  relayTimers.forEach(clearTimeout);
  relayTimers = [];
  relay.classList.remove("run");
}

function playRelay() {
  clearRelay();
  if (reduced.matches) {
    selectStop((currentStop + 1) % stops.length);
    return;
  }
  selectStop(0);
  void relay.offsetWidth;
  relay.classList.add("run");
  relayTimers = [
    setTimeout(() => selectStop(1), 1710),
    setTimeout(() => selectStop(2), 3710),
  ];
}

replay.hidden = false;
replay.addEventListener("click", playRelay);
function motionPreference() {
  clearRelay();
  wantsPlay = !reduced.matches;
  replay.lastChild.textContent = reduced.matches ? " 下一环节" : " 重播任务流";
  syncPlayer();
}
motionPreference();
reduced.addEventListener("change", motionPreference);
if ("IntersectionObserver" in window) {
  const tourObserver = new IntersectionObserver(([entry]) => {
    inView = entry.isIntersecting;
    if (inView) prefetchScreens();
    syncPlayer();
  }, { threshold: 0.12 });
  tourObserver.observe(tour);
  const relayObserver = new IntersectionObserver(([entry]) => {
    if (entry.isIntersecting && !relayStarted && !reduced.matches) {
      relayStarted = true;
      playRelay();
    }
  }, { threshold: 0.35 });
  relayObserver.observe(relay);
} else {
  inView = true;
  prefetchScreens();
  syncPlayer();
}
document.addEventListener("visibilitychange", syncPlayer);
