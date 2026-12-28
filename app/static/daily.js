/* Shared desktop and mobile workspace. The server owns all schedules and approvals. */
(() => {
  "use strict";
  const root = document.getElementById("view-daily");
  if (!root) return;
  const $ = (id) => document.getElementById("dy-" + id);
  const all = (selector) => [...root.querySelectorAll(selector)];
  const text = (tag, value, cls = "") => {
    const el = document.createElement(tag);
    if (cls) el.className = cls;
    el.textContent = value ?? "";
    return el;
  };
  const button = (value, action) => {
    const el = text("button", value);
    el.type = "button";
    el.onclick = action;
    return el;
  };
  const choices = (select, options, value) => {
    select.replaceChildren(...options.map(([id, name]) => new Option(name, id)));
    if (options.some((o) => o[0] === value)) select.value = value;
  };
  const labels = {
    draft: "草稿",
    reviewed: "待确认",
    writing: "创建中",
    created: "已创建",
    closed: "已关闭",
    close_failed: "关闭待核对",
    uncertain: "待核对",
    failed: "未完成",
    skipped: "已跳过",
  };
  const mails = {
    queued: "邮件待发送",
    sending: "邮件发送中",
    sent: "邮件已发送",
    failed: "邮件发送失败",
    uncertain: "邮件回执待核对",
  };
  const roles = ["研发", "项目经理", "运维"];
  const roleInfo = [
    "功能开发 · 问题修复 · 需求沟通 · 其他工作",
    "项目推进 · 沟通协调 · 风险与问题 · 下一步安排",
    "运行巡检 · 事件处理 · 变更发布 · 待跟进事项",
  ];
  const activities = { 研发: "开发", 项目经理: "需求", 运维: "部署" };
  const sources = { input: "优先用当天填写", records: "本人平台工作记录", fixed: "固定文案" };
  const selected = (name) => root.querySelector('[name="dy-' + name + '"]:checked')?.value;
  const mark = (name, value) => all('[name="dy-' + name + '"]').forEach((e) => (e.checked = e.value === value));
  const get = (path) => api("/api/daily" + path);
  const send = (path, data, method = "POST") => api("/api/daily" + path, { method, body: JSON.stringify(data) });
  const put = (path, data) => send(path, data, "PUT");
  let data,
    entry,
    currentDay,
    projectKey,
    screen = "main";
  let records = [],
    prefsParents = {},
    prefProject,
    chat = [],
    returnTo = "main",
    dirty = false,
    autosave,
    savePromise;
  let changing = 0,
    busy = false,
    editing = false,
    calendarVersion = 0,
    watching = "";
  const popup = $("dialog");
  const locked = () =>
    !!entry?.job || ["created", "writing", "closed", "uncertain", "close_failed"].includes(entry?.state);
  const savedTemplate = (role, kind) => data.templates[role + "/" + kind];
  const notice = (message = "", bad = false) => {
    const box = $("notice");
    box.hidden = !message;
    box.textContent = message;
    box.dataset.error = bad;
    if (popup.open) $("dialog-error").textContent = message;
    else if (bad) {
      if (!data?.config.role) box.append(" ", button("重新加载", open));
      box.scrollIntoView({ block: "center" });
    }
  };
  function report(error) {
    notice(
      error.message?.includes("[object Object]")
        ? "请检查日期、工时、标题、栏目及输入长度。"
        : error.message || "操作未完成，请重试",
      true,
    );
  }
  async function work(fn) {
    if (busy) return;
    busy = true;
    notice();
    const panel = root.querySelector(".dy-wrap");
    panel.inert = true;
    const confirming = popup.open;
    if (confirming) $("yes").disabled = true;
    try {
      await fn();
    } catch (e) {
      report(e);
    } finally {
      busy = false;
      panel.inert = false;
      if (confirming && popup.open) $("yes").disabled = false;
    }
  }
  function show(name) {
    screen = name;
    for (const id of ["main", "prefs", "template"]) $(id).hidden = id !== name;
    $("templates").hidden = $("settings").hidden = name !== "main";
    notice();
    document.querySelector(".main-stage").scrollTop = 0;
    window.scrollTo(0, 0);
  }
  function modal(title, children, yes, callback, disabled = false) {
    $("dialog-title").textContent = title;
    $("dialog-body").replaceChildren(...children);
    $("dialog-error").textContent = "";
    $("yes").textContent = yes;
    $("yes").disabled = disabled;
    $("yes").onclick = () => work(callback);
    if (!popup.open) popup.showModal();
    popup.scrollTop = 0;
  }
  $("cancel").onclick = $("dismiss").onclick = () => {
    if (!busy) popup.close();
  };
  popup.oncancel = (e) => {
    if (busy) e.preventDefault();
  };
  function info(rows) {
    const box = text("div", "", "dy-info");
    for (const [label, value] of rows) {
      const item = text("div", "");
      item.append(text("small", label), document.createTextNode(String(value)));
      box.append(item);
    }
    return box;
  }
  function link(label, href) {
    const el = text("a", label);
    if (/^https?:\/\//i.test(href)) {
      el.href = href;
      el.target = "_blank";
      el.rel = "noopener noreferrer";
    }
    return el;
  }
  async function waitJob(id, label) {
    const start = Date.now();
    while (Date.now() - start < 245000) {
      const job = await get("/jobs/" + id);
      if (job.status === "completed") return job.result;
      if (job.status === "failed") throw Error(job.message || "处理失败");
      notice(job.status === "queued" ? "等待本机执行器…" : label);
      await new Promise((resolve) => setTimeout(resolve, 1250));
    }
    throw Error("任务仍在处理中，请稍后查看填报记录，勿重复提交。");
  }
  async function run(path, payload, label) {
    const job = await send(path, payload);
    const result = await waitJob(job.id, label);
    notice();
    return { ...result, jobId: job.id };
  }
  function top() {
    const c = data.config;
    $("mode").textContent = data.enabled ? "自动填报已开启 · " + c.time + " · 完成后邮件通知" : "手动填报";
    $("settings").title = data.enabled ? "修改或暂停定时计划" : "配置工作身份、父级和自动填报";
  }
  function defaults(role) {
    return {
      role,
      project_key: projectKey,
      kind: "任务",
      parents: {},
      time: "17:30",
      skip_weekends: true,
      skip_holidays: true,
      makeup: false,
      hours: 8,
      activity: activities[role],
      close_task: false,
    };
  }
  function chooseRole() {
    let chosen = "";
    const cards = text("div", "", "dy-pick");
    roles.forEach((role, i) => {
      const pick = button("", () => {
        if (busy) return;
        chosen = role;
        for (const b of cards.children) b.setAttribute("aria-pressed", String(b === pick));
        $("yes").disabled = false;
      });
      pick.setAttribute("aria-pressed", "false");
      pick.append(text("i", ""), text("b", role), text("small", roleInfo[i].replace(/^(.+? · .+?) · /, "$1\n")));
      cards.append(pick);
    });
    modal(
      "选择你的工作身份",
      [
        text("p", "根据身份整理工作内容，可在填报设置中修改。"),
        cards,
        text("small", "仅影响填报模板，不改变账号权限。"),
      ],
      "确认并开始填写",
      async () => {
        if (!chosen) return;
        const c = defaults(chosen);
        await put("/profile", { revision: data.revision, config: c });
        popup.close();
        await load(data.today, c.project_key);
      },
      true,
    );
  }
  function fillParent(id, n, title = "") {
    const input = $(id);
    input.value = n ? "#" + n + (title ? "  " + title : "") : "";
    input.dataset.id = n ? String(n) : "";
    $(id + "-choices").replaceChildren();
  }
  function parentId(id, required = false) {
    const el = $(id),
      v = el.value.trim(),
      n = Number(el.dataset.id || v.replace(/^#/, ""));
    if ((required || v) && (!Number.isInteger(n) || n < 1 || n > 2147483647))
      throw Error("请输入有效的父级编号，或点击查找后选择工作项。");
    return n || 0;
  }
  function parentDefaults(c = data.config) {
    const kind = selected("kind");
    $("close").checked = kind === "任务" && c.close_task;
    fillParent("parent", c.parents?.[projectKey]?.[kind]);
  }
  function fields() {
    const kind = selected("kind"),
      task = kind === "任务";
    all("[data-task]").forEach((el) => (el.hidden = !task));
    root.querySelector('label[for="dy-parent"]').textContent = task ? "父级用户情景" : "父级特性";
    $("check-label").hidden = task;
    const template = savedTemplate($("role").value, kind);
    $("use-label").hidden = !template;
    $("use").checked = !!template;
  }
  function documentView(doc) {
    const nodes = [];
    if (doc.title) nodes.push(text("h2", doc.title, "dy-doc-title"));
    for (const chunk of (doc.body || "").split(/\n\s*\n/).filter(Boolean)) {
      const paragraph = text("div", "", "dy-paragraph");
      const m = chunk.match(/^(?:(\d+)[、.]\s*)?([^\n：]{1,60})(?:：|\n)([\s\S]+)$/);
      if (m) {
        paragraph.append(
          text("b", (m[1] ? m[1].padStart(2, "0") + "　" : "") + m[2]),
          document.createTextNode(m[3]),
        );
      } else paragraph.textContent = chunk;
      nodes.push(paragraph);
    }
    if (doc.checks?.length) {
      const list = text("ol", "");
      list.append(...doc.checks.map((t) => text("li", t)));
      nodes.push(text("h3", "验收条件"), list);
    }
    return nodes;
  }
  const doc = () => ({
    title: $("title").value.trim(),
    body: $("body").value.trim(),
    checks:
      selected("kind") === "任务"
        ? []
        : $("checks")
            .value.split("\n")
            .map((x) => x.trim())
            .filter(Boolean),
  });
  function toggleEdit(value) {
    editing = value;
    $("editing").hidden = !value;
    $("document").hidden = value;
    $("edit").textContent = value ? "预览" : "编辑";
    const nodes = documentView(doc());
    $("document").replaceChildren(
      ...(nodes.length ? nodes : [text("p", "输入今天的工作后点击整理，或直接编辑标题和正文。")]),
    );
  }
  function display(value) {
    entry = value;
    const c = data.config;
    const o = entry?.options || c;
    currentDay = entry?.day || currentDay;
    projectKey = entry?.project_key || projectKey;
    $("project").value = projectKey;
    $("day").value = currentDay;
    $("role").value = o.role;
    mark("kind", o.kind);
    $("raw").value = entry?.raw || "";
    $("activity").value = o.activity;
    $("hours").value = o.hours;
    $("close").checked = o.close_task;
    fillParent("parent", entry ? o.parent : c.parents?.[projectKey]?.[o.kind], entry?.review?.parent?.title || "");
    fields();
    $("title").value = entry?.document?.title || "";
    $("body").value = entry?.document?.body || "";
    $("checks").value = entry?.document?.checks?.join("\n") || "";
    toggleEdit(false);
    dirty = false;
    $("saved").textContent = entry ? "✓ 已保存" : "";
    $("state").textContent = entry?.job ? "处理中" : labels[entry?.state] || "尚未填写";
    $("organize").textContent = entry?.document?.title ? "✧ 重新整理" : "✧ 整理工作内容";
    const sealed = locked();
    $("today-panel").dataset.final = String(!!entry?.item_id || entry?.state === "uncertain");
    $("actions").hidden = !!entry?.job || ["created", "closed"].includes(entry?.state);
    all("#dy-today-panel input,#dy-today-panel select,#dy-today-panel textarea,#dy-today-panel button").forEach(
      (e) => (e.disabled = sealed),
    );
    $("role").disabled = sealed;
    $("project").disabled = false;
    for (const id of ["save", "review", "edit", "organize"]) $(id).hidden = sealed;
    $("reconcile").hidden = entry?.state !== "uncertain" || !!entry.job;
    $("reclose").hidden = entry?.state !== "close_failed" || !!entry.job;
    $("reclose").disabled = $("reconcile").disabled = false;
    const receipt = $("receipt");
    receipt.replaceChildren();
    if (entry?.item_id) receipt.append(link("查看 TFS #" + entry.item_id + " ↗", entry.item_url));
    if (entry?.message) receipt.append(text("div", entry.message));
    if (entry?.mail) receipt.append(text("div", mails[entry.mail]));
    if (entry?.job && watching !== entry.job.id) {
      const id = entry.id,
        jobId = entry.job.id;
      watching = jobId;
      waitJob(jobId, "正在处理…")
        .then(() => notice(), report)
        .then(async () => {
          if (entry?.id === id && !dirty) display(await get("/entries/" + id));
        })
        .catch(report);
    }
  }
  async function load(day = "", project = "") {
    const params = new URLSearchParams();
    if (day) params.set("day", day);
    if (project) params.set("project_key", project);
    if (!data?.config.role) notice("正在加载每日填报…");
    const next = await get(day || project ? "?" + params : "");
    if (
      !Array.isArray(next?.projects) ||
      next.projects.some((p) => !p?.project_key) ||
      !next.config ||
      !next.templates ||
      !next.today ||
      !Number.isInteger(next.revision)
    )
      throw Error("填报信息不完整，请重新加载。");
    if (!next.projects.length) throw Error("还没有可用项目，请联系管理员。");
    data = next;
    top();
    currentDay = day || data.today;
    projectKey = project || data.config.project_key || data.projects[0].project_key;
    if (!data.projects.some((p) => p.project_key === projectKey)) projectKey = data.projects[0].project_key;
    const list = data.projects.map((p) => [p.project_key, p.name]);
    choices($("project"), list, projectKey);
    choices($("pref-project"), list, projectKey);
    $("day").max = data.today;
    $("month").value = currentDay.slice(0, 7);
    if (!data.config.role) {
      $("main").hidden = true;
      notice();
      if (root.classList.contains("active")) chooseRole();
      return;
    }
    show("main");
    display(data.entry);
    tab("today");
  }
  function snapshot() {
    return {
      day: currentDay,
      project_key: projectKey,
      revision: entry?.revision || 0,
      raw: $("raw").value,
      options: {
        role: $("role").value,
        kind: selected("kind"),
        hours: Number($("hours").value || 8),
        activity: $("activity").value.trim(),
        close_task: selected("kind") === "任务" && $("close").checked,
        parent: parentId("parent"),
      },
      document: doc(),
    };
  }
  async function save(force = false) {
    clearTimeout(autosave);
    if (savePromise) await savePromise;
    if (locked() || (!dirty && (!force || entry))) return;
    const n = changing;
    const body = snapshot();
    $("saved").textContent = "保存中…";
    savePromise = put("/entry", body);
    try {
      entry = await savePromise;
      dirty = changing !== n;
      $("saved").textContent = dirty ? "尚未保存" : "✓ 已保存";
      $("state").textContent = "草稿";
    } finally {
      savePromise = null;
    }
    if (dirty) await save();
  }
  function changed() {
    if (locked()) return;
    changing++;
    dirty = true;
    $("saved").textContent = "尚未保存";
    clearTimeout(autosave);
    autosave = setTimeout(() => save().catch(report), 1300);
  }
  $("today-panel").oninput = (e) => {
    if (!["dy-project", "dy-use", "dy-parent"].includes(e.target.id) && e.target.name !== "dy-kind") changed();
  };
  $("role").onchange = () => {
    $("activity").value = activities[$("role").value];
    fields();
    changed();
    if ($("title").value) notice("已保留原文和编辑稿。重新整理后才会使用本次身份模板。");
  };
  all("[name=dy-kind]").forEach(
    (el) =>
      (el.onchange = () => {
        parentDefaults();
        fields();
        changed();
        toggleEdit(editing);
        if ($("title").value) notice("工作项类型已更改，请重新整理并核对内容。");
      }),
  );
  function switchEntry(day, project) {
    return work(async () => {
      $("project").value = projectKey;
      $("day").value = currentDay;
      await save();
      await load(day, project);
    });
  }
  $("project").onchange = () => switchEntry(currentDay, $("project").value);
  $("day").onchange = () => switchEntry($("day").value || data.today, projectKey);
  $("today").onclick = () => switchEntry(data.today, projectKey);
  $("edit").onclick = () => {
    toggleEdit(!editing);
    if (editing) $("title").focus();
  };
  $("save").onclick = () =>
    work(async () => {
      await save(true);
      toggleEdit(false);
      notice("草稿已保存。");
    });
  async function action(kind, confirmed = false) {
    const id = entry.id;
    try {
      await run(
        "/entries/" + id + "/" + kind,
        { revision: entry.revision, confirmed, use_template: $("use").checked },
        "正在" +
          {
            organize: "整理内容",
            review: "核对 TFS",
            submit: "创建工作项",
            verify: "查找原单",
            close: "关闭原任务",
          }[kind] +
          "…",
      );
    } finally {
      display(await get("/entries/" + id));
    }
  }
  $("organize").onclick = () =>
    work(async () => {
      if (!$("use").checked && !$("raw").value.trim()) throw Error("请先填写今日工作内容。");
      if (
        ($("body").value || $("title").value) &&
        !confirm("重新整理会替换当前标题和正文，保留左侧原文。继续吗？")
      )
        return;
      await save(true);
      await action("organize");
      if (matchMedia("(max-width:970px)").matches) $("document").scrollIntoView({ block: "center" });
    });
  function reviewInfo(review, opts, day, email, project = projectKey) {
    return info([
      ["填报日期", day],
      ["创建身份", review.identity.name],
      ["工作身份", opts.role],
      ["工作项类型", opts.kind],
      ["所属项目", data.projects.find((p) => p.project_key === project)?.name || ""],
      ["区域", review.area],
      ["迭代", review.iteration],
      ...(opts.kind === "任务"
        ? [
            ["工时与活动", opts.hours + " 小时 · " + opts.activity],
            ["创建后", opts.close_task ? "关闭本次子任务" : "保留新建状态"],
          ]
        : []),
      ...(email ? [["通知邮箱", email]] : []),
      ["父级" + review.parent.type, "#" + review.parent.id + " " + review.parent.title],
    ]);
  }
  $("review").onclick = () =>
    work(async () => {
      await save(true);
      await action("review");
      const { review, options } = entry;
      modal(
        "确认创建" + options.kind,
        [
          reviewInfo(review, options, currentDay),
          ...documentView({ ...entry.document, title: review.title }),
          text("small", "只创建这一条工作项，父级状态保持不变。"),
        ],
        "确认创建 1 条" + options.kind,
        async () => {
          popup.close();
          await action("submit", true);
        },
      );
    });
  $("reconcile").onclick = () => work(() => action("verify"));
  $("reclose").onclick = () => work(() => action("close", true));
  function tab(name) {
    $("today-panel").hidden = name !== "today";
    $("history").hidden = name !== "history";
    $("day-tools").hidden = name !== "today";
    $("month").hidden = name !== "history";
    all("[data-dtab]").forEach((el) => el.setAttribute("aria-pressed", String(name === el.dataset.dtab)));
  }
  function showRecords() {
    const body = $("records");
    body.replaceChildren();
    const term = $("search").value.trim().toLowerCase();
    const header = text("div", "", "dy-record");
    for (const field of ["填报日期", "工作内容", "类型", "触发方式", "状态", "操作"])
      header.append(text("span", field));
    body.append(header);
    for (const r of records) {
      if (
        ($("filter-kind").value && $("filter-kind").value !== r.kind) ||
        ($("filter-state").value && $("filter-state").value !== r.state)
      )
        continue;
      if (term && ![r.title, r.project, r.role, "#" + (r.item_id || "")].join(" ").toLowerCase().includes(term))
        continue;
      const row = text("div", "", "dy-record");
      const subject = text("strong", r.title || "待整理");
      if (r.item_id) subject.append(link("#" + r.item_id + " ↗", r.item_url));
      if (r.project)
        subject.append(text("div", [r.project, r.role, mails[r.mail]].filter(Boolean).join(" · "), "dy-sub"));
      const current =
        r.state === "uncertain"
          ? "核对结果"
          : r.state === "close_failed"
            ? "重试关闭"
            : r.item_id
              ? "查看详情"
              : r.id
                ? "继续填写"
                : "手动补填";
      row.append(
        text("time", r.day),
        subject,
        text("span", r.kind || "—"),
        text("span", r.origin === "auto" ? "定时" : "手动"),
        text("span", labels[r.state] || r.state),
        button(current, () => switchEntry(r.day, r.project_key || data.config.project_key)),
      );
      body.append(row);
    }
    if (body.childElementCount === 1) body.append(text("p", "没有匹配的填报记录。", "dy-tip"));
  }
  async function historyList() {
    await save();
    records = (await get("/history?month=" + encodeURIComponent($("month").value))).records;
    tab("history");
    showRecords();
  }
  choices($("filter-state"), [["", "全部状态"], ...Object.entries(labels)]);
  $("search").oninput = $("filter-kind").onchange = $("filter-state").onchange = showRecords;
  $("month").onchange = () => work(historyList);
  all("[data-dtab]").forEach(
    (b) => (b.onclick = () => (b.dataset.dtab === "history" ? work(historyList) : tab("today"))),
  );
  $("backfill").onclick = () => {
    const day = text("input", "");
    day.type = "date";
    day.max = data.today;
    day.value = currentDay;
    day.setAttribute("aria-label", "补填日期");
    modal(
      "手动补填",
      [day, text("small", "迭代按选择的日期匹配，补填不会触发定时计划。")],
      "开始填写",
      async () => {
        if (!day.value || day.value > data.today) throw Error("请选择今天或之前的日期");
        popup.close();
        await load(day.value, projectKey);
      },
    );
  };
  function readParents() {
    prefsParents[prefProject] = { 任务: parentId("task-parent"), 用户情景: parentId("story-parent") };
  }
  function setParentProject(value) {
    prefProject = value;
    $("pref-project").value = value;
    fillParent("task-parent", prefsParents[value]?.["任务"]);
    fillParent("story-parent", prefsParents[value]?.["用户情景"]);
    const p = data.projects.find((p) => p.project_key === value);
    $("pat").lastChild.textContent = p?.personal ? "个人 TFS 令牌已配置" : "设置个人 TFS 令牌";
  }
  $("pref-project").onchange = () => {
    const v = $("pref-project").value;
    try {
      readParents();
      setParentProject(v);
    } catch (e) {
      $("pref-project").value = prefProject;
      report(e);
    }
  };
  for (const b of all("[data-find]")) {
    const id = b.dataset.find;
    $(id).oninput = () => {
      $(id).dataset.id = "";
      $(id + "-choices").replaceChildren();
      if (id === "parent") changed();
    };
    b.onclick = () =>
      work(async () => {
        const kind = id === "task-parent" ? "任务" : id === "story-parent" ? "用户情景" : selected("kind");
        const results = $(id + "-choices");
        results.replaceChildren();
        const r = await run(
          "/lookup",
          {
            kind,
            project_key: id === "parent" ? projectKey : prefProject,
            search: $(id).dataset.id || $(id).value.trim(),
          },
          "正在查询可选父级…",
        );
        if (r.activities?.length)
          choices(
            $("activities"),
            r.activities.map((v) => [v, v]),
          );
        for (const p of r.parents) {
          results.append(
            button("#" + p.id + "  " + p.title + " · " + p.state, () => {
              fillParent(id, p.id, p.title);
              if (id === "parent") changed();
              notice();
            }),
          );
        }
        if (!r.parents.length) notice("没有找到匹配的父级，请输入完整编号。");
      });
  }
  function prefConfig() {
    readParents();
    if (!$("time").value) throw Error("请选择触发时间");
    return {
      role: selected("pref-role"),
      kind: selected("pref-kind"),
      project_key: prefProject,
      parents: prefsParents,
      hours: Number($("pref-hours").value),
      activity: $("pref-activity").value.trim(),
      close_task: $("pref-close").checked,
      time: $("time").value,
      skip_weekends: $("weekends").checked,
      skip_holidays: $("holidays").checked,
      makeup: $("makeup").checked,
    };
  }
  async function calendar() {
    const token = ++calendarVersion;
    const schedule = await send("/calendar", prefConfig());
    if (token !== calendarVersion) return;
    $("calendar").replaceChildren();
    schedule.days.forEach(({ day, skip }) => {
      const daySlot = text("div", "");
      const weekday = "日一二三四五六"[new Date(day + "T12:00:00Z").getUTCDay()];
      daySlot.dataset.skip = String(!!skip);
      daySlot.append(
        text("span", day.slice(5).replace("-", "/") + " 周" + weekday),
        text("b", skip || $("time").value),
      );
      $("calendar").append(daySlot);
    });
    $("next").textContent = schedule.next
      ? "下次触发时间预览　" + schedule.next
      : "当前没有可用工作日，请检查节假日日历。";
  }
  function prefsStatus() {
    const role = selected("pref-role"),
      kind = selected("pref-kind");
    $("role-hint").textContent = "只影响填报模板，不影响账号权限。　" + roleInfo[roles.indexOf(role)];
    const template = savedTemplate(role, kind);
    $("enabled").textContent = data.enabled ? "已开启 · " + data.config.time : "未开启";
    $("pause").hidden = !data.enabled;
    $("pref-warning").textContent = data.enabled
      ? "保存有变更的设置后，需要重新确认自动计划。"
      : "保存设置不会自动创建工单。";
    $("format-status").textContent = template
      ? "已确认模板 · " + template.sections.map((s) => s.name).join(" / ")
      : "先确认「" + role + " · " + kind + "」的模板格式与各栏来源。";
    $("plan").disabled = !template;
    $("plan").title = template ? "核对后按时自动写入 TFS" : "需要先确认模板";
    $("task-settings").hidden = kind !== "任务";
    $("email").textContent =
      "结果邮件　" + (data.email || "个人邮箱未配置") + (data.mail_ready ? "" : "（邮件服务未配置）");
  }
  function settingsPage() {
    show("prefs");
    const c = data.config;
    mark("pref-role", c.role);
    mark("pref-kind", c.kind);
    prefsParents = JSON.parse(JSON.stringify(c.parents));
    setParentProject(data.projects.some((p) => p.project_key === c.project_key) ? c.project_key : projectKey);
    $("pref-hours").value = c.hours;
    $("pref-activity").value = c.activity;
    $("pref-close").checked = c.close_task;
    $("time").value = c.time;
    $("weekends").checked = c.skip_weekends;
    $("holidays").checked = c.skip_holidays;
    $("makeup").checked = c.makeup;
    prefsStatus();
    calendar().catch(report);
  }
  for (const name of ["time", "weekends", "holidays", "makeup"]) $(name).onchange = () => calendar().catch(report);
  all("[name=dy-pref-role]").forEach(
    (r) =>
      (r.onchange = () => {
        $("pref-activity").value = activities[r.value];
        prefsStatus();
      }),
  );
  all("[name=dy-pref-kind]").forEach((r) => (r.onchange = prefsStatus));
  function openPanel(render) {
    return work(async () => {
      if (!data?.config.role) {
        await load();
        if (!data.config.role) return;
      }
      await save();
      render();
    });
  }
  $("settings").onclick = () => openPanel(settingsPage);
  async function savePrefs() {
    const config = prefConfig();
    if (data.enabled && !confirm("保存变更会暂停原自动计划，需重新确认启用。是否继续？")) return false;
    Object.assign(data, await put("/profile", { revision: data.revision, config }));
    top();
    prefsStatus();
    return true;
  }
  $("store").onclick = () =>
    work(async () => {
      if (await savePrefs()) {
        await load(currentDay, data.config.project_key);
        notice("设置已保存。已有草稿保留原来的工作身份和父级。");
      }
    });
  $("pause").onclick = () =>
    work(async () => {
      Object.assign(data, await send("/pause", { revision: data.revision }));
      settingsPage();
      top();
      notice("自动填报已暂停。");
    });
  $("plan").onclick = () =>
    work(async () => {
      if (!(await savePrefs())) return;
      const c = data.config;
      const result = await run("/plan", { revision: data.revision }, "正在校验 TFS 身份、父级和迭代…");
      const days = [
        c.skip_weekends ? "跳过周末" : "包含周末",
        c.skip_holidays ? "跳过法定节假日" : "包含节假日",
        c.skip_weekends && c.makeup ? "调休补班日仍执行" : "",
      ].filter(Boolean);
      const panel = reviewInfo(result.review, c, data.today, result.email, c.project_key);
      modal(
        "确认自动填报计划",
        [
          text(
            "div",
            "每天 " +
              c.time +
              "（北京时间）自动创建 1 条" +
              c.kind +
              "，无需每天填写或确认。" +
              days.join("，") +
              "。\n执行后发送结果邮件。请停用重复的本地计划。",
            "dy-tip",
          ),
          panel,
          text("h3", "模板预览 · 动态内容在触发时填入"),
          ...documentView({ ...result.document, title: result.review.title }),
        ],
        "确认启用自动创建",
        async () => {
          Object.assign(
            data,
            await send("/enable", { revision: data.revision, plan_id: result.jobId, confirmed: true }),
          );
          popup.close();
          top();
          prefsStatus();
          notice("自动填报已开启，将从下一个触发时间开始执行。");
        },
      );
    });
  function section(s = { name: "", source: "input", text: "", acceptance: false }) {
    const box = text("div", "", "dy-section"),
      row = text("div", "", "dy-row");
    const title = text("input", "");
    title.type = "text";
    title.value = s.name;
    title.placeholder = "栏目名称";
    title.maxLength = 60;
    title.setAttribute("aria-label", "栏目名称");
    const source = text("select", "");
    choices(source, Object.entries(sources), s.source);
    source.setAttribute("aria-label", "数据来源");
    const value = text("textarea", "");
    value.rows = 2;
    value.maxLength = 1600;
    value.value = s.text || "";
    const info = text("small", "");
    source.onchange = () => {
      const fixed = source.value === "fixed";
      value.placeholder = fixed ? "请填写每次使用的固定内容" : "备用文案可选，留空时自动填报由 AI 编写";
      value.setAttribute("aria-label", fixed ? "固定文案" : "备用文案");
      info.textContent = fixed
        ? "按原文写入，可用日期等变量。"
        : source.value === "records"
          ? "使用本人当天在所选项目发起或完成的平台任务。"
          : "优先使用本项目当天保存的工作原文。自动填报可不填。";
    };
    source.onchange();
    const up = button("↑", () => {
      if (box.previousElementSibling) box.previousElementSibling.before(box);
    });
    up.title = "上移栏目";
    const remove = button("×", () => box.remove());
    remove.title = "删除栏目";
    row.append(title, source, up, remove);
    box.append(row, info, value);
    if ($("template-kind").value === "用户情景") {
      const label = text("label", "", "dy-check"),
        check = text("input", "");
      check.type = "checkbox";
      check.checked = !!s.acceptance;
      label.append(check, "写入独立验收条件");
      box.append(label);
    }
    $("sections").append(box);
  }
  function readTemplate() {
    const sections = all(".dy-section").map((box) => ({
      name: box.querySelector("input[type=text]").value.trim(),
      source: box.querySelector("select").value,
      text: box.querySelector("textarea").value.trim(),
      acceptance: !!box.querySelector("[type=checkbox]")?.checked,
    }));
    if (!$("format-title").value.trim() || !sections.length || sections.some((s) => !s.name))
      throw Error("请填写标题格式和栏目名称。");
    return {
      title: $("format-title").value.trim(),
      style: $("style").value,
      sections,
      instruction: $("tone").value.trim(),
    };
  }
  function fillTemplate(t) {
    $("format-title").value = t.title;
    $("style").value = t.style;
    $("tone").value = t.instruction || "";
    $("sections").replaceChildren();
    t.sections.forEach(section);
  }
  function switchTemplate(reset = false) {
    const role = $("template-role").value,
      kind = $("template-kind").value;
    chat = [];
    $("chat").replaceChildren();
    $("instruction").value = "";
    fillTemplate((!reset && savedTemplate(role, kind)) || data.defaults[role + "/" + kind]);
  }
  function templates(role, kind, from) {
    returnTo = from;
    show("template");
    $("template-role").value = role;
    $("template-kind").value = kind;
    switchTemplate();
  }
  $("templates").onclick = () => openPanel(() => templates($("role").value, selected("kind"), "main"));
  $("setup-template").onclick = () =>
    work(async () => {
      if (await savePrefs()) templates(selected("pref-role"), selected("pref-kind"), "prefs");
    });
  $("reset-format").onclick = () => switchTemplate(true);
  $("template-role").onchange = $("template-kind").onchange = () => switchTemplate();
  $("add-section").onclick = () => {
    if ($("sections").childElementCount >= 12) return notice("最多设置 12 个栏目。", true);
    section();
  };
  $("example").onclick = () => {
    $("instruction").value =
      $("template-kind").value === "任务"
        ? "按日期和项目命名。由 AI 根据本人当天的平台记录编写工作重点和下一步。没有记录时围绕父级工作项写跟进安排。采用数字分点。"
        : "由 AI 根据项目和父级主题编写需求背景、范围和验收条件，优先参考当天填写，验收条件单独列出。";
    $("instruction").focus();
  };
  $("parse").onclick = () =>
    work(async () => {
      const message = $("instruction").value.trim();
      if (!message) throw Error("请输入想要的模板格式或修改意见。");
      let template = null;
      try {
        template = readTemplate();
      } catch {}
      const role = $("template-role").value,
        kind = $("template-kind").value;
      const messages = [...chat, message].slice(-12);
      const result = await run(
        "/parse",
        { project_key: data.config.project_key, role, kind, messages, template },
        "AI 正在整理候选模板…",
      );
      chat = messages;
      fillTemplate(result.template);
      $("chat").append(text("div", message, "dy-me"), text("div", result.reply));
      $("chat").scrollTop = $("chat").scrollHeight;
      $("instruction").value = "";
      notice("候选模板已更新。可以继续对话修改，预览确认后才会保存。");
    });
  function leaveTemplate() {
    if (returnTo === "prefs") settingsPage();
    else {
      show("main");
      fields();
    }
  }
  $("template-preview").onclick = () =>
    work(async () => {
      const template = readTemplate(),
        role = $("template-role").value,
        kind = $("template-kind").value;
      const preview = await send("/template-preview", { template, role, kind });
      const mapping = info(
        template.sections.map((s) => [
          s.name,
          sources[s.source] + (s.source !== "fixed" && s.text ? " · 含备用文案" : ""),
        ]),
      );
      modal(
        "确认模板 · " + role + " · " + kind,
        [
          mapping,
          ...documentView(preview),
          text(
            "small",
            data.enabled
              ? "确认更换模板将暂停原计时计划，需重新确认启用。"
              : "本次只保存模板，不会创建工作项或开启自动填报。",
          ),
        ],
        "确认保存模板",
        async () => {
          Object.assign(
            data,
            await put("/template", { template, role, kind, revision: data.revision, confirmed: true }),
          );
          popup.close();
          top();
          leaveTemplate();
          notice("个人模板已保存。需要自动执行时，请在填报设置中预览并启用。");
        },
      );
    });
  all("[data-dback]").forEach(
    (b) =>
      (b.onclick = () => {
        if (screen === "template") leaveTemplate();
        else show("main");
      }),
  );
  function open() {
    if (!dirty && screen === "main" && !popup.open) return work(() => load(currentDay, projectKey));
  }
  window.DailyReports = { open };
  window.addEventListener("beforeunload", (event) => {
    if (dirty || savePromise) {
      event.preventDefault();
      event.returnValue = "";
    }
  });
  if (root.classList.contains("active")) open();
  else if (!document.body.dataset.phoneView && location.hash === "#daily") switchView("daily");
})();
