"use strict";

const byId = (id) => document.getElementById(id);
const state = {
  generation: 0, user: null, screen: "", filter: "all", board: null, boardBusy: false,
  options: null, optionsBusy: false, detailKey: "", detail: null, detailBusy: false, detailRevision: 0,
};
const attentionStatuses = new Set([
  "failed", "rejected", "waiting_input", "waiting_approval", "waiting_analysis_sync",
  "waiting_stage_recovery", "runner_disconnected",
]);
const taskTypes = { development: "自主研发", analysis: "问题分析" };
const stepLabels = { pending: "待开始", running: "进行中", completed: "已完成", failed: "失败", skipped: "已跳过" };
const cardDate = new Intl.DateTimeFormat("zh-CN", {
  month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
  hourCycle: "h23", timeZone: "Asia/Shanghai",
});
const detailDate = new Intl.DateTimeFormat("zh-CN", {
  year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
  hourCycle: "h23", timeZone: "Asia/Shanghai",
});
let noticeTimer;

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  return node;
}

function showMessage(id, value = "", error = false) {
  const node = byId(id);
  node.textContent = value;
  node.classList.toggle("error", error);
  node.hidden = !value;
}

function notify(text) {
  clearTimeout(noticeTimer);
  byId("notice").textContent = text;
  noticeTimer = setTimeout(() => { byId("notice").textContent = ""; }, 5200);
}

async function api(path, options = {}) {
  const headers = { Accept: "application/json" };
  if (options.body) headers["Content-Type"] = "application/json";
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 15000);
  try {
    const response = await fetch(path, { ...options, headers, signal: controller.signal, cache: "no-store" });
    const result = await response.json().catch(() => null);
    if (response.ok && result) return result;
    const detail = typeof result?.detail === "string" ? result.detail : "";
    const fallback = response.status >= 500 ? "服务暂不可用，请稍后再试。" : "请求未完成，请检查连接后重试。";
    const error = new Error(detail || fallback);
    error.status = response.status;
    throw error;
  } catch (error) {
    if (error.status) throw error;
    const message = error.name === "AbortError" ? "连接超时，请重试。" : "连接失败，请检查网络后重试。";
    throw new Error(message);
  } finally {
    clearTimeout(timer);
  }
}

function showLogin(message = "") {
  window.RequestFollowups?.stop({clear: true});
  Object.assign(state, {
    generation: state.generation + 1, user: null, screen: "", filter: "all", board: null, boardBusy: false,
    options: null, optionsBusy: false, detailKey: "", detail: null, detailBusy: false,
  });
  byId("starting").hidden = true;
  byId("workspace").hidden = true;
  byId("sign-in").hidden = false;
  byId("login-form").reset();
  byId("task-form").reset();
  byId("task-search").value = "";
  byId("task-list").replaceChildren();
  byId("detail-body").replaceChildren();
  byId("recipients").replaceChildren();
  byId("task-project").length = 1;
  byId("notice").textContent = "";
  byId("submit-button").disabled = true;
  byId("refresh-board").disabled = false;
  byId("refresh-detail").disabled = false;
  showMessage("account-message");
  showMessage("submit-message");
  showMessage("login-message", message, Boolean(message));
}

function handleSessionError(error) {
  if (error.status !== 401) return false;
  showLogin("登录已失效，请重新登录。");
  return true;
}

function showWorkspace(user) {
  if (document.body.dataset.mobileTarget) {
    location.reload();
    return;
  }
  state.user = user;
  const isAdmin = user.role === "admin";
  byId("starting").hidden = true;
  byId("sign-in").hidden = true;
  byId("workspace").hidden = false;
  const name = user.display_name || user.username;
  const initials = Array.from(name).slice(0, 1).join("").toUpperCase();
  byId("account-name").textContent = name;
  byId("account-username").textContent = "@" + user.username;
  byId("account-shortcut").textContent = initials;
  byId("account-avatar").textContent = initials;
  byId("account-role").textContent = isAdmin ? "管理员" : "项目经理";
  byId("board-title").textContent = isAdmin ? "任务看板" : "我的任务";
  byId("board-scope").textContent = isAdmin
    ? "显示全部未结束任务及最近 40 条记录"
    : "显示我提交的未结束任务及最近 40 条记录";
  renderRoute();
}

