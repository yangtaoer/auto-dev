"use strict";

const byId = (id) => document.getElementById(id);
const reduced = matchMedia("(prefers-reduced-motion: reduce)");
const tour = byId("tour");
const tabs = Array.from(tour.querySelectorAll("[data-stage]"));
const roles = byId("roles");
const player = byId("tour-play");
const panel = byId("tour-view");
const phone = byId("tour-image");
const lightbox = byId("lightbox");
const sheet = byId("download-sheet");
const frames = [
  ["tour-submit", "提交任务", "提交任务，TFS 需求编号为 2048"],
  ["tour-board", "我的任务", "项目经理的任务列表包含正在研发的交付清单导出需求"],
  ["tour-delivery", "任务详情", "需求 2048 的交付结果和执行阶段"],
];
const admin = ["tour-admin", "任务看板", "管理员看板上的团队任务与进度"];
const desktop = ["tour-desktop", "任务总览", "桌面工作台中的运行任务及当前阶段"];
const cycle = 6800;
let stage = 0;
let isAdmin = false;
let playing = !reduced.matches;
let onScreen = false;
let progress = 0;
let lastTime = null;
let timer = 0;
let currentDownload = null;

function currentPhone() {
  return stage === 1 && isAdmin ? admin : frames[stage];
}

function showPhone() {
  const [file, title, alt] = currentPhone();
  const path = "./assets/" + file + ".webp";
  if (phone.getAttribute("src") !== path) {
    phone.src = path;
    const bezel = phone.parentElement;
    bezel.classList.remove("frame-change");
    void bezel.offsetWidth;
    bezel.classList.add("frame-change");
  }
  phone.alt = alt;
  phone.parentElement.href = path;
  phone.parentElement.setAttribute("aria-label", "放大" + title);
  roles.hidden = stage !== 1;
  for (const button of roles.querySelectorAll("button")) {
    button.setAttribute("aria-pressed", String((button.dataset.role === "admin") === isAdmin));
  }
}

function selectStage(index, manual = false) {
  if (manual) playing = false;
  stage = (index + tabs.length) % tabs.length;
  isAdmin = false;
  progress = 0;
  tabs.forEach((tab, i) => {
    tab.setAttribute("aria-selected", String(i === stage));
    tab.tabIndex = i === stage ? 0 : -1;
    tab.style.removeProperty("--progress");
  });
  panel.setAttribute("aria-labelledby", tabs[stage].id);
  showPhone();
  updatePlayer();
}

function tick(now) {
  if (lastTime !== null) progress += Math.min(120, now - lastTime);
  lastTime = now;
  if (progress >= cycle) {
    selectStage(stage + 1);
    return;
  }
  tabs[stage].style.setProperty("--progress", String(progress / cycle));
  timer = requestAnimationFrame(tick);
}

function updatePlayer() {
  cancelAnimationFrame(timer);
  lastTime = null;
  player.dataset.playing = String(playing);
  player.setAttribute("aria-label", playing ? "暂停轮播" : "播放轮播");
  if (playing && onScreen && !document.hidden && !lightbox.open && !sheet.open) {
    timer = requestAnimationFrame(tick);
  }
}

tabs.forEach((tab, index) => {
  tab.addEventListener("click", (event) => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    selectStage(index, true);
  });
  tab.addEventListener("keydown", (event) => {
    const keys = { ArrowLeft: index - 1, ArrowRight: index + 1, Home: 0, End: tabs.length - 1, " ": index };
    if (!(event.key in keys)) return;
    event.preventDefault();
    selectStage(keys[event.key], true);
    tabs[stage].focus();
  });
});
roles.addEventListener("click", (event) => {
  const button = event.target.closest("button[data-role]");
  if (!button) return;
  playing = false;
  isAdmin = button.dataset.role === "admin";
  showPhone();
  updatePlayer();
});
player.hidden = false;
player.addEventListener("click", () => {
  playing = !playing;
  updatePlayer();
});
tour.addEventListener("focusin", (event) => {
  if (event.target !== player && event.target.matches(":focus-visible")) {
    playing = false;
    updatePlayer();
  }
});
selectStage(0);

