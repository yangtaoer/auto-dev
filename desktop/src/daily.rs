//! A window owns its draft, configuration and in-progress template conversation.
//! Only the existing daily APIs can advance an entry or authorize a TFS write.
use crate::{Desk, ReportData, ReportPrefs, ReportTemplate, view::*};
use reqwest::Method;
use serde_json::{Value as V, json};
use std::time::{Duration, Instant};

const ROLES: [&str; 3] = ["研发", "项目经理", "运维"];
const ACTIVITIES: [&str; 3] = ["开发", "需求", "部署"];
const STYLES: [&str; 4] = ["numbered", "blocks", "lines", "brackets"];
const STATES: [(&str, &str); 10] = [
    ("draft", "草稿"),
    ("reviewed", "待确认"),
    ("writing", "创建中"),
    ("created", "已创建"),
    ("closed", "已关闭"),
    ("close_failed", "关闭待核对"),
    ("uncertain", "待核对"),
    ("failed", "未完成"),
    ("skipped", "已跳过"),
    ("", "尚未填写"),
];
fn state(key: &str) -> &str {
    STATES.iter().find(|x| x.0 == key).map_or(key, |x| x.1)
}
fn mail(row: &V) -> String {
    match s(row, "mail").as_str() {
        "sent" => "邮件已发送",
        "failed" => "邮件发送失败",
        "uncertain" => "邮件待核对",
        "queued" => "邮件待发送",
        "sending" => "邮件发送中",
        _ => "",
    }
    .into()
}
fn role(row: &V) -> i32 {
    ROLES
        .iter()
        .position(|r| row["role"] == *r)
        .unwrap_or_default() as i32
}
fn kind(story: bool) -> &'static str {
    if story { "用户情景" } else { "任务" }
}
fn template_key(i: i32, story: bool) -> String {
    format!("{}/{}", ROLES[i as usize], kind(story))
}
fn number(input: &str) -> Result<i32, String> {
    if input.trim().is_empty() {
        return Ok(0);
    }
    input
        .trim()
        .parse::<i32>()
        .ok()
        .filter(|n| *n > 0)
        .ok_or_else(|| "请填写正整数父项编号，或通过「查找」选择父项。".into())
}
fn hours(input: &str) -> Result<f64, String> {
    input
        .trim()
        .parse::<f64>()
        .ok()
        .filter(|n| 0.0 < *n && *n <= 24.0)
        .ok_or_else(|| "工时应大于 0 且不超过 24 小时。".into())
}
fn id_text(id: &V) -> slint::SharedString {
    if id.as_i64().unwrap_or_default() > 0 {
        text(id).into()
    } else {
        Default::default()
    }
}
fn document(v: &V) -> String {
    let list = join(arr(v, "checks").iter().map(text), "\n");
    join(
        [
            s(v, "title"),
            s(v, "body"),
            if list.is_empty() {
                list
            } else {
                format!("验收条件\n{list}")
            },
        ],
        "\n\n",
    )
}
fn details(r: &V, c: &V) -> String {
    let p = &r["parent"];
    let mut info = format!(
        "创建身份    {}\n父级{}    #{}  {}\n区域    {}\n迭代    {}",
        s(&r["identity"], "name"),
        s(p, "type"),
        s(p, "id"),
        s(p, "title"),
        s(r, "area"),
        s(r, "iteration")
    );
    if c["kind"] == "任务" {
        info += &format!(
            "\n{} 小时  ·  {}  ·  创建后{}",
            s(c, "hours"),
            s(c, "activity"),
            if yes(c, "close_task") {
                "关闭"
            } else {
                "保持打开"
            }
        );
    }
    info
}
fn calendar(v: &V) -> String {
    let days = join(
        arr(v, "days").iter().map(|x| {
            format!(
                "{}     {}",
                s(x, "day"),
                if s(x, "skip").is_empty() {
                    "执行".into()
                } else {
                    s(x, "skip")
                }
            )
        }),
        "\n",
    );
    if days.is_empty() {
        return "点击「预览日历」查看执行日期。".into();
    }
    format!(
        "下次预计    {}\n\n{days}",
        if s(v, "next").is_empty() {
            "待核对".into()
        } else {
            s(v, "next")
        }
    )
}
fn route(day: &str, project: &str) -> String {
    if day.is_empty() && project.is_empty() {
        return "/api/daily".into();
    }
    query(
        "/api/daily",
        &[("day", day.to_owned()), ("project_key", project.to_owned())],
    )
}
fn open(day: String, project: String) -> Page {
    Page::new("每日填报", route(&day, &project), |_, _| {
        Panel::new("每日填报", "正在读取个人设置与日报…")
    })
}
pub fn today() -> Page {
    open(String::new(), String::new())
}
fn event(key: &'static str, data: V) -> Cmd {
    Cmd::Report(key, data)
}
fn persist(path: &str, body: V) -> Cmd {
    call(Method::PUT, format!("/api/daily/{path}"), body, |_| {
        event("reload", V::Null)
    })
}
fn history(month: String, kind_filter: String, state_filter: String) -> Page {
    Page::new(
        "填报历史",
        query("/api/daily/history", &[("month", month.clone())]),
        move |v, _| {
            let mut panel = Panel::new(
                "填报历史",
                line(
                    [
                        month.clone(),
                        kind_filter.clone(),
                        state(&state_filter).to_string(),
                    ]
                    .into_iter()
                    .filter(|s| s != "尚未填写"),
                ),
            );
            let mut states = choices(&[("", "全部状态")]);
            states.extend(choices(&STATES[..9]));
            panel.btn(
                "筛选记录",
                form(
                    "按月查询",
                    "可在列表中搜索标题、项目或 TFS 编号。",
                    "查询",
                    vec![
                        field("month", "查询月份", &month)
                            .kind("month")
                            .group("past"),
                        select(
                            "kind",
                            "类型",
                            choices(&[
                                ("", "全部类型"),
                                ("任务", "任务"),
                                ("用户情景", "用户情景"),
                            ]),
                            &kind_filter,
                        ),
                        select("state", "状态", states, &state_filter),
                    ],
                    |f| {
                        let month = f.required("month", "月份")?;
                        let first =
                            chrono::NaiveDate::parse_from_str(&format!("{month}-01"), "%Y-%m-%d")
                                .map_err(|_| "请按 YYYY-MM 填写月份")?;
                        if first.format("%Y-%m").to_string() != month {
                            return Err("请按 YYYY-MM 填写月份".into());
                        }
                        Ok(history(month, f.string("kind"), f.string("state")).go())
                    },
                ),
            );
            panel.btn("手动补填", date_form("", ""));
            panel.btn("今日填写", today().go());
            panel.empty = "没有匹配的记录，可以切换月份或手动补填。".into();
            for r in arr(v, "records") {
                if !kind_filter.is_empty() && r["kind"] != kind_filter
                    || !state_filter.is_empty() && r["state"] != state_filter
                {
                    continue;
                }
                let ticket = if r["item_id"].is_number() {
                    format!("#{}", s(r, "item_id"))
                } else {
                    String::new()
                };
                let desc = line([
                    s(r, "project"),
                    s(r, "kind"),
                    if r["origin"] == "auto" {
                        "自动".into()
                    } else {
                        "手动".into()
                    },
                    mail(r),
                    s(r, "message"),
                ]);
                panel.item(
                    row(line([s(r, "day"), ticket, s(r, "title")]), desc).badge(
                        state(&s(r, "state")),
                        match s(r, "state").as_str() {
                            "created" | "closed" => 1,
                            "failed" | "close_failed" => 2,
                            "uncertain" | "reviewed" => 3,
                            _ => 0,
                        },
                    ),
                    open(s(r, "day"), s(r, "project_key")).go(),
                );
            }
            panel
        },
    )
}
fn date_form(current: &str, project: &str) -> Cmd {
    let key = project.to_owned();
    form(
        "切换日期",
        "可补填以前的日期，不能提前填写。",
        "查看",
        vec![field("day", "补填日期", current).kind("date").group("past")],
        move |f| {
            let day = f.required("day", "日期")?;
            let parsed = chrono::NaiveDate::parse_from_str(&day, "%Y-%m-%d")
                .map_err(|_| "请按 YYYY-MM-DD 填写日期")?;
            if parsed.to_string() != day || parsed > crate::pickers::today() {
                return Err("请选择今天或以前的有效日期".into());
            }
            Ok(open(day, key.clone()).go())
        },
    )
}

