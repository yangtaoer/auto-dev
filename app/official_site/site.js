"use strict";

const root = document.documentElement;
root.classList.add("enhanced");

const menu = document.querySelector(".menu-toggle");
const navigation = document.querySelector("#navigation");
function setMenu(open) {
  navigation.classList.toggle("nav-open", open);
  menu.setAttribute("aria-expanded", String(open));
  menu.setAttribute("aria-label", open ? "关闭菜单" : "打开菜单");
}
menu.addEventListener("click", () => setMenu(menu.getAttribute("aria-expanded") !== "true"));
navigation.querySelectorAll("a").forEach((link) => link.addEventListener("click", () => setMenu(false)));
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && menu.getAttribute("aria-expanded") === "true") {
    setMenu(false);
    menu.focus();
  }
});

const motion = window.matchMedia("(prefers-reduced-motion: reduce)");
if (!motion.matches) {
  root.classList.add("motion-enabled");
  if ("IntersectionObserver" in window) {
    const appear = new IntersectionObserver((entries) => {
      for (const entry of entries) {
        if (entry.isIntersecting) {
          entry.target.classList.add("show");
          appear.unobserve(entry.target);
        }
      }
    }, {threshold: .12});
    document.querySelectorAll("[data-reveal]").forEach((node) => appear.observe(node));
  } else {
    document.querySelectorAll("[data-reveal]").forEach((node) => node.classList.add("show"));
  }
  if (window.matchMedia("(pointer: fine)").matches) {
    const hero = document.querySelector(".hero");
    let frame = 0;
    hero.addEventListener("pointermove", (event) => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        const box = hero.getBoundingClientRect();
        hero.style.setProperty("--art-x", ((event.clientX - box.left) / box.width - .5) * -18 + "px");
        hero.style.setProperty("--art-y", ((event.clientY - box.top) / box.height - .5) * -12 + "px");
      });
    });
    hero.addEventListener("pointerleave", () => {
      cancelAnimationFrame(frame);
      hero.style.removeProperty("--art-x");
      hero.style.removeProperty("--art-y");
    });
  }
}

const stages = [
  {
    description: "读取已提交的需求，寻找对应项目，并生成可跟踪的工作项。",
    status: "已完成登记",
    events: [["读取需求描述", "完成"], ["识别关联项目", "完成"], ["等待执行器领取", "待执行"]],
  },
  {
    description: "DevCore 在隔离工作区内分析需求并执行研发，工作台同步阶段和进展。",
    status: "研发进行中",
    events: [["执行器领取任务", "完成"], ["建立隔离工作区", "完成"], ["实现变更并运行验证", "进行中"]],
  },
  {
    description: "根据项目规则创建 PR，记录审核和合并状态，再推进构建和校验。",
    status: "构建进行中",
    events: [["提交 PR", "完成"], ["记录审核结果", "完成"], ["构建与打包验证", "进行中"]],
  },
  {
    description: "汇总可交付的安装包、配置及说明。团队在工作台查看产物和任务结果。",
    status: "已归档交付",
    events: [["汇集交付产物", "完成"], ["更新任务记录", "完成"], ["发送交付通知", "完成"]],
  },
];
const tabs = Array.from(document.querySelectorAll(".flow-tab"));
const preview = document.querySelector("#flow-preview");
const description = document.querySelector("#flow-description");
const eventList = document.querySelector("#flow-events");
const status = document.querySelector("#flow-status");

function selectStage(index, focus = false) {
  const stage = stages[index];
  for (const [position, tab] of tabs.entries()) {
    tab.setAttribute("aria-selected", String(position === index));
    tab.tabIndex = position === index ? 0 : -1;
  }
  preview.dataset.stage = String(index);
  preview.setAttribute("aria-labelledby", tabs[index].id);
  description.textContent = stage.description;
  status.textContent = stage.status;
  eventList.replaceChildren(...stage.events.map(([action, state]) => {
    const item = document.createElement("li");
    const indicator = document.createElement("span");
    indicator.className = state === "完成" ? "event-indicator" : "event-indicator event-current";
    indicator.setAttribute("aria-hidden", "true");
    const label = document.createElement("span");
    label.textContent = action;
    const stateLabel = document.createElement("span");
    stateLabel.className = "event-status";
    stateLabel.textContent = state;
    item.append(indicator, label, stateLabel);
    return item;
  }));
  preview.classList.remove("is-switching");
  requestAnimationFrame(() => requestAnimationFrame(() => preview.classList.add("is-switching")));
  if (focus) tabs[index].focus();
}
tabs.forEach((tab, index) => {
  tab.addEventListener("click", () => selectStage(index));
  tab.addEventListener("keydown", (event) => {
    let next;
    if (event.key === "ArrowDown" || event.key === "ArrowRight") next = (index + 1) % tabs.length;
    if (event.key === "ArrowUp" || event.key === "ArrowLeft") next = (index + tabs.length - 1) % tabs.length;
    if (event.key === "Home") next = 0;
    if (event.key === "End") next = tabs.length - 1;
    if (next !== undefined) {
      event.preventDefault();
      selectStage(next, true);
    }
  });
});

const checksum = document.querySelector("#apk-checksum");
const copyStatus = document.querySelector("#copy-status");
document.querySelector("#copy-checksum").addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(checksum.textContent.trim());
    copyStatus.textContent = "已复制";
  } catch {
    const range = document.createRange();
    range.selectNodeContents(checksum);
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    copyStatus.textContent = "已选中，可手动复制";
  }
});