for (const link of document.querySelectorAll("[data-enlarge]")) {
  link.addEventListener("click", (event) => {
    if (typeof lightbox.showModal !== "function" || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    const [file, title, alt] = link.dataset.enlarge === "desktop" ? desktop : currentPhone();
    const image = byId("lightbox-image");
    image.src = "./assets/" + file + ".webp";
    image.alt = alt;
    byId("lightbox-title").textContent = title;
    byId("original-image").href = image.src;
    lightbox.showModal();
    updatePlayer();
  });
}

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
    updatePlayer();
  });
}

for (const dialog of [lightbox, sheet]) {
  dialog.querySelector(".close-control").addEventListener("click", () => dialog.close());
  dialog.addEventListener("click", (event) => {
    if (event.target === dialog) dialog.close();
  });
  dialog.addEventListener("close", () => {
    if (dialog === sheet && currentDownload) {
      const { option, trigger, content } = currentDownload;
      option.append(content);
      currentDownload = null;
      trigger.focus({ preventScroll: true });
    }
    updatePlayer();
  });
}

const relay = byId("relay");
const replay = byId("relay-replay");
const stops = Array.from(relay.querySelectorAll(".relay-stop"));
let relayTimers = [];
let currentStop = -1;

function setStop(index) {
  currentStop = index;
  stops.forEach((stop, i) => stop.classList.toggle("current", i === index));
}
function stopRelay() {
  relayTimers.forEach(clearTimeout);
  relayTimers = [];
  relay.classList.remove("run");
}
function playRelay() {
  stopRelay();
  if (reduced.matches) {
    setStop((currentStop + 1) % stops.length);
    return;
  }
  setStop(0);
  void relay.offsetWidth;
  relay.classList.add("run");
  relayTimers = [setTimeout(() => setStop(1), 1700), setTimeout(() => setStop(2), 3700)];
}
replay.hidden = false;
replay.addEventListener("click", playRelay);
function applyMotionPreference() {
  stopRelay();
  if (reduced.matches) playing = false;
  replay.setAttribute("aria-label", reduced.matches ? "查看下一环节" : "重播任务流");
  updatePlayer();
}
applyMotionPreference();
reduced.addEventListener("change", applyMotionPreference);
document.addEventListener("visibilitychange", updatePlayer);

if ("IntersectionObserver" in window) {
  let prefetched = false;
  new IntersectionObserver(([entry]) => {
    onScreen = entry.isIntersecting;
    if (onScreen && !prefetched) {
      prefetched = true;
      for (const [file] of [...frames.slice(1), admin]) new Image().src = "./assets/" + file + ".webp";
    }
    updatePlayer();
  }, { threshold: .2 }).observe(tour);
  const relayObserver = new IntersectionObserver(([entry]) => {
    if (!entry.isIntersecting) return;
    if (!reduced.matches) playRelay();
    relayObserver.disconnect();
  }, { threshold: .35 });
  relayObserver.observe(relay);
} else {
  onScreen = true;
  updatePlayer();
}

const hero = document.querySelector(".hero");
if (matchMedia("(hover: hover) and (pointer: fine)").matches) {
  hero.addEventListener("pointermove", (event) => {
    if (reduced.matches) return;
    const rect = hero.getBoundingClientRect();
    hero.style.setProperty("--pan-x", ((event.clientX - rect.left) / rect.width - .5) * 12 + "px");
    hero.style.setProperty("--pan-y", ((event.clientY - rect.top) / rect.height - .5) * 7 + "px");
  });
  hero.addEventListener("pointerleave", () => {
    hero.style.removeProperty("--pan-x");
    hero.style.removeProperty("--pan-y");
  });
}