function tone(status) {
  if (attentionStatuses.has(status)) return "attention";
  if (status === "delivered") return "done";
  if (status === "cancelled") return "cancelled";
  return "active";
}

function labelBadge(text, signal) {
  const label = element("span", "status", text || "状态未知");
  label.dataset.tone = signal;
  return label;
}

function taskNumber(task) {
  return task.work_item_id ? "#" + task.work_item_id : "";
}

function timeLabel(value, formatter) {
  if (!value) return "";
  const parsed = new Date(value);
  return Number.isNaN(parsed.valueOf()) ? "" : formatter.format(parsed);
}

function detailHash(kind, id) {
  return "#detail/" + kind + "/" + id;
}

function executionTime(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return "";
  if (!seconds) return "不足 1 秒";
  const minutes = Math.floor(seconds / 60);
  const hours = Math.floor(minutes / 60);
  if (hours >= 24) return Math.floor(hours / 24) + " 天 " + hours % 24 + " 小时";
  if (hours) return hours + " 小时 " + minutes % 60 + " 分";
  return minutes ? minutes + " 分 " + seconds % 60 + " 秒" : seconds + " 秒";
}

function taskCard(task) {
  const item = element("li");
  const link = element("a", "task-card");
  link.href = detailHash(task.kind, task.id);
  link.dataset.tone = tone(task.status);
  const top = element("div", "card-top");
  top.append(element("span", "task-id", taskNumber(task) || taskTypes[task.task_type]), labelBadge(task.status_label, link.dataset.tone));
  const headline = task.title || task.project_name ||
    (task.kind === "intake" ? "等待识别项目" : taskTypes[task.task_type]) || "任务";
  const footer = element("div", "card-bottom");
  footer.append(element("span", "", [
    (task.project_name && task.project_name !== headline) ? task.project_name : "",
    task.work_item_id ? taskTypes[task.task_type] : "",
    state.user.role === "admin" ? task.requester_name : "",
  ].filter(Boolean).join(" · ")));
  const date = timeLabel(task.updated_at, cardDate);
  if (date) {
    const updated = element("time", "", date);
    updated.dateTime = task.updated_at;
    footer.append(updated);
  }
  link.append(top, element("strong", "card-title", headline), footer);
  item.append(link);
  return item;
}