#[derive(Default)]
pub struct State {
    data: V,
    path: String,
    project: String,
    parents: V,
    sections: Vec<V>,
    messages: Vec<String>,
    selected_template: String,
    job: String,
    purpose: String,
    next_poll: Option<Instant>,
    saved: i32,
    changed: i32,
    due: Option<Instant>,
}
impl State {
    fn projects(&self) -> &[V] {
        arr(&self.data, "projects")
    }
    fn project(&self, i: i32) -> String {
        self.projects()
            .get(i as usize)
            .map(|p| s(p, "project_key"))
            .unwrap_or_default()
    }
    fn index(&self, key: &str) -> i32 {
        self.projects()
            .iter()
            .position(|p| p["project_key"] == key)
            .unwrap_or_default() as i32
    }
    pub fn reset(ui: &Desk) {
        ui.set_daily(false);
        ui.set_report_watching(false);
        ui.set_report_edits(0);
        ui.set_draft(Default::default());
        ui.set_report_prefs(Default::default());
        ui.set_report_template(Default::default());
        ui.set_report_notice("".into());
        ui.set_report_projects(Default::default());
    }
    pub fn path(&self) -> &str {
        &self.path
    }
    pub fn unsaved(&self, ui: &Desk) -> bool {
        !self.path.is_empty() && ui.get_report_edits() != self.saved
    }
    pub fn keep(&self, ui: &Desk, path: &str) -> bool {
        self.path == path
            && (ui.get_report_edits() != self.saved
                || !self.job.is_empty()
                || ui.get_report_mode() != "today")
    }
    pub fn show(&mut self, ui: &Desk, path: &str, v: &V) {
        if self.data["revision"] != v["revision"] {
            self.selected_template.clear();
        }
        self.path = path.to_owned();
        self.data = v.clone();
        let args =
            url::form_urlencoded::parse(path.split_once('?').map_or("", |(_, q)| q).as_bytes())
                .collect::<std::collections::HashMap<_, _>>();
        let key = args.get("project_key").map_or("", |v| v.as_ref());
        let c = &v["config"];
        let project = if key.is_empty() {
            s(c, "project_key")
        } else {
            key.into()
        };
        self.project = if project.is_empty() {
            self.project(0)
        } else {
            project
        };
        let day = args
            .get("day")
            .map(|d| d.to_string())
            .filter(|d| !d.is_empty())
            .unwrap_or_else(|| s(v, "today"));
        ui.set_daily(true);
        ui.set_report_first(!c["role"].is_string());
        ui.set_report_enabled(yes(v, "enabled"));
        ui.set_report_plan(
            if yes(v, "enabled") {
                format!("自动填报 · {}", s(c, "time"))
            } else {
                "手动填报".into()
            }
            .into(),
        );
        ui.set_report_projects(strings(self.projects().iter().map(|p| s(p, "name"))));
        ui.set_report_notice(
            if self.projects().is_empty() {
                "没有可用项目，请联系管理员。"
            } else {
                ""
            }
            .into(),
        );
        self.stop(ui);
        self.display(ui, &v["entry"], &day);
        if ui.get_report_first() {
            self.settings(ui)
        } else {
            ui.set_report_mode("today".into());
        }
    }
    fn display(&mut self, ui: &Desk, e: &V, day: &str) {
        self.data["entry"] = e.clone();
        let c = &self.data["config"];
        let o = if e["options"].is_object() {
            &e["options"]
        } else {
            c
        };
        let i = role(o);
        let story = o["kind"] == "用户情景";
        let state_key = s(e, "state");
        let doc = &e["document"];
        let parent = if e["id"].is_string() {
            &o["parent"]
        } else {
            &c["parents"][&self.project][kind(story)]
        };
        let mut d = ReportData {
            day: day.into(),
            picked: day.into(),
            today: s(&self.data, "today").into(),
            project: self.index(&self.project),
            role: i,
            story,
            parent_id: id_text(parent),
            hours: if o["hours"].is_number() {
                s(o, "hours")
            } else {
                "8".into()
            }
            .into(),
            activity: if o["activity"].is_string() {
                s(o, "activity")
            } else {
                ACTIVITIES[i as usize].into()
            }
            .into(),
            close: yes(o, "close_task"),
            raw: s(e, "raw").into(),
            title: s(doc, "title").into(),
            body: s(doc, "body").into(),
            checks: join(arr(doc, "checks").iter().map(text), "\n").into(),
            state: state_key.clone().into(),
            status: state(&state_key).into(),
            locked: e["job"].is_object()
                || matches!(
                    state_key.as_str(),
                    "writing" | "uncertain" | "created" | "closed" | "close_failed"
                ),
            receipt: line([s(e, "message"), mail(e)]).into(),
            item: id_text(&e["item_id"]),
            custom: self.data["templates"][template_key(i, story)].is_object(),
            personal: false,
        };
        if e["job"].is_object() {
            d.status = "处理中".into();
            self.watch(ui, &e["job"], &s(&e["job"], "kind"));
        }
        ui.set_draft(d);
        self.saved = ui.get_report_edits();
        self.changed = self.saved;
        self.due = None;
    }
    fn settings(&mut self, ui: &Desk) {
        let v = &self.data;
        let c = &v["config"];
        self.parents = if c["parents"].is_object() {
            c["parents"].clone()
        } else {
            json!({})
        };
        let mut f = ReportPrefs {
            role: role(c),
            project: self.index(&s(c, "project_key")),
            story: c["kind"] == "用户情景",
            time: if c["time"].is_string() {
                s(c, "time")
            } else {
                "17:30".into()
            }
            .into(),
            hours: if c["hours"].is_number() {
                s(c, "hours")
            } else {
                "8".into()
            }
            .into(),
            activity: if c["activity"].is_string() {
                s(c, "activity")
            } else {
                "开发".into()
            }
            .into(),
            close: yes(c, "close_task"),
            weekends: c["skip_weekends"] != false,
            holidays: c["skip_holidays"] != false,
            makeup: yes(c, "makeup"),
            calendar: calendar(&v["schedule"]).into(),
            mail: line([
                if s(v, "email").is_empty() {
                    "未配置个人邮箱".into()
                } else {
                    format!("回执  {}", s(v, "email"))
                },
                if !yes(v, "mail_ready") {
                    "邮件服务未配置".into()
                } else {
                    String::new()
                },
                s(&v["run"], "reason"),
            ])
            .into(),
            ..Default::default()
        };
        self.defaults(&mut f);
        ui.set_report_prefs(f);
        ui.set_report_mode("prefs".into());
    }
    fn defaults(&self, f: &mut ReportPrefs) {
        let pair = &self.parents[self.project(f.project)];
        f.task_id = id_text(&pair["任务"]);
        f.story_id = id_text(&pair["用户情景"]);
        f.auth = match self.projects().get(f.project as usize) {
            Some(p) if yes(p, "simulation_mode") => "模拟项目",
            Some(p) if yes(p, "personal") => "已配置个人凭据",
            _ => "请核对个人凭据",
        }
        .into();
    }
    fn remember(&mut self, f: &ReportPrefs) -> Result<String, String> {
        let key = self.project(f.project);
        if key.is_empty() {
            return Err("请选择有效项目".into());
        }
        self.parents[&key] = json!({"任务":number(&f.task_id)?,"用户情景":number(&f.story_id)?});
        Ok(key)
    }
    fn config(&mut self, f: &ReportPrefs) -> Result<V, String> {
        let key = self.remember(f)?;
        Ok(
            json!({"role":ROLES[f.role as usize],"kind":kind(f.story),"project_key":key,"parents":self.parents,"hours":hours(&f.hours)?,"activity":f.activity.trim(),"close_task":f.close,"time":f.time.trim(),"skip_weekends":f.weekends,"skip_holidays":f.holidays,"makeup":f.makeup}),
        )
    }
    fn watch(&mut self, ui: &Desk, v: &V, purpose: &str) {
        self.job = s(v, "id");
        self.purpose = purpose.into();
        self.next_poll = Some(Instant::now() + Duration::from_millis(650));
        ui.set_report_watching(true);
        let note = match purpose {
            "review" => "正在核对 TFS 身份、父级与迭代",
            "organize" => "正在整理工作内容",
            "submit" => "正在创建工作项",
            "parse" => "正在调整个人模板",
            "plan" => "正在核对自动计划",
            "verify" | "close" => "正在核对原工作项",
            _ => "正在查询父级",
        };
        ui.set_report_notice(format!("{note}…").into());
    }
    fn stop(&mut self, ui: &Desk) {
        self.job.clear();
        self.next_poll = None;
        ui.set_report_watching(false);
    }
    fn poll(&mut self) -> Cmd {
        self.next_poll = Some(Instant::now() + Duration::from_secs(5));
        get(format!("/api/daily/jobs/{}", self.job), |v| {
            event("progress", v.clone())
        })
    }
    pub fn tick(&mut self, ui: &Desk, now: Instant) -> Option<Cmd> {
        if !self.job.is_empty() {
            return self
                .next_poll
                .is_some_and(|t| now >= t)
                .then(|| self.poll());
        }
        if ui.get_report_mode() != "today" || self.saved == ui.get_report_edits() {
            return None;
        }
        if self.changed != ui.get_report_edits() {
            self.changed = ui.get_report_edits();
            self.due = Some(now + Duration::from_millis(1350));
        }
        if self.due.is_some_and(|t| now >= t) {
            self.due = None;
            match self.save(ui, "save", 0) {
                Ok(cmd) => return Some(cmd),
                Err(error) => ui.set_report_notice(error.into()),
            }
        }
        None
    }
    fn save(&mut self, ui: &Desk, next: &'static str, n: i32) -> Result<Cmd, String> {
        let d = ui.get_draft();
        if d.locked {
            return Err("该记录已锁定，请核对处理结果。".into());
        }
        let checks: Vec<&str> = d
            .checks
            .lines()
            .map(str::trim)
            .filter(|s| d.story && !s.is_empty())
            .collect();
        let payload = json!({"day":d.day.as_str(),"project_key":self.project,"revision":self.data["entry"]["revision"].as_i64().unwrap_or(0),
            "raw":d.raw.as_str(),"options":{"role":ROLES[d.role as usize],"kind":kind(d.story),"parent":number(&d.parent_id)?,
            "hours":if d.story{8.0}else{hours(&d.hours)?},"activity":d.activity.trim(),"close_task":!d.story&&d.close},
            "document":{"title":d.title.trim(),"body":d.body.trim(),"checks":checks}});
        let seq = ui.get_report_edits();
        self.due = None;
        Ok(call(Method::PUT, "/api/daily/entry", payload, move |v| {
            event("saved", json!({"entry":v,"seq":seq,"next":next,"n":n}))
        }))
    }
    fn entry_call(&self, ui: &Desk, action: &'static str) -> Cmd {
        let e = &self.data["entry"];
        request(
            action,
            &format!("entries/{}/{action}", s(e, "id")),
            json!({"revision":e["revision"],"confirmed":matches!(action,"submit"|"close"),"use_template":ui.get_draft().personal}),
        )
    }
    fn set_format(&mut self, ui: &Desk, i: i32, story: bool, restore: bool) {
        let key = template_key(i, story);
        let saved = !restore && self.data["templates"][&key].is_object();
        let t = &self.data[if saved { "templates" } else { "defaults" }][&key];
        self.messages.clear();
        self.selected_template = key;
        let mut f = ReportTemplate {
            role: i,
            story,
            saved,
            ..Default::default()
        };
        self.sections = arr(t, "sections").to_vec();
        fill(&mut f, t, &self.sections);
        ui.set_report_template(f);
        ui.set_report_mode("format".into());
    }
    fn section(&self, story: bool, n: i32) -> Cmd {
        let section = self.sections.get(n as usize).unwrap_or(&V::Null);
        let mut inputs = vec![
            field("name", "栏目名称", s(section, "name")),
            select(
                "source",
                "内容来源",
                choices(&[
                    ("input", "优先用当天填写"),
                    ("records", "本人平台工作记录"),
                    ("fixed", "固定文案"),
                ]),
                &s(section, "source"),
            ),
            field(
                "text",
                "固定文案或备用文案（动态栏目可留空）",
                s(section, "text"),
            )
            .kind("body"),
        ];
        if story {
            inputs.push(check("checks", "作为验收条件", yes(section, "acceptance")));
        }
        form(
            if n < 0 {
                "添加栏目"
            } else {
                "编辑栏目"
            },
            "固定文案必填。自动填报时，动态栏目缺少原文和备用文案也会由 AI 编写。",
            "应用",
            inputs,
            move |a| {
                let content = if a.string("source") == "fixed" {
                    a.required("text", "固定文案")?
                } else {
                    a.string("text")
                };
                Ok(event(
                    "part",
                    json!({"n":n,"part":{"name":a.required("name","栏目名称")?,"source":a.string("source"),"text":content,"acceptance":a.on("checks")}}),
                ))
            },
        )
    }
    fn lookup(&self, ui: &Desk, which: &'static str) -> Cmd {
        let d = ui.get_draft();
        let f = ui.get_report_prefs();
        let (project, story, search) = match which {
            "task-parent" => (self.project(f.project), false, f.task_id),
            "story-parent" => (self.project(f.project), true, f.story_id),
            _ => (self.project.clone(), d.story, d.parent_id),
        };
        request(
            which,
            "lookup",
            json!({"project_key":project,"kind":kind(story),"search":search.trim()}),
        )
    }
    fn after_job(&mut self, ui: &Desk, job: &V) -> Result<Cmd, String> {
        if job["id"] != self.job {
            return Ok(Cmd::None);
        }
        if matches!(
            job["status"].as_str(),
            Some("queued" | "running" | "writing")
        ) {
            self.next_poll = Some(Instant::now() + Duration::from_millis(1250));
            return Ok(Cmd::None);
        }
        let which = self.purpose.clone();
        self.stop(ui);
        let done = job["status"] == "completed";
        ui.set_report_notice(if done {
            "".into()
        } else {
            s(job, "message").into()
        });
        if job["entry_id"].is_string() {
            let review = done && which == "review";
            return Ok(get(
                format!("/api/daily/entries/{}", s(job, "entry_id")),
                move |r| event(if review { "reviewed" } else { "entry" }, r.clone()),
            ));
        }
        if !done {
            return Ok(Cmd::None);
        }
        let r = &job["result"];
        Ok(match which.as_str() {
            "parse" => {
                let mut f = ui.get_report_template();
                let prompt = self.messages.last().cloned().unwrap_or_default();
                if prompt == f.request.trim() {
                    f.request = "".into();
                }
                f.discussion = format!(
                    "你  ·  {prompt}\n\n助手  ·  {}\n\n{}",
                    s(r, "reply"),
                    f.discussion
                )
                .chars()
                .take(20000)
                .collect::<String>()
                .into();
                self.sections = arr(&r["template"], "sections").to_vec();
                fill(&mut f, &r["template"], &self.sections);
                f.saved = false;
                ui.set_report_template(f);
                Cmd::None
            }
            "plan" => {
                let c = &self.data["config"];
                let info = format!(
                    "北京时间 {}  ·  {}  ·  {}\n{}\n{}\n结果邮箱  {}\n\n{}",
                    s(c, "time"),
                    s(c, "project_key"),
                    s(c, "kind"),
                    calendar(&self.data["schedule"]),
                    details(&r["review"], c),
                    s(r, "email"),
                    document(&r["document"])
                );
                let data =
                    json!({"revision":self.data["revision"],"plan_id":job["id"],"confirmed":true});
                form(
                    "启用定时填报",
                    "AI 按模板编写日报，定时创建 TFS 工作项并发邮件，无需每天填写或确认。",
                    "确认启用",
                    vec![field("info", "自动计划", info).kind("read")],
                    move |_| {
                        Ok(post("/api/daily/enable", data.clone(), |_| {
                            event("reload", V::Null)
                        }))
                    },
                )
            }
            _ => {
                let list: Choices = arr(r, "parents")
                    .iter()
                    .map(|p| {
                        (
                            s(p, "id"),
                            format!("#{}  {} · {}", s(p, "id"), s(p, "title"), s(p, "state")),
                        )
                    })
                    .collect();
                if list.is_empty() {
                    return Err("未匹配到父级，请尝试完整编号或其他标题。".into());
                }
                let mut fields = vec![select("id", "匹配的父级", list, "")];
                let mut activities = choices(&[("", "保留当前活动")]);
                activities.extend(arr(r, "activities").iter().map(|a| (text(a), text(a))));
                if activities.len() > 1 {
                    fields.push(select("activity", "TFS 活动", activities, ""));
                }
                form(
                    "选择父级",
                    "请核对项目、编号与状态。",
                    "使用所选父级",
                    fields,
                    move |a| {
                        Ok(event(
                            "chosen",
                            json!({"which":which,"id":a.required("id","父级")?,"activity":a.string("activity")}),
                        ))
                    },
                )
            }
        })
    }
    pub fn receive(&mut self, ui: &Desk, key: &'static str, r: &V) -> Result<Cmd, String> {
        match key {
            "reload" => {
                self.selected_template.clear();
                ui.set_report_mode("today".into());
                return Ok(Cmd::Refresh("已更新个人填报配置".into()));
            }
            "saved" => {
                self.data["entry"] = r["entry"].clone();
                self.saved = r["seq"].as_i64().unwrap_or_default() as i32;
                if self.saved != ui.get_report_edits() {
                    if r["next"] == "save" {
                        return Ok(Cmd::None);
                    }
                    return Err("内容已变化，请核对最新草稿。".into());
                }
                let mut d = ui.get_draft();
                d.status = "已保存".into();
                d.receipt = "".into();
                d.state = "draft".into();
                ui.set_draft(d);
                if r["next"] != "save" {
                    return self.act(ui, &s(r, "next"), r["n"].as_i64().unwrap_or(0) as i32);
                }
            }
            "queued" => self.watch(ui, &r["job"], &s(r, "purpose")),
            "progress" => return self.after_job(ui, r),
            "entry" | "reviewed" => {
                self.display(ui, r, &s(r, "day"));
                if key == "reviewed" && r["state"] == "reviewed" {
                    let o = &r["options"];
                    let review = &r["review"];
                    let mut doc = r["document"].clone();
                    doc["title"] = review["title"].clone();
                    let info = format!(
                        "{}  ·  {}  ·  {}  ·  {}\n{}\n\n{}",
                        s(r, "day"),
                        s(r, "project_key"),
                        s(o, "role"),
                        s(o, "kind"),
                        details(review, o),
                        document(&doc)
                    );
                    let next = self.entry_call(ui, "submit");
                    return Ok(form(
                        "确认写入 TFS",
                        "只创建本次核对的 1 条工作项，父级状态保持不变。",
                        "确认创建",
                        vec![field("info", "请核对后再提交", info).kind("read")],
                        move |_| Ok(next.clone()),
                    ));
                }
            }
            "calendar" => {
                let mut f = ui.get_report_prefs();
                f.calendar = calendar(r).into();
                ui.set_report_prefs(f);
            }
            "chosen" => {
                let activity = s(r, "activity");
                if r["which"] == "parent" {
                    let mut d = ui.get_draft();
                    d.parent_id = s(r, "id").into();
                    if !activity.is_empty() {
                        d.activity = activity.into();
                    }
                    ui.set_draft(d);
                    ui.set_report_edits(ui.get_report_edits() + 1);
                } else {
                    let mut f = ui.get_report_prefs();
                    if r["which"] == "task-parent" {
                        f.task_id = s(r, "id").into();
                    } else {
                        f.story_id = s(r, "id").into();
                    }
                    if !activity.is_empty() {
                        f.activity = activity.into();
                    }
                    ui.set_report_prefs(f);
                }
            }
            "part" => {
                let n = r["n"].as_i64().unwrap_or(-1);
                if n < 0 {
                    self.sections.push(r["part"].clone());
                } else if let Some(part) = self.sections.get_mut(n as usize) {
                    *part = r["part"].clone();
                }
                self.paint_parts(ui);
            }
            "restore" => {
                let f = ui.get_report_template();
                self.set_format(ui, f.role, f.story, true);
            }
            _ => {}
        }
        Ok(Cmd::None)
    }
    fn paint_parts(&self, ui: &Desk) {
        let mut f = ui.get_report_template();
        f.sections = sections(&self.sections);
        f.saved = false;
        ui.set_report_template(f);
    }
    pub fn act(&mut self, ui: &Desk, action: &str, n: i32) -> Result<Cmd, String> {
        if !self.job.is_empty() {
            return Ok(match action {
                "poll" => self.poll(),
                "stop" => {
                    self.stop(ui);
                    ui.set_report_notice("停止等待不会取消服务端任务。刷新可重新核对结果。".into());
                    Cmd::None
                }
                _ => Cmd::None,
            });
        }
        ui.set_report_notice("".into());
        let mut d = ui.get_draft();
        let mut f = ui.get_report_prefs();
        let mut t = ui.get_report_template();
        let changed = self.saved != ui.get_report_edits();
        let save_before = match action {
            "history" => "history",
            "project" => "project",
            "date" => "date",
            "now" => "now",
            "format" => "format",
            "prefs" => "prefs",
            "organize" => "organize",
            "review" => "review",
            "plan" => "plan",
            _ => "",
        };
        if action == "review"
            && (d.title.trim().is_empty()
                || d.body.trim().is_empty()
                || d.story && d.checks.trim().is_empty())
        {
            return Err("请先补全标题、正文和用户情景的验收条件。".into());
        }
        if action == "organize" && d.personal && !d.custom {
            return Err("请先确认个人模板。".into());
        }
        if !save_before.is_empty()
            && (changed
                || matches!(action, "organize" | "review") && !self.data["entry"].is_object())
        {
            return self.save(ui, save_before, n);
        }
        let revision = json!({"revision":self.data["revision"]});
        let result = match action {
            "save" => return self.save(ui, "save", n),
            "organize" => self.entry_call(ui, "organize"),
            "review" => self.entry_call(ui, "review"),
            "verify" => self.entry_call(ui, "verify"),
            "close" => confirm(
                "重试关闭",
                "仅尝试关闭已创建的原任务，不会重新创建。",
                "确认关闭",
                self.entry_call(ui, "close"),
            ),
            "item" => Cmd::Website(s(&self.data["entry"], "item_url")),
            "type" | "kind" => {
                if action == "type" {
                    d.parent_id =
                        id_text(&self.data["config"]["parents"][&self.project][kind(d.story)]);
                }
                d.custom = self.data["templates"][template_key(d.role, d.story)].is_object();
                d.personal = false;
                ui.set_draft(d);
                Cmd::None
            }
            "project" => open(d.day.into(), self.project(n)).go(),
            "now" => open(s(&self.data, "today"), self.project.clone()).go(),
            "date" => open(d.picked.into(), self.project.clone()).go(),
            "history" => history(
                d.day.chars().take(7).collect(),
                String::new(),
                String::new(),
            )
            .go(),
            "today" => {
                ui.set_report_mode("today".into());
                Cmd::None
            }
            "prefs" => {
                if ui.get_report_mode() != "prefs" {
                    self.settings(ui);
                }
                Cmd::None
            }
            "pat" => crate::admin::pat().go(),
            "pref-project" => {
                self.remember(&f)?;
                f.project = n;
                self.defaults(&mut f);
                ui.set_report_prefs(f);
                Cmd::None
            }
            "parent" => self.lookup(ui, "parent"),
            "task-parent" => self.lookup(ui, "task-parent"),
            "story-parent" => self.lookup(ui, "story-parent"),
            "profile" => persist(
                "profile",
                json!({"config":self.config(&f)?,"revision":revision["revision"]}),
            ),
            "calendar" => post("/api/daily/calendar", self.config(&f)?, |v| {
                event("calendar", v.clone())
            }),
            "plan" => {
                let config = self.config(&f)?;
                let mut old = self.data["config"].clone();
                let key = s(&config, "project_key");
                if !old["parents"][&key].is_object() {
                    old["parents"][&key] = json!({"任务":0,"用户情景":0});
                }
                if config != old {
                    return Err("请先保存设置，再核对自动计划。".into());
                }
                if !self.data["templates"][template_key(f.role, f.story)].is_object() {
                    return Err("请先在「我的模板」里确认当前身份和类型对应的模板。".into());
                }
                request("plan", "plan", revision)
            }
            "pause" => confirm(
                "暂停自动填报",
                "仅暂停当前账号的自动计划。",
                "确认暂停",
                post("/api/daily/pause", revision, |_| event("reload", V::Null)),
            ),
            "format" => {
                let (i, story) = if ui.get_report_mode() == "prefs" {
                    (f.role, f.story)
                } else {
                    (d.role, d.story)
                };
                if self.selected_template != template_key(i, story) {
                    self.set_format(ui, i, story, false);
                }
                ui.set_report_mode("format".into());
                Cmd::None
            }
            "template-role" => {
                self.set_format(ui, n, t.story, false);
                Cmd::None
            }
            "template-kind" => {
                self.set_format(ui, t.role, n == 1, false);
                Cmd::None
            }
            "default" => confirm(
                "恢复默认格式",
                "本次未保存的修改和对话会被清除，已保存的模板不受影响。",
                "恢复",
                event("restore", V::Null),
            ),
            "clear" => {
                self.messages.clear();
                t.discussion = "".into();
                t.request = "".into();
                ui.set_report_template(t);
                Cmd::None
            }
            "section" => self.section(t.story, n),
            "up" | "delete" => {
                let i = n as usize;
                if i < self.sections.len() {
                    if action == "up" && i > 0 {
                        self.sections.swap(i, i - 1);
                    }
                    if action == "delete" && self.sections.len() > 1 {
                        self.sections.remove(i);
                    }
                    self.paint_parts(ui);
                }
                Cmd::None
            }
            "parse" | "preview" => {
                let mut payload = json!({"role":ROLES[t.role as usize],"kind":kind(t.story),"template":{"title":t.title.trim(),
                    "instruction":t.instruction.trim(),"style":STYLES[t.style as usize],"sections":self.sections}});
                if action == "parse" {
                    if t.request.trim().is_empty() || t.request.chars().count() > 4000 {
                        return Err("每次请输入 1 至 4000 字的调整要求。".into());
                    }
                    if self.messages.last().is_none_or(|m| m != t.request.trim()) {
                        self.messages.push(t.request.trim().to_owned());
                    }
                    if self.messages.len() > 12 {
                        self.messages.remove(0);
                    }
                    payload["messages"] = json!(self.messages);
                    payload["project_key"] = self.project.clone().into();
                    request("parse", "parse", payload)
                } else {
                    post("/api/daily/template-preview", payload.clone(), move |v| {
                        let mut body = payload.clone();
                        body["revision"] = revision["revision"].clone();
                        body["confirmed"] = true.into();
                        form(
                            "确认模板",
                            "这是示例，保存后需要重新核对自动计划。",
                            "确认保存",
                            vec![field("preview", "示例", document(v)).kind("read")],
                            move |_| Ok(persist("template", body.clone())),
                        )
                    })
                }
            }
            _ => Cmd::None,
        };
        Ok(result)
    }
}
fn request(purpose: &'static str, path: &str, body: V) -> Cmd {
    post(format!("/api/daily/{path}"), body, move |v| {
        event("queued", json!({"job":v,"purpose":purpose}))
    })
}
fn sections(parts: &[V]) -> slint::ModelRc<slint::SharedString> {
    strings(parts.iter().enumerate().map(|(n, x)| {
        let src = match s(x, "source").as_str() {
            "records" => "平台",
            "fixed" => "固定",
            _ => "填写优先",
        };
        format!(
            "{}  {} · {}{}",
            n + 1,
            s(x, "name"),
            src,
            if yes(x, "acceptance") {
                " / 验收"
            } else {
                ""
            }
        )
    }))
}
fn fill(t: &mut ReportTemplate, v: &V, parts: &[V]) {
    t.title = s(v, "title").into();
    t.instruction = s(v, "instruction").into();
    t.style = STYLES
        .iter()
        .position(|k| v["style"] == *k)
        .unwrap_or_default() as i32;
    t.sections = sections(parts);
}
