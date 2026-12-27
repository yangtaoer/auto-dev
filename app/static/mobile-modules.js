/* Mobile layout for the shared project, workshop and task controllers.
   Stage content, validation, drafts and writes stay in the browser workspace modules. */
window.MobileModules = (() => {
  "use strict";
  const params = new URLSearchParams(location.search);
  const requestId = params.get("request");
  const drawer = document.querySelector("#detail-drawer");
  function userRow(user, { avatar, name, status, emails, masks, date, self }) {
    const id = Number(user.id);
    return `<tr><td colspan="9"><div class="mobile-person">
      <button class="edit-user" data-id="${id}">${avatar}${name}<span>${status} ›</span></button>
      <details><summary>${user.role === "admin" ? "管理员" : "项目经理"} · ${self ? "本人" : "账号信息"}</summary>
        <div class="account-emails">${emails}</div>
        <div>个人 PAT ${masks}</div>
        <div>本机问答 · ${user.role === "admin" || user.qa_local_access ? "允许" : "未开放"}</div>
        <div>已交付 / 提交 · ${Number(user.delivered || 0)} / ${Number(user.tasks || 0)}　已建需求 · ${Number(user.stories || 0)}</div>
        <div>最近提交 · ${date(user.last_request_at)}</div>
        <div>注册时间 · ${date(user.created_at)}</div>
        ${self?"":'<button type="button" class="btn btn-secondary" data-manage-rights="'+id+'">菜单与操作权限</button>'}
        <button class="btn btn-secondary toggle-user" data-id="${id}" ${self ? "disabled" : ""}>${user.active ? "禁用" : "启用"}账号</button>
      </details></div></td></tr>`;
  }
  const stageLink = (stage, label, cls = "") =>
    '<button type="button" class="' +
    cls +
    '" data-task-switch="' +
    escapeHtml(stage) +
    '">' +
    escapeHtml(label) +
    "</button>";

  function addTimeline(task, panels, phases, brief, current) {
    const steps = phases
      .map((node) => {
        const { started, elapsed } = TaskWorkflow.timingLabels(node.timing);
        const time = [started, elapsed].filter((value) => value && value !== "—").join(" · ");
        const marker =
          node.state === "done"
            ? editorialIcon("check")
            : node.active
              ? TaskWorkflow.asset("current-stage", 28)
              : "";
        return `<button class="mobile-step" data-task-switch="${node.id}" data-phase="${node.state}">
        <i>${marker}</i><span><b>${escapeHtml(node.label)}</b>${time ? "<small>" + escapeHtml(time) + "</small>" : ""}</span>
        <em>${escapeHtml(node.statusLabel)}</em>${editorialIcon("chevron-right")}
      </button>`;
      })
      .join("");
    const extras = panels
      .filter(([id]) => ["overview", "followup"].includes(id))
      .map(([id, title]) => stageLink(id, title, "btn btn-secondary"))
      .join("");
    const live =
      task.status === "developing"
        ? '<button class="btn btn-primary" data-mobile-stream>查看研发过程</button>'
        : "";
    panels.unshift([
      "timeline",
      "执行轨迹",
      `${brief}<h3 class="mobile-track-heading">执行轨迹</h3>
      <div class="mobile-steps">${steps}</div>
      <div class="mobile-actions">${extras}${live}</div>`,
    ]);
    const target = task.id === requestId && params.get("stage");
    if (target && panels.some(([key]) => key === target)) return target;
    if (task.status === "waiting_approval" || task.status === "waiting_input") return current;
    return "timeline";
  }

  function renderPanels(head, panels, selected) {
    const options = panels
      .map(
        ([id, title]) =>
          `<option value="${id}" ${id === selected ? "selected" : ""}>${escapeHtml(title)}</option>`,
      )
      .join("");
    return `${head}<div class="mobile-stage-picker">
        ${stageLink("timeline", "全部轨迹", "mobile-track-link")}
        <select aria-label="切换任务阶段">${options}</select>
      </div>
      <div class="mobile-task-body">
      ${panels
        .map(
          ([id, title, html]) =>
            `<section class="task-tab-panel" data-panel="${id}" aria-label="${escapeHtml(title)}" tabindex="-1" ${selected === id ? "" : "hidden"}>${html}</section>`,
        )
        .join("")}</div>`;
  }
  function bindTask(task) {
    const select = drawer.querySelector(".mobile-stage-picker select");
    select.onchange = () => TaskDialog.select(select.value);
    const live = drawer.querySelector("[data-mobile-stream]");
    if (live) live.onclick = () => openDevCoreStream(task.id, task.work_item_id, task);
  }
  document.addEventListener("autodev:task-stage", ({ detail }) => {
    const select = drawer.querySelector(".mobile-stage-picker select");
    if (select) select.value = detail.stage;
  });
  if (phoneView === "task") {
    document.title = "任务详情 · AutoDev";
    const back = document.querySelector("[data-workspace-back]");
    const close = document.getElementById("close-detail");
    close.textContent = "‹";
    close.setAttribute("aria-label", "返回");
    close.addEventListener("click", () => back.click());
    window.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !drawer.classList.contains("open")) back.click();
    });
  }
  const search = document.querySelector("#mobile-project-query");
  if (search)
    search.oninput = () => {
      const value = search.value.trim().toLowerCase();
      for (const card of document.querySelectorAll("#project-grid .project-card")) {
        card.hidden = !card.textContent.toLowerCase().includes(value);
      }
    };

  // Start only the requested workspace. Do not run desktop dashboard queries in the background.
  document.addEventListener("DOMContentLoaded", () => {
    if (phoneView !== "task") {
      switchView(phoneView);
    } else if (/^[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}$/i.test(requestId || "")) {
      void openDetail(requestId);
    } else location.replace("/mobile/#board");
  });
  return { addTimeline, renderPanels, bindTask, userRow };
})();