function renderBoard() {
  document.querySelectorAll("[data-filter]").forEach((button) => {
    button.setAttribute("aria-pressed", String(button.dataset.filter === state.filter));
  });
  const runner = byId("runner");
  if (!state.board) {
    runner.textContent = "连接中";
    runner.classList.remove("online", "offline");
    byId("board-scope").hidden = true;
    for (const key of ["active", "done"]) byId("count-" + key).textContent = "—";
    return;
  }
  const { tasks, runner_online: online } = state.board;
  runner.textContent = online ? "执行器在线" : "执行器离线";
  runner.classList.toggle("online", online);
  runner.classList.toggle("offline", !online);
  const counts = { active: 0, attention: 0, done: 0, cancelled: 0 };
  const query = byId("task-search").value.trim().toLowerCase().replace(/^#/, "");
  const matches = tasks.filter((task) => {
    const group = tone(task.status);
    counts[group] += 1;
    if (state.filter !== "all" && state.filter !== group) return false;
    return !query || [task.work_item_id, task.title, task.project_name].some(
      (value) => String(value ?? "").toLowerCase().includes(query),
    );
  });
  for (const key of ["active", "done"]) byId("count-" + key).textContent = counts[key];
  window.AutoDevMotion?.metrics(byId("board"), [counts.active, counts.done]);
  byId("task-list").replaceChildren(...matches.map(taskCard));
  byId("board-scope").hidden = !tasks.length;
  showMessage("board-message", matches.length ? "" : (tasks.length ? "没有符合条件的任务。" : "当前还没有任务。"));
}

async function refreshBoard(passive = false) {
  if (state.boardBusy || (passive && byId("task-list").contains(document.activeElement))) return;
  const generation = state.generation;
  state.boardBusy = true;
  byId("refresh-board").disabled = true;
  if (!state.board) showMessage("board-message", "正在加载任务…");
  try {
    const result = await api("/api/mobile/tasks");
    if (generation !== state.generation) return;
    const previous = state.board;
    state.board = result;
    renderBoard();
    if (!previous) {
      byId("task-list").querySelectorAll(".task-card").forEach((card, index) => window.AutoDevMotion?.reveal(card, index));
    } else if (state.screen === "board" && result.tasks.some(task =>
      task.status === "delivered" && previous.tasks.some(old => old.id === task.id && tone(old.status) === "active")
    )) {
      window.AutoDevMotion?.burst(byId("count-done"));
    }
  } catch (error) {
    if (generation === state.generation && !handleSessionError(error)) {
      showMessage("board-message", state.board ? "任务上次刷新失败。" + error.message : error.message, true);
    }
  } finally {
    if (generation === state.generation) {
      state.boardBusy = false;
      byId("refresh-board").disabled = false;
    }
  }
}

function renderRecipients(recipients) {
  const unique = new Set();
  const rows = [];
  for (const target of recipients) {
    for (const email of target.emails) {
      const key = email.toLowerCase();
      if (unique.has(key)) continue;
      unique.add(key);
      const check = element("input");
      check.type = "checkbox";
      check.name = "notification_emails";
      check.value = email;
      check.defaultChecked = target.selected;
      const label = element("label");
      const content = element("span", "", target.name);
      content.append(element("small", "", email));
      label.append(check, content);
      rows.push(label);
    }
  }
  byId("recipients").replaceChildren(...rows);
  showMessage("recipient-message", rows.length ? "" : "暂无可选的通知邮箱。");
}

function updateTaskType() {
  const development = byId("task-form").elements.task_type.value === "development";
  byId("work-item").required = !development;
  byId("mobile-intake").hidden = !development || Boolean(byId("work-item").value);
  byId("submit-button").textContent = development && !byId("work-item").value ? "前往需求助手" : "提交任务";
  byId("deliverables").hidden = !development;
  byId("deliverables").disabled = !development;
}

async function loadOptions() {
  if (state.options || state.optionsBusy) return;
  const generation = state.generation;
  state.optionsBusy = true;
  byId("retry-options").hidden = true;
  showMessage("recipient-message", "正在加载提交选项…");
  try {
    const result = await api("/api/mobile/submission-options");
    if (generation !== state.generation) return;
    state.options = result;
    const projectSelect = byId("task-project");
    projectSelect.length = 1;
    for (const project of result.projects) projectSelect.add(new Option(project.name, project.id));
    for (const check of byId("deliverables").querySelectorAll("input")) {
      check.defaultChecked = result.delivery_options.includes(check.value);
    }
    renderRecipients(result.recipients);
    byId("submit-button").disabled = !result.projects.length;
    if (!result.projects.length) showMessage("submit-message", "当前没有可用的自动研发项目。", true);
  } catch (error) {
    if (generation === state.generation && !handleSessionError(error)) {
      byId("retry-options").hidden = false;
      showMessage("recipient-message", error.message, true);
    }
  } finally {
    if (generation === state.generation) state.optionsBusy = false;
  }
}

function detailSection(title) {
  const section = element("section", "panel detail-section");
  section.append(element("h2", "", title));
  return section;
}

function renderDetail(task) {
  const header = element("div", "panel");
  const top = element("div", "card-top");
  top.append(element("span", "task-id", taskNumber(task) || taskTypes[task.task_type]), labelBadge(task.status_label, tone(task.status)));
  header.append(top, element("h2", "detail-headline", task.title || (
    task.kind === "intake" ? "项目识别" : task.project_name || "任务"
  )));
  const details = [taskTypes[task.task_type], task.project_name, task.requester_name].filter(Boolean).join(" · ");
  if (details) header.append(element("p", "detail-meta", details));
  const updated = timeLabel(task.updated_at, detailDate);
  const elapsed = executionTime(task.duration_seconds);
  const timing = [updated && "更新于 " + updated, elapsed && "执行耗时 " + elapsed].filter(Boolean);
  if (timing.length) header.append(element("p", "detail-meta", timing.join(" · ")));
  if (task.can_followup) {
    const link = element("a", "mobile-followup-link", "需求追问 →");
    link.href = detailHash("request", task.id) + "/followup";
    header.append(link);
  }
  const body = [header];
  if (task.activity) {
    const section = detailSection("当前进展");
    section.append(element("p", "detail-text", task.activity));
    body.push(section);
  }
  if (task.result && task.result !== task.activity) {
    const section = detailSection("任务结果");
    section.append(element("p", "detail-text", task.result));
    body.push(section);
  }
  if (task.menu_links?.length) {
    const section = detailSection("新增菜单链接");
    for (const path of task.menu_links) {
      const item = element("p", "detail-text", path);
      const copy = element("button", "mobile-followup-link", "复制链接");
      copy.type = "button";
      copy.onclick = async () => {
        try {
          await navigator.clipboard.writeText(path);
          notify("菜单链接已复制");
        } catch {
          notify("请长按路径复制");
        }
      };
      section.append(item, copy);
    }
    body.push(section);
  }
  if (task.children.length) {
    const section = detailSection(task.kind === "intake" ? "已识别项目" : "关联项目");
    const list = element("ul", "task-list");
    list.append(...task.children.map(taskCard));
    section.append(list);
    body.push(section);
  }
  if (task.steps.length) {
    const section = detailSection("执行阶段");
    const steps = element("ol", "steps");
    for (const step of task.steps) {
      const item = element("li");
      const heading = element("div", "step-row");
      const signal = step.status === "completed" ? "done" : tone(step.status);
      heading.append(element("h3", "", step.name || "任务阶段"), labelBadge(stepLabels[step.status], signal));
      item.append(heading);
      if (step.message) item.append(element("p", "detail-text", step.message));
      steps.append(item);
    }
    section.append(steps);
    body.push(section);
  }
  byId("detail-body").replaceChildren(...body);
}

async function refreshDetail(passive = false) {
  if (!state.detailKey || state.detailBusy || (passive && byId("detail-body").contains(document.activeElement))) return;
  const key = state.detailKey;
  const generation = state.generation;
  const revision = state.detailRevision;
  const current = () => generation === state.generation && revision === state.detailRevision;
  state.detailBusy = true;
  byId("refresh-detail").disabled = true;
  if (!state.detail) showMessage("detail-message", "正在加载任务…");
  try {
    const result = await api("/api/mobile/tasks/" + key);
    if (!current()) return;
    state.detail = result.task;
    showMessage("detail-message");
    renderDetail(result.task);
  } catch (error) {
    if (current() && !handleSessionError(error)) showMessage("detail-message", error.message, true);
  } finally {
    if (current()) {
      byId("refresh-detail").disabled = false;
      state.detailBusy = false;
    }
  }
}

function fitFollowupViewport() {
  const viewport = window.visualViewport;
  const shell = byId("followup");
  if (state.screen === "followup" && viewport?.scale === 1) {
    shell.style.setProperty("--followup-viewport", Math.round(viewport.height) + "px");
  } else {
    shell.style.removeProperty("--followup-viewport");
  }
}

function renderRoute() {
  if (!state.user) return;
  const created = /^#submit\/([1-9]\d{0,9})$/.exec(location.hash);
  if (created && Number(created[1]) <= 2147483647) {
    byId("task-form").elements.task_type.value = "development";
    byId("task-project").value = "";
    byId("work-item").value = created[1];
    history.replaceState(history.state, "", "#submit");
    updateTaskType();
  }
  const hash = location.hash.slice(1);
  const match = /^detail\/(request|intake)\/([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})(\/followup)?$/i.exec(hash);
  const followup = match?.[1] === "request" && Boolean(match[3]);
  const screen = followup ? "followup" : match ? "detail" : (["submit", "account"].includes(hash) ? hash : "board");
  const key = match ? match[1] + "/" + match[2] : "";
  if (state.screen === screen && state.detailKey === key) return;
  const from = state.screen;
  const linkedTask = key === state.detailKey ? state.detail : null;
  if (from === "followup") window.RequestFollowups?.stop();
  state.screen = screen;
  state.detailKey = key;
  state.detailRevision += 1;
  state.detail = null;
  state.detailBusy = false;
  for (const name of ["board", "submit", "detail", "followup", "account"]) byId(name).hidden = screen !== name;
  byId("workspace").toggleAttribute("data-followup-open", followup);
  for (const name of ["board", "submit", "account"]) {
    const tab = byId("tab-" + name);
    if (name === screen || (name === "board" && (screen === "detail" || followup))) tab.setAttribute("aria-current", "page");
    else tab.removeAttribute("aria-current");
  }
  window.scrollTo(0, 0);
  if (from && !followup) byId(screen + "-title").focus({ preventScroll: true });
  if (screen === "board") {
    renderBoard();
    void refreshBoard();
  } else if (screen === "submit") {
    updateTaskType();
    void loadOptions();
  } else if (screen === "detail") {
    byId("detail-body").replaceChildren();
    void refreshDetail();
  } else if (followup) {
    byId("followup-back").href = detailHash("request", match[2]);
    byId("followup-task-number").textContent = linkedTask ? taskNumber(linkedTask) : "";
    fitFollowupViewport();
    window.RequestFollowups.mount({id: match[2]}, {actorId: state.user.id, onSessionError: handleSessionError});
    byId("followup-title").focus({preventScroll: true});
  }
}

byId("login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const button = form.querySelector("button");
  if (button.disabled) return;
  button.disabled = true;
  button.textContent = "正在登录…";
  showMessage("login-message");
  try {
    await api("/api/mobile/login", {
      method: "POST", body: JSON.stringify({
        username: form.elements.username.value.trim(), password: form.elements.password.value,
      }),
    });
    form.reset();
    location.reload();
  } catch (error) {
    showMessage("login-message", error.message, true);
  } finally {
    button.disabled = false;
    button.textContent = "登录";
  }
});

