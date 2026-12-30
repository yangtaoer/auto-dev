//! Native screen models. Only Rust can choose the API routes and actions attached to controls.
use crate::{FieldData, RowData, Stat, storage::Session};
use reqwest::Method;
use serde_json::{Value as V, json};
use slint::{ModelRc, SharedString, VecModel};
use std::{collections::HashMap, rc::Rc};
use uuid::Uuid;

pub const HOME: &str = "/api/dashboard?compact=1";
pub fn model<T: Clone + 'static>(v: Vec<T>) -> ModelRc<T> {
    Rc::new(VecModel::from(v)).into()
}
pub fn strings(values: impl Iterator<Item = String>) -> ModelRc<SharedString> {
    model(values.map(Into::into).collect())
}
pub fn new_id() -> String {
    Uuid::new_v4().to_string()
}
pub fn arr<'a>(v: &'a V, k: &str) -> &'a [V] {
    v[k].as_array().map(Vec::as_slice).unwrap_or_default()
}
pub fn text(v: &V) -> String {
    match v {
        V::String(s) => s.clone(),
        V::Number(n) => n.to_string(),
        V::Bool(true) => "是".into(),
        V::Bool(false) => "否".into(),
        V::Array(a) => join(a.iter().map(text), "、"),
        _ => String::new(),
    }
}
pub fn s(v: &V, k: &str) -> String {
    text(&v[k])
}
pub fn first(v: &V, keys: &[&str]) -> String {
    keys.iter()
        .map(|k| s(v, k))
        .find(|v| !v.trim().is_empty())
        .unwrap_or_default()
}
pub fn yes(v: &V, k: &str) -> bool {
    v[k] == true || v[k] == 1
}
pub fn join<I: IntoIterator<Item = String>>(v: I, sep: &str) -> String {
    v.into_iter()
        .filter(|s| !s.trim().is_empty())
        .collect::<Vec<_>>()
        .join(sep)
}
pub fn line(v: impl IntoIterator<Item = String>) -> String {
    join(v, "   ·   ")
}
pub fn when(v: &V) -> String {
    let raw = first(v, &["updated_at", "created_at", "at", "timestamp"]);
    if let Ok(t) = chrono::DateTime::parse_from_rfc3339(&raw) {
        return t
            .with_timezone(&chrono::Local)
            .format("%Y-%m-%d %H:%M")
            .to_string();
    }
    raw.chars().take(16).collect::<String>().replace('T', " ")
}
pub fn query(path: &str, pairs: &[(&str, String)]) -> String {
    let q = url::form_urlencoded::Serializer::new(String::new())
        .extend_pairs(
            pairs
                .iter()
                .filter(|(_, v)| !v.is_empty())
                .map(|(k, v)| (*k, v.as_str())),
        )
        .finish();
    if q.is_empty() {
        path.into()
    } else {
        format!("{path}?{q}")
    }
}
pub fn status(key: &str) -> (&str, i32) {
    match key {
        "delivered" | "completed" | "passed" | "succeeded" | "done" => ("已完成", 1),
        "failed" | "error" => ("失败", 2),
        "cancelled" => ("已取消", 2),
        "rejected" => ("已驳回", 2),
        "waiting_input" => ("待补充", 3),
        "waiting_merge" => ("待合并", 3),
        "waiting_runner" => ("等待执行器", 3),
        "waiting_approval" => ("待确认", 3),
        "waiting_retry" => ("待重试", 3),
        "waiting_release" => ("等待发版", 3),
        "waiting_analysis_sync" | "waiting_stage_recovery" => ("待恢复", 3),
        "queued" | "pending" => ("排队中", 0),
        "developing" => ("研发中", 0),
        "validating" => ("校验中", 0),
        "submitting" => ("提交中", 0),
        "building" => ("构建中", 0),
        "releasing" => ("发版中", 0),
        "capturing" => ("采集中", 0),
        "delivering" => ("交付中", 0),
        "routing" => ("识别中", 0),
        "running" | "claimed" | "joint_running" => ("执行中", 0),
        "stopped" => ("已停止", 3),
        "verified" => ("已验证", 1),
        "candidate" => ("候选", 3),
        "deprecated" => ("已停用", 2),
        "unverified" => ("待验证", 3),
        "skipped" => ("已跳过", 3),
        "draft" => ("草稿", 0),
        "not_started" => ("未开始", 0),
        "reviewed" => ("已核对", 1),
        "unsubmitted" => ("未提交", 0),
        "submitted" => ("已提交", 1),
        "closed" => ("已关闭", 1),
        "close_failed" => ("关闭失败", 2),
        "uncertain" => ("待核对", 3),
        "design_review" => ("待确认设计", 3),
        "production_review" => ("待发布", 3),
        "published" => ("已发布", 1),
        "local_package" => ("本地打包", 0),
        "product_manual_review" => ("产品人工审核", 0),
        "ready" => ("就绪", 1),
        _ => (key, 0),
    }
}

