"use strict";

const byId = (id) => document.getElementById(id);
const state = {
  screen: "",
  user: null,
  filter: "all",
  board: null,
  boardBusy: false,
  options: null,
  optionsBusy: false,
  projects: null,
  generation: 0,
  filters: {},
  page: 1,
  recordsVersion: 0,
  positions: new Map(),
};
const attentionStatuses = new Set([
  "failed",
  "rejected",
  "waiting_input",
  "waiting_approval",
  "waiting_analysis_sync",
  "waiting_stage_recovery",
  "runner_disconnected",
]);
const taskTypes = { development: "自主研发", analysis: "问题分析" };
const modes = {
  routing: "识别中",
  local_package: "本地打包",
  sichuan_auto_review: "四川审核",
  sichuan_review_local_package: "四川审核后打包",
  product_manual_review: "产品审核",
};
const actions = {
  approve: ["待确认", "去确认", "stack"],
  accept: ["待验收", "去验收", "accept"],
  repair: ["需返修", "查看返修", "history"],
  supplement: ["待补充", "去补充", "alert"],
};
const dateFormat = new Intl.DateTimeFormat("zh-CN", {
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
  timeZone: "Asia/Shanghai",
});
let noticeTimer, searchTimer;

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
  noticeTimer = setTimeout(() => {
    byId("notice").textContent = "";
  }, 5200);
}

async function api(path, options = {}) {
  const headers = { Accept: "application/json" };
  if (options.body) headers["Content-Type"] = "application/json";
  const controller = new AbortController();
  const timer = !options.method && setTimeout(() => controller.abort(), 15000);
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
  state.generation++;
  state.user = null;
  byId("starting").hidden = byId("workspace").hidden = true;
  byId("sign-in").hidden = false;
  document.body.dataset.view = "login";
  byId("login-form").reset();
  showMessage("login-message", message, Boolean(message));
}

function handleSessionError(error) {
  if (error.status !== 401) return false;
  // Discard all rendered rows, dialog state and role-specific links on expiration.
  location.reload();
  return true;
}
function showWorkspace(user) {
  if (
    !window.__USER__ ||
    user.id !== window.__USER__.id ||
    user.role !== window.__USER__.role ||
    user.permission_revision !== window.__USER__.permission_revision ||
    document.body.dataset.mobileTarget
  ) {
    location.reload();
    return;
  }
  state.user = user;
  const saved = history.state?.mobileList;
  if (saved?.owner === user.id && saved.role === user.role && saved.hash === location.hash) {
    state.filters = saved.filters;
    state.page = saved.page;
    byId("task-search").value = saved.query;
    state.positions.set(saved.screen, saved.position);
  }
  const name = user.display_name || user.username;
  for (const key of ["account-avatar", "account-shortcut"]) byId(key).textContent = Array.from(name)[0];
  byId("account-name").textContent = name;
  byId("account-username").textContent = "@" + user.username;
  byId("account-role").textContent = user.role === "admin" ? "管理员 · 全局任务" : "项目经理 · 个人任务";
  const hour = new Date().getHours();
  byId("home-title").textContent =
    (hour < 6 ? "你好" : hour < 12 ? "早上好" : hour < 18 ? "下午好" : "晚上好") + "，" + name;
  byId("starting").hidden = byId("sign-in").hidden = true;
  byId("workspace").hidden = false;
  renderRoute();
}
// Keep the ledger's search, filters and position in its own history entry only.
window.addEventListener("pagehide", () => {
  if (!state.user || !["board", "records"].includes(state.screen)) return;
  history.replaceState(
    {
      mobileList: {
        owner: state.user.id,
        role: state.user.role,
        screen: state.screen,
        hash: location.hash,
        query: byId("task-search").value,
        page: state.page,
        filters: state.filters,
        position: byId("board").querySelector(".body").scrollTop,
      },
    },
    "",
  );
});
function empty(text, pose = 1) {
  const node = element("div", "empty");
  node.append(element("i", "pose s" + pose), element("p", "", text));
  return node;
}

function taskUrl(task, stage = "") {
  if (task.kind === "intake" || task.record_type === "intake") return "#detail/intake/" + task.id;
  const query = new URLSearchParams({ view: "task", request: task.id });
  if (stage) query.set("stage", stage);
  return "/mobile/?" + query;
}