byId("task-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const button = byId("submit-button");
  if (!state.options || button.disabled) return;
  const values = new FormData(form);
  if (values.get("task_type") === "development" && !values.get("work_item_id")) {
    location.assign(byId("mobile-intake").href);
    return;
  }
  const workItem = Number(values.get("work_item_id"));
  if (!Number.isSafeInteger(workItem) || workItem < 1) {
    showMessage("submit-message", "请输入有效的 TFS 需求编号。", true);
    return;
  }
  const payload = {
    work_item_id: workItem,
    project_id: Number(values.get("project_id")) || null,
    task_type: values.get("task_type"),
    notification_emails: values.getAll("notification_emails"),
    delivery_options: values.getAll("delivery_options"),
  };
  if (!payload.notification_emails.length && byId("recipients").children.length) {
    showMessage("submit-message", "请选择通知邮箱。", true);
    return;
  }
  if (payload.task_type === "development" && !payload.delivery_options.length) {
    showMessage("submit-message", "请至少选择一个交付选项。", true);
    return;
  }
  const generation = state.generation;
  button.disabled = true;
  button.textContent = "正在提交…";
  showMessage("submit-message");
  try {
    const result = await api("/api/mobile/tasks", { method: "POST", body: JSON.stringify(payload) });
    if (generation !== state.generation) return;
    form.reset();
    state.filter = "all";
    byId("task-search").value = "";
    location.hash = detailHash(result.routing ? "intake" : "request", result.id);
    notify(result.message || "任务已提交。");
  } catch (error) {
    if (generation !== state.generation || handleSessionError(error)) return;
    showMessage("submit-message", error.message + (error.status ? "" : " 请先刷新看板确认是否已登记。"), true);
  } finally {
    button.textContent = "提交任务";
    if (generation === state.generation) button.disabled = false;
  }
});