type Renderer = Rc<dyn Fn(&V, &Session) -> Panel>;
#[derive(Clone)]
pub struct Page {
    pub name: String,
    pub path: String,
    pub draw: Renderer,
    pub interval: u64,
}
impl Page {
    pub fn new(
        name: impl Into<String>,
        path: impl Into<String>,
        draw: impl Fn(&V, &Session) -> Panel + 'static,
    ) -> Self {
        Self {
            name: name.into(),
            path: path.into(),
            draw: Rc::new(draw),
            interval: 0,
        }
    }
    pub fn auto(mut self, seconds: u64) -> Self {
        self.interval = seconds;
        self
    }
    pub fn go(self) -> Cmd {
        Cmd::Page(self)
    }
}

#[derive(Clone, Copy, Default, PartialEq, Eq)]
pub enum Layout {
    #[default]
    List,
    Dashboard,
    Ledger,
    Detail,
}
pub struct Panel {
    pub layout: Layout,
    pub task: crate::TaskData,
    pub tab: &'static str,
    pub status: String,
    pub tone: i32,
    pub title: String,
    pub subtitle: String,
    pub empty: String,
    pub stats: Vec<Stat>,
    pub days: Vec<crate::Volume>,
    pub buttons: Vec<(String, Cmd)>,
    pub items: Vec<(RowData, Cmd)>,
}
impl Panel {
    pub fn new(title: impl Into<String>, subtitle: impl Into<String>) -> Self {
        Self {
            layout: Layout::List,
            task: Default::default(),
            tab: "",
            status: String::new(),
            tone: 0,
            title: title.into(),
            subtitle: subtitle.into(),
            empty: "暂无内容".into(),
            stats: vec![],
            days: vec![],
            buttons: vec![],
            items: vec![],
        }
    }
    pub fn metric(&mut self, label: &str, value: impl ToString, tone: i32) {
        self.stats.push(Stat {
            label: label.into(),
            value: value.to_string().into(),
            tone,
        });
    }
    pub fn btn(&mut self, label: &str, cmd: Cmd) {
        self.buttons.push((label.into(), cmd))
    }
    pub fn item(&mut self, mut row: RowData, cmd: Cmd) {
        row.tab = self.tab.into();
        row.clickable = !matches!(cmd, Cmd::None);
        self.items.push((row, cmd))
    }
    pub fn section(&mut self, title: impl Into<String>) {
        let mut header = row(title, "");
        header.kind = "section".into();
        self.item(header, Cmd::None)
    }
    pub fn message(&mut self, outgoing: bool, title: impl Into<String>, body: impl Into<String>) {
        let index = self.items.len();
        self.block(title, body);
        if let Some((row, _)) = self.items.get_mut(index) {
            row.kind = if outgoing { "question" } else { "reply" }.into();
        }
    }
    pub fn block(&mut self, title: impl Into<String>, body: impl Into<String>) {
        let body = body.into();
        if body.trim().is_empty() {
            return;
        }
        let title = title.into();
        let mut r = row(title.clone(), body.chars().take(850).collect::<String>());
        r.kind =
            if title.chars().count() <= 12 && body.chars().count() <= 62 && !body.contains('\n') {
                "fact"
            } else {
                "text"
            }
            .into();
        self.item(r, read(&title, body))
    }
    pub fn show(&mut self, v: &V, keys: &[(&str, &str)]) {
        for (k, label) in keys {
            self.block(*label, s(v, k));
        }
    }
}
pub fn row(title: impl Into<String>, sub: impl Into<String>) -> RowData {
    RowData {
        title: title.into().into(),
        sub: sub.into().into(),
        progress: -1,
        ..Default::default()
    }
}
pub trait Row {
    fn badge(self, label: impl Into<String>, tone: i32) -> Self;
    fn status(self, key: &str) -> Self;
    fn stamp(self, stamp: impl Into<String>) -> Self;
    fn note(self, note: impl Into<String>) -> Self;
}
impl Row for RowData {
    fn badge(mut self, label: impl Into<String>, tone: i32) -> Self {
        self.badge = label.into().into();
        self.tone = tone;
        self
    }
    fn status(self, key: &str) -> Self {
        let (name, tone) = status(key);
        self.badge(name, tone)
    }
    fn stamp(mut self, stamp: impl Into<String>) -> Self {
        self.stamp = stamp.into().into();
        self
    }
    fn note(mut self, note: impl Into<String>) -> Self {
        self.note = note.into().into();
        self
    }
}