function executionTime(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return "";
  if (!seconds) return "不足 1 秒";
  const minutes = Math.floor(seconds / 60);
  const hours = Math.floor(minutes / 60);
  if (hours >= 24) return Math.floor(hours / 24) + " 天 " + (hours % 24) + " 小时";
  if (hours) return hours + " 小时 " + (minutes % 60) + " 分";
  return minutes ? minutes + " 分 " + (seconds % 60) + " 秒" : seconds + " 秒";
}

function taskRow(task, action = "", running = false) {
  const [label, verb, icon] = actions[action] || [];
  const status = task.display_status || task.status;
  const attention = attentionStatuses.has(status) || ["approve", "supplement", "repair"].includes(action);
  const color = attention ? "rust" : "teal";
  const link = element("a", running ? "run" : "row");
  link.classList.toggle("disconnected", ["runner_disconnected", "waiting_runner"].includes(status));
  link.href = taskUrl(task, ["accept", "repair"].includes(action) ? "acceptance" : "");
  const symbol =
    icon ||
    (attention
      ? "alert"
      : task.status === "delivered"
        ? "box"
        : task.status === "waiting_merge"
          ? "merge"
          : task.task_type === "analysis"
            ? "search"
            : "code");
  const tile = element("i", running ? "pic ix3 col0 line1" : "tile " + color);
  if (!running)
    tile.innerHTML =
      '<svg aria-hidden="true"><use href="/static/mobile-v2/icons.svg#i-' + symbol + '"/></svg>';
  const content = element("span", "grow");
  const id = task.work_item_id ? "#" + task.work_item_id : "";
  const title = task.title || task.project_name || taskTypes[task.task_type] || "任务";
  const activity = task.activity || task.current_activity;
  content.append(element("b", "", title));
  if (running) {
    const line = element("small", "activity", activity || task.status_label);
    line.prepend(element("i", "lamp"));
    content.append(line);
  }
  const ledger = state.screen === "records";
  content.append(
    element(
      "small",
      "",
      [
        id,
        label || task.project_name,
        ledger && taskTypes[task.task_type],
        state.user.role === "admin" && task.requester_name,
      ]
        .filter(Boolean)
        .join(" · "),
    ),
  );
  if (ledger && !action && !running) {
    const date = new Date(task.updated_at || task.created_at);
    content.append(
      element(
        "small",
        "",
        [
          modes[task.delivery_mode],
          executionTime(task.duration_seconds),
          Number.isFinite(date.valueOf()) && dateFormat.format(date),
        ]
          .filter(Boolean)
          .join(" · "),
      ),
    );
  }
  if (!action && !running && activity && (ledger || task.executing))
    content.append(element("small", "activity", activity));
  link.append(
    tile,
    content,
    element(
      "span",
      "end " + color,
      running ? "›" : verb || task.status_label || task.display_status || task.status,
    ),
  );
  return link;
}