byId("logout").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  showMessage("account-message");
  try {
    await api("/api/auth/logout", { method: "POST" });
    location.replace(location.pathname);
  } catch (error) {
    showMessage("account-message", error.message, true);
  } finally {
    button.disabled = false;
  }
});

document.querySelectorAll("[data-filter]").forEach((button) => {
  button.addEventListener("click", () => {
    state.filter = state.filter === button.dataset.filter ? "all" : button.dataset.filter;
    renderBoard();
  });
});
byId("task-search").addEventListener("input", renderBoard);
byId("refresh-board").addEventListener("click", () => { void refreshBoard(); });
byId("refresh-detail").addEventListener("click", () => { void refreshDetail(); });
byId("retry-options").addEventListener("click", () => { void loadOptions(); });
byId("task-form").addEventListener("change", updateTaskType);
byId("work-item").addEventListener("input", updateTaskType);
window.addEventListener("hashchange", renderRoute);
window.visualViewport?.addEventListener("resize", fitFollowupViewport);

function refreshVisible() {
  if (document.hidden || !state.user) return;
  if (state.screen === "board") void refreshBoard(true);
  if (state.screen === "detail" && !["delivered", "failed", "rejected", "cancelled"].includes(state.detail?.status)) {
    void refreshDetail(true);
  }
}

document.addEventListener("visibilitychange", refreshVisible);
setInterval(refreshVisible, 20000);
api("/api/mobile/session")
  .then((result) => showWorkspace(result.user))
  .catch((error) => showLogin(error.status === 401 ? "" : error.message));