pub type Choices = Vec<(String, String)>;
pub fn choices(pairs: &[(&str, &str)]) -> Choices {
    pairs
        .iter()
        .map(|(a, b)| (a.to_string(), b.to_string()))
        .collect()
}
pub fn get_catalog(action: impl Fn(&V) -> Cmd + 'static) -> Cmd {
    get("/api/projects", action)
}
pub fn project_choices(projects: &V, key: &str, current: &str) -> Choices {
    let mut list = choices(&[("", "全部项目")]);
    list.extend(options(arr(projects, "projects"), key, "name"));
    if !current.is_empty() && !list.iter().any(|(k, _)| k == current) {
        list.push((current.to_owned(), format!("原项目 {current}")));
    }
    list
}
pub fn options(items: &[V], k: &str, label: &str) -> Choices {
    items.iter().map(|v| (s(v, k), s(v, label))).collect()
}
#[derive(Clone)]
pub struct Input {
    pub key: String,
    pub data: FieldData,
    pub values: Vec<String>,
}
pub fn field(key: &str, label: impl Into<String>, initial: impl Into<String>) -> Input {
    Input {
        key: key.into(),
        data: FieldData {
            label: label.into().into(),
            value: initial.into().into(),
            kind: "text".into(),
            ..Default::default()
        },
        values: vec![],
    }
}
impl Input {
    pub fn group(mut self, group: &str) -> Self {
        self.data.group = group.into();
        self
    }
    pub fn kind(mut self, k: &str) -> Self {
        self.data.kind = k.into();
        self
    }
    pub fn hint(mut self, h: &str) -> Self {
        self.data.hint = h.into();
        self
    }
}
pub fn check(key: &str, label: impl Into<String>, initial: bool) -> Input {
    let mut i = field(key, label, "").kind("bool");
    i.data.checked = initial;
    i
}
pub fn select(key: &str, label: &str, list: Choices, initial: &str) -> Input {
    let mut i = field(key, label, "").kind("choice");
    i.data.choice = list
        .iter()
        .position(|(v, _)| v == initial)
        .unwrap_or_default() as i32;
    i.data.choices = strings(list.iter().map(|(_, l)| l.clone()));
    i.values = list.into_iter().map(|(v, _)| v).collect();
    i
}
pub struct Answers(pub HashMap<String, String>);
impl Answers {
    pub fn value(&self, k: &str) -> String {
        self.0.get(k).cloned().unwrap_or_default()
    }
    pub fn string(&self, k: &str) -> String {
        self.value(k).trim().into()
    }
    pub fn on(&self, k: &str) -> bool {
        self.string(k) == "true"
    }
    pub fn number(&self, k: &str) -> i64 {
        self.string(k).parse().unwrap_or_default()
    }
    pub fn lines(&self, k: &str) -> Vec<String> {
        self.string(k)
            .lines()
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(str::to_owned)
            .collect()
    }
    pub fn required(&self, k: &str, label: &str) -> Result<String, String> {
        let val = self.string(k);
        if val.is_empty() {
            Err(format!("请填写{label}"))
        } else {
            Ok(val)
        }
    }
}
type Apply = Rc<dyn Fn(&Answers) -> Result<Cmd, String>>;
#[derive(Clone)]
pub struct Dialog {
    pub title: String,
    pub note: String,
    pub commit: String,
    pub fields: Vec<Input>,
    pub danger: bool,
    pub apply: Apply,
}
pub fn form(
    title: &str,
    note: &str,
    commit: &str,
    fields: Vec<Input>,
    f: impl Fn(&Answers) -> Result<Cmd, String> + 'static,
) -> Cmd {
    Cmd::Form(Rc::new(Dialog {
        title: title.into(),
        note: note.into(),
        commit: commit.into(),
        fields,
        danger: false,
        apply: Rc::new(f),
    }))
}
pub fn confirm(title: &str, note: impl Into<String>, label: &str, next: Cmd) -> Cmd {
    confirm_fields(title, note, label, vec![], next)
}
pub fn confirm_fields(
    title: &str,
    note: impl Into<String>,
    label: &str,
    fields: Vec<Input>,
    next: Cmd,
) -> Cmd {
    Cmd::Form(Rc::new(Dialog {
        title: title.into(),
        note: note.into(),
        commit: label.into(),
        fields,
        danger: true,
        apply: Rc::new(move |_| Ok(next.clone())),
    }))
}
pub fn read(title: &str, body: impl Into<String>) -> Cmd {
    form(
        title,
        "",
        "",
        vec![field("content", "", body).kind("read")],
        |_| Ok(Cmd::None),
    )
}