function renderHome() {
  const { inbox, tasks, stats, runner_online: online } = state.board;
  byId("pending-count").textContent = inbox.length;
  const todo = inbox.slice(0, 2).map((task) => taskRow(task, task.action));
  const addRows = (id, list) =>
    byId(id).replaceChildren(...(list.length ? list : [empty("暂时没有待办", 0)]));
  addRows("todo-preview", todo);
  if (state.screen === "inbox")
    addRows(
      "inbox-list",
      inbox.map((task) => taskRow(task, task.action)),
    );
  const runner = online ? "执行器在线" : "执行器离线";
  const lastSeen = Date.parse(state.board.last_seen_at);
  byId("runner-status").textContent = Number.isFinite(lastSeen)
    ? runner + " · 最近心跳 " + dateFormat.format(lastSeen)
    : runner;
  if (byId("runner")) {
    byId("runner").textContent = runner;
    byId("runner").classList.toggle("online", online);
    for (const key of ["executing", "waiting_merge", "success"]) byId("stat-" + key).textContent = stats[key];
  } else {
    const task =
      tasks.find((item) => item.executing) ||
      tasks.find((item) => item.status === "runner_disconnected" || group(item) === "active");
    byId("running-preview").replaceChildren(
      task
        ? taskRow(task, "", true)
        : empty(online ? "暂无进行中的任务" : "执行器离线，已登记的任务将在上线后继续", online ? 0 : 2),
    );
  }
}
function group(task) {
  if (attentionStatuses.has(task.status)) return "attention";
  if (task.status === "delivered") return "done";
  return task.status === "cancelled" ? "cancelled" : "active";
}
function matches(task, query) {
  return (
    !query ||
    [task.work_item_id, task.title, task.project_name].some((value) =>
      String(value || "")
        .toLowerCase()
        .includes(query),
    )
  );
}
function listRows(items) {
  byId("task-list").replaceChildren(
    ...(items.length ? items.map((t) => taskRow(t)) : [empty("没有符合条件的任务")]),
  );
}
function renderBoard() {
  if (!state.board || state.screen !== "board") return;
  document.querySelectorAll("[data-filter]").forEach((button) => {
    const selected = button.dataset.filter === state.filter;
    button.setAttribute("aria-pressed", String(selected));
    button.classList.toggle("on", selected);
  });
  const query = byId("task-search").value.trim().toLowerCase().replace(/^#/, "");
  const tasks = state.board.tasks.filter((task) => {
    const filter = state.filter;
    return (
      (filter === "all" ||
        filter === group(task) ||
        filter === task.status ||
        (filter === "executing" && task.executing)) &&
      matches(task, query)
    );
  });
  byId("board-scope").textContent =
    { executing: "运行中", waiting_merge: "等待合并" }[state.filter] ||
    (state.user.role === "admin" ? "全部未结束任务及最近 40 条记录" : "我提交的未结束任务及最近 40 条记录");
  listRows(tasks);
}
function renderCatalog() {
  const query = byId("function-search").value.trim().toLowerCase().replace(/^#/, "");
  const search = state.screen === "search";
  let found = false;
  for (const set of document.querySelectorAll("#catalog .set")) {
    for (const entry of set.querySelectorAll("[data-terms]")) {
      entry.hidden = !(entry.textContent + " " + entry.dataset.terms).toLowerCase().includes(query);
    }
    set.hidden = !set.querySelector("[data-terms]:not([hidden])");
    if (!set.hidden) found = true;
  }
  const results = byId("search-results");
  results.replaceChildren();
  if (search && query && state.board) {
    const tasks = state.board.tasks.filter((task) => matches(task, query));
    results.append(
      element("h2", "", "任务"),
      ...tasks.map((task) => taskRow(task)),
      element("a", "text", "在全部交付记录中搜索 ›"),
    );
    if(state.user.permissions?.requests===false)results.lastChild.hidden=true;
    results.lastChild.href = "#records";
    results.lastChild.onclick = () => {
      byId("task-search").value = query;
      state.page = 1;
    };
    found = found || tasks.length > 0;
  }
  byId("catalog-message").hidden = found;
}

async function refreshBoard(passive = false) {
  if (state.user?.permissions?.dashboard === false) return;
  if (state.boardBusy || (passive && byId("task-list").contains(document.activeElement))) return;
  state.boardBusy = true;
  try {
    state.board = await api("/api/mobile/tasks");
    showMessage("home-message");
    renderHome();
    renderBoard();
    if (state.screen === "board" && state.positions.has("board")) {
      byId("board").querySelector(".body").scrollTop = state.positions.get("board");
      state.positions.delete("board");
    }
    if (state.screen === "search") renderCatalog();
  } catch (error) {
    if (handleSessionError(error)) return;
    if (state.screen === "home") showMessage("home-message", error.message, true);
    else if (state.screen === "board" && !state.board) byId("board-scope").textContent = error.message;
    else notify(error.message);
  } finally {
    state.boardBusy = false;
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
      const label = element("label", "radio");
      const content = element("span", "", target.name);
      content.append(element("small", "", email));
      label.append(check, content);
      rows.push(label);
    }
  }
  byId("recipients").replaceChildren(...rows);
  updateMail();
  showMessage("recipient-message", rows.length ? "" : "暂无可选的通知邮箱。");
}

function updateTaskType() {
  const development = byId("task-form").elements.task_type.value === "development";
  byId("work-item").required = !development;
  byId("mobile-intake").hidden = !development || Boolean(byId("work-item").value);
  byId("submit-button").textContent =
    development && !byId("work-item").value
      ? "前往需求助手"
      : development
        ? "确认并进入队列"
        : "开始问题分析";
  byId("analysis-hint").hidden = development;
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

function updateMail() {
  const selected = [...byId("recipients").querySelectorAll(":checked")].map((input) => input.value);
  byId("selected-mail").textContent = selected.length ? selected.join("、") : "未选择邮箱";
}
byId("choose-mail").onclick = () => byId("mail-sheet").showModal();
byId("close-mail").onclick = () => byId("mail-sheet").close();
byId("recipients").onchange = updateMail;

async function catalog() {
  if(state.user?.permissions?.projects===false)return Promise.resolve([]);
  if (!state.projects) {
    state.projects = api("/api/mobile/projects")
      .then((result) => result.projects)
      .catch((error) => {
        state.projects = null;
        throw error;
      });
  }
  return state.projects;
}
async function showProjects() {
  try {
    if (!state.projects) byId("project-list").textContent = "正在读取项目目录…";
    const projects = await catalog();
    const query = byId("alias-search").value.trim().toLowerCase();
    const cards = projects
      .filter((p) =>
        [p.name, ...(p.routing_title_keywords || [])].some((value) => value.toLowerCase().includes(query)),
      )
      .map((project) => {
        const card = element("details");
        card.append(
          element("summary", "", project.name),
          element("p", "", (project.routing_title_keywords || []).join("、") || "暂无别名"),
          element("p", "small", modes[project.delivery_mode] || "按项目策略交付"),
        );
        const link = element("a", "text", "进入系统问答 ›");
        link.href = "/mobile/?view=qa&project=" + encodeURIComponent(project.project_key);
        card.append(link);
        return card;
      });
    byId("project-list").replaceChildren(...(cards.length ? cards : [empty("没有匹配的项目")]));
  } catch (error) {
    if (!handleSessionError(error)) byId("project-list").replaceChildren(empty(error.message, 2));
  }
}
async function loadRecords() {
  const version = ++state.recordsVersion;
  const query = new URLSearchParams({
    ...state.filters,
    page: state.page,
    page_size: 15,
    compact: 1,
    keyword: byId("task-search").value.trim().replace(/^#/, ""),
  });
  try {
    const { items, pagination } = await api("/api/delivery-records?" + query);
    if (version !== state.recordsVersion || state.screen !== "records") return;
    const { page, total, total_pages: pages } = pagination;
    state.page = page;
    listRows(items);
    byId("board").querySelector(".body").scrollTop = state.positions.get("records") || 0;
    byId("board-scope").textContent =
      (state.user.role === "admin" ? "全局记录" : "我提交的与指派给我的验收") +
      " · " +
      total +
      " 条" +
      (Object.values(state.filters).some(Boolean) ? " · 已筛选" : "");
    byId("page-number").textContent = page + " / " + pages;
    byId("prev-page").disabled = page <= 1;
    byId("next-page").disabled = page >= pages;
    document.querySelector(".pager").hidden = pages <= 1;
  } catch (error) {
    if (version === state.recordsVersion && !handleSessionError(error)) {
      byId("task-list").replaceChildren(empty(error.message, 2));
      document.querySelector(".pager").hidden = true;
    }
  }
}
function changePage(page) {
  state.page = page;
  state.positions.delete("records");
  byId("board").querySelector(".body").scrollTop = 0;
  void loadRecords();
}
byId("prev-page").onclick = () => changePage(state.page - 1);
byId("next-page").onclick = () => changePage(state.page + 1);
const filters = byId("filters");
byId("filter-open").onclick = async () => {
  try {
    const [projects, people] = await Promise.all([
      catalog(),
      state.user.role === "admin" && state.user.permissions?.users!==false ? api("/api/users") : null,
    ]);
    const fields = filters.elements;
    fields.project_key.length = 1;
    for (const project of projects) fields.project_key.add(new Option(project.name, project.project_key));
    if (people) {
      fields.requester_id.length = 1;
      for (const user of people.users) fields.requester_id.add(new Option(user.display_name, user.id));
    }
    filters.reset();
    for (const [key, value] of Object.entries(state.filters)) fields[key].value = value;
    byId("filter-sheet").showModal();
  } catch (error) {
    if (!handleSessionError(error)) notify(error.message);
  }
};
byId("close-filter").onclick = () => byId("filter-sheet").close();
byId("filter-reset").onclick = () => {
  filters.elements.date_to.setCustomValidity("");
  filters.reset();
  filters.requestSubmit();
};
filters.onsubmit = (event) => {
  event.preventDefault();
  const values = Object.fromEntries(new FormData(filters));
  if (values.date_from && values.date_to && values.date_from > values.date_to) {
    filters.elements.date_to.setCustomValidity("结束日期不能早于开始日期");
    filters.reportValidity();
    return;
  }
  state.filters = values;
  state.page = 1;
  byId("filter-sheet").close();
  if (state.screen !== "records") location.hash = "records";
  else changePage(1);
};
filters.oninput = () => filters.elements.date_to.setCustomValidity("");

async function refreshIntake() {
  const key = state.key;
  const host = byId("detail-body");
  try {
    const { task } = await api("/api/mobile/tasks/intake/" + key);
    if (state.key !== key) return;
    if (task.children.length === 1) {
      location.replace(taskUrl(task.children[0]));
      return;
    }
    host.replaceChildren(
      element("h2", "mt", "#" + task.work_item_id),
      element("strong", "badge", task.status_label),
      element("p", "panel", task.activity || task.result || "等待执行器"),
    );
    for (const child of task.children) host.append(taskRow(child));
    if (task.status === "failed") {
      const retry = element("a", "secondary mt", "重新填写任务");
      retry.href = "#submit/" + task.work_item_id;
      host.append(retry);
    }
  } catch (error) {
    if (state.key === key && !handleSessionError(error)) host.replaceChildren(empty(error.message, 2));
  }
}
function renderRoute() {
  if (!state.user) return;
  const hash = location.hash.slice(1);
  const task = /^detail\/(request|intake)\/([0-9a-f-]{36})(\/followup)?$/i.exec(hash);
  if (task?.[1] === "request") {
    location.replace(taskUrl({ id: task[2] }, task[3] ? "followup" : ""));
    return;
  }
  const [name, filter] = hash.split("/");
  const required = ({board:"dashboard",inbox:"dashboard",capacity:"dashboard",records:"requests",projects:"projects",submit:"submit"})[name];
  if(required && state.user.permissions?.[required]===false){location.replace("#home");return;}
  const screen = task
    ? "detail"
    : ["board", "submit", "account", "all", "inbox", "capacity", "records", "projects", "search"].includes(
          name,
        )
      ? name
      : "home";
  const target = screen === "records" ? "board" : screen === "search" ? "all" : screen;
  const previous = document.querySelector("#mobile-main > section:not([hidden]) .body");
  if (previous) state.positions.set(state.screen, previous.scrollTop);
  clearTimeout(searchTimer);
  state.recordsVersion++;
  state.screen = screen;
  state.key = task?.[2] || "";
  document.body.dataset.view = target;
  document
    .querySelectorAll("#mobile-main > section")
    .forEach((section) => (section.hidden = section.id !== target));
  const nav = document.querySelector(".app-tabbar");
  nav.hidden = !["home", "board", "account"].includes(screen);
  for (const item of nav.querySelectorAll("a")) {
    if (item.id === "tab-" + screen) item.setAttribute("aria-current", "page");
    else item.removeAttribute("aria-current");
  }
  const title = byId(target + "-title");
  if (screen === "submit") {
    const form = byId("task-form");
    form.elements.task_type.value = filter === "analysis" ? "analysis" : "development";
    if (/^[1-9]\d{0,15}$/.test(filter || "")) {
      byId("work-item").value = filter;
      byId("task-project").value = "";
      history.replaceState(history.state, "", "#submit");
    }
    updateTaskType();
    void loadOptions();
  } else if (target === "board") {
    const records = screen === "records";
    title.textContent = records ? "交付记录" : "任务";
    byId("records-link").hidden = records;
    byId("back-board").hidden = !records;
    byId("board").querySelector(".seg").hidden = records;
    document.querySelector(".pager").hidden = true;
    byId("task-list").replaceChildren();
    byId("board-scope").textContent = "正在读取任务…";
    if (records) {
      if (filter === "delivered") {
        state.filters = { status: "delivered" };
        state.page = 1;
        byId("task-search").value = "";
        history.replaceState(history.state, "", "#records");
      }
      void loadRecords();
    } else {
      state.filter = filter || "all";
      renderBoard();
      void refreshBoard();
    }
  } else if (target === "all") {
    title.textContent = screen === "search" ? "搜索" : "全部功能";
    byId("function-search").value = "";
    byId("function-search").placeholder =
      screen === "search" ? "搜索功能、任务编号或项目" : "搜索功能，如交付记录";
    renderCatalog();
    if (screen === "search") void refreshBoard();
  } else if (screen === "projects") void showProjects();
  else if (screen === "detail") {
    byId("detail-body").textContent = "正在识别项目…";
    void refreshIntake();
  } else if (screen !== "account") {
    if (state.board) renderHome();
    void refreshBoard();
  }
  document.title = title.textContent + " · AutoDev";
  if (previous) title.focus({ preventScroll: true });
  const position = state.positions.get(screen) || 0;
  byId(target).querySelector(".body").scrollTop = position;
  if (screen === "search") byId("function-search").focus();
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
      method: "POST",
      body: JSON.stringify({
        username: form.elements.username.value.trim(),
        password: form.elements.password.value,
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
    updateMail();
    location.assign(taskUrl({ kind: result.routing ? "intake" : "request", id: result.id }));
    notify(result.message || "任务已提交。");
  } catch (error) {
    if (generation !== state.generation || handleSessionError(error)) return;
    showMessage(
      "submit-message",
      error.message + (error.status ? "" : " 请先刷新看板确认是否已登记。"),
      true,
    );
  } finally {
    updateTaskType();
    if (generation === state.generation) button.disabled = false;
  }
});

byId("logout").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  if (!(await window.mobileConfirm("退出当前账号？", "退出登录"))) return;
  button.disabled = true;
  showMessage("account-message");
  try {
    await api("/api/auth/logout", { method: "POST" });
    location.replace("/mobile/");
  } catch (error) {
    showMessage("account-message", error.message, true);
  } finally {
    button.disabled = false;
  }
});

document.querySelectorAll("[data-filter]").forEach((button) => {
  button.onclick = () => {
    state.filter = button.dataset.filter;
    history.replaceState(history.state, "", "#board/" + state.filter);
    renderBoard();
  };
});
byId("function-search").oninput = renderCatalog;
byId("alias-search").oninput = showProjects;
byId("task-search").oninput = () => {
  if (state.screen === "records") {
    clearTimeout(searchTimer);
    state.recordsVersion++;
    searchTimer = setTimeout(() => changePage(1), 250);
  } else renderBoard();
};
if (byId("entry-look")) byId("entry-look").onclick = (event) => {
  event.preventDefault();
  if (window.AutoDevAppearance) window.AutoDevAppearance.open();
  else notify("外观目录正在加载，请稍后重试");
};
byId("entry-token").onclick = (event) => {
  event.preventDefault();
  document.querySelector("[data-pat-open]").click();
};
window.switchView = (name) => {
  if (name === "workshop") location.assign("/mobile/?view=workshop");
};
byId("task-form").addEventListener("change", updateTaskType);
byId("work-item").addEventListener("input", updateTaskType);
window.addEventListener("hashchange", renderRoute);

function refreshVisible(passive = true) {
  if (document.hidden || !state.user) return;
  if (["home", "board", "inbox", "capacity"].includes(state.screen)) void refreshBoard(passive);
  if (state.screen === "detail") void refreshIntake();
  if (!passive && state.screen === "records") void loadRecords();
}
document
  .querySelectorAll("[data-refresh]")
  .forEach((button) => (button.onclick = () => refreshVisible(false)));
document.addEventListener("visibilitychange", () => refreshVisible());
setInterval(refreshVisible, 20000);
api("/api/mobile/session")
  .then(({ user }) => showWorkspace(user))
  .catch((error) => showLogin(error.status === 401 ? "" : error.message));