pub type Next = Rc<dyn Fn(&V) -> Cmd>;
#[derive(Clone)]
pub struct Call {
    pub method: Method,
    pub path: String,
    pub body: V,
    pub next: Next,
}
#[derive(Clone)]
pub enum Cmd {
    None,
    Page(Page),
    Form(Rc<Dialog>),
    Call(Rc<Call>),
    Tool(&'static str),

    Report(&'static str, V),
    Refresh(String),
    Download(String, String),
    Copy(String),
    Preview(String, String, bool),
    PreviewVoice(String),
    Website(String),
    CancelDownload(usize),
    Folder(std::path::PathBuf),
    Watch(String),
    StartWatch(String, u64),
    MakeDesign(Box<crate::workshop::Submission>),
    Older(V),
    DesignSent(String),
    Theme(V),
    Applied {
        shared: Option<V>,
        motion: Option<crate::storage::DesktopMotion>,
    },
}
pub fn call(
    method: Method,
    path: impl Into<String>,
    body: V,
    f: impl Fn(&V) -> Cmd + 'static,
) -> Cmd {
    Cmd::Call(Rc::new(Call {
        method,
        path: path.into(),
        body,
        next: Rc::new(f),
    }))
}
pub fn get(path: impl Into<String>, f: impl Fn(&V) -> Cmd + 'static) -> Cmd {
    call(Method::GET, path, V::Null, f)
}
pub fn post(path: impl Into<String>, body: V, f: impl Fn(&V) -> Cmd + 'static) -> Cmd {
    call(Method::POST, path, body, f)
}
pub fn save(method: Method, path: impl Into<String>, body: V) -> Cmd {
    call(method, path, body, |_| Cmd::Refresh("已保存".into()))
}
pub fn idempotent() -> V {
    json!({"idempotency_key":new_id()})
}
pub fn describe(v: &V) -> String {
    fn render(v: &V, level: usize) -> String {
        if level > 6 {
            return String::new();
        }
        match v {
            V::Array(a) => join(a.iter().map(|v| render(v, level + 1)), "\n"),
            V::Object(m) => join(
                m.iter().filter_map(|(key, v)| {
                    let label = match key.as_str() {
                        "title" => "标题",
                        "name" => "名称",
                        "text" => "内容",
                        "body" => "正文",
                        "message" => "进展",
                        "error" | "error_message" => "异常",
                        "project_name" | "project" => "项目",
                        "project_key" => "项目标识",
                        "description" => "描述",
                        "scope" => "范围",
                        "channel" => "渠道",
                        "status" => "状态",
                        "stage" => "阶段",
                        "version" => "版本",
                        "items" => "明细",
                        "packages" => "交付包",
                        "artifacts" => "产物",
                        "result" => "结果",
                        "summary" => "摘要",
                        "question" => "问题",
                        "answer" => "答复",
                        "checks" => "验收条件",
                        "actual" => "实际结果",
                        "expected" => "预期结果",
                        "created_at" => "创建时间",
                        "updated_at" => "更新时间",
                        "component" => "组件",
                        "branch" => "分支",
                        "pipeline_name" => "流水线",
                        "repository" => "仓库",
                        "repositories" => "仓库",
                        "feedback" => "反馈",
                        "raw_feedback" => "反馈内容",
                        "source" => "来源",
                        "role" => "身份",
                        "parent" => "父项",
                        "sections" => "栏目",
                        "kind" => "类型",
                        "owner_name" => "发起人",
                        "implementation_summary" => "实施摘要",
                        "scope_summary" => "适用范围",
                        "verification_label" => "验证说明",
                        "revisions" => "变更记录",
                        "reason" => "原因",
                        "content" => "内容",
                        "work_item_id" => "工作项编号",
                        "repair_round" => "修复轮次",
                        "last_request_at" => "最近任务",
                        "started_at" => "开始时间",
                        "completed_at" => "完成时间",
                        "count" | "value" => "数量",
                        "total" => "合计",
                        "delivered" => "已交付",
                        "failed" => "失败",
                        "avg_duration_seconds" => "平均用时（秒）",
                        "created" => "新增",
                        "day" => "日期",
                        "days" => "日期安排",
                        "skip_weekends" => "跳过周末",
                        "skip_holidays" => "跳过法定节假日",
                        "makeup" => "补班日执行",
                        "parents" => "各项目父项",
                        "close_task" => "创建后关闭",
                        "hours" => "工时",
                        "time" => "执行时间",
                        "activity" => "活动类型",
                        "is_workday" => "工作日",
                        "enabled" => "已启用",
                        "users" => "使用人数",
                        "author" => "作者",
                        "activations" => "启用次数",
                        "token" | "claim_token" | "spki" | "envelope" | "key_id" | "password"
                        | "idempotency_key" | "plan_sha256" | "pat" | "local_path" => return None,
                        other => other,
                    };
                    let val = match (key.as_str(), v.as_str()) {
                        ("status" | "state", Some(k)) => status(k).0.to_string(),
                        ("created_at" | "updated_at" | "started_at" | "completed_at", Some(t)) => {
                            when(&json!({"at": t}))
                        }
                        _ => render(v, level + 1),
                    };
                    if val.is_empty() {
                        None
                    } else {
                        Some(format!("{}{}    {}", "  ".repeat(level), label, val))
                    }
                }),
                "\n",
            ),
            _ => text(v),
        }
    }
    render(v, 0)
}
