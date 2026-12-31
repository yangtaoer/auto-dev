//! Native conversation state. No text, draft files or project choices go into offline storage.
use crate::{
    ChatData, ChatEntry, ChatLink, Desk,
    api::{Api, Error},
    assistants,
    view::*,
};
use reqwest::Method;
use serde_json::{Value as V, json};
use slint::Model;
use std::{collections::HashMap, path::PathBuf};

const STORIES: &str = "/api/stories";
const QA: &str = "/api/project-qa/conversations";

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Family {
    Story,
    Qa,
    StoryReview,
    QaReview,
}
impl Family {
    pub fn parse(path: &str) -> Option<Self> {
        let base = path.split('?').next()?;
        [Self::StoryReview, Self::QaReview, Self::Story, Self::Qa]
            .into_iter()
            .find(|f| {
                base == f.root()
                    || base
                        .strip_prefix(f.root())
                        .is_some_and(|s| s.starts_with('/'))
            })
    }
    fn story(self) -> bool {
        matches!(self, Self::Story | Self::StoryReview)
    }
    fn review(self) -> bool {
        matches!(self, Self::StoryReview | Self::QaReview)
    }
    fn root(self) -> &'static str {
        match self {
            Self::Story => STORIES,
            Self::Qa => QA,
            Self::StoryReview => "/api/stories/review/conversations",
            Self::QaReview => "/api/project-qa/review/conversations",
        }
    }
    fn index(self) -> Page {
        match self {
            Self::Story => assistants::stories(),
            Self::Qa => assistants::questions(),
            _ => assistants::reviews(self.story(), 0, String::new(), String::new()),
        }
    }
    fn title(self) -> &'static str {
        match self {
            Self::Story => "需求助手",
            Self::Qa => "系统问答",
            Self::StoryReview => "需求审阅",
            Self::QaReview => "问答审阅",
        }
    }
    fn opening(self, path: &str) -> bool {
        path.split('?').next() == Some(self.root())
    }
}

// Fetch the history only on navigation, never on each incremental answer poll.
pub async fn fetch(api: &Api, path: &str, navigation: bool) -> Result<V, Error> {
    let Some(group) = Family::parse(path) else {
        return api.get(path).await;
    };
    let landing = group.opening(path);
    let (view, index, projects) = tokio::join!(
        api.get(path),
        async {
            if navigation && !landing {
                api.get(group.root()).await
            } else {
                Ok(V::Null)
            }
        },
        async {
            if landing && group == Family::Qa {
                api.get(STORIES).await
            } else {
                Ok(V::Null)
            }
        }
    );
    let mut data = view?;
    if let Ok(catalog) = index
        && catalog.is_object()
    {
        data["_index"] = catalog;
    }
    if let Ok(catalog) = projects
        && catalog.is_object()
    {
        data["projects"] = catalog["projects"].clone();
    }
    Ok(data)
}

#[derive(Default, Clone)]
struct InputState {
    text: String,
    mode: bool,
    project: String,
}

#[derive(Default)]
pub struct Notebook {
    current: String,
    inputs: HashMap<String, InputState>,
    remembered_project: String,
    directory: V,
    request: Option<Target>,
    fingerprint: String,
    attempts: HashMap<String, (String, String)>,
}
#[derive(Clone, Default)]
pub struct Target {
    followup: Option<(String, String)>,
    story: bool,
    id: String,
    revision: V,
    assets: Vec<String>,
    projects: Vec<String>,
    waiting: bool,
    answer: Option<usize>,
    questions: Vec<String>,
}
pub struct Response {
    pub created: Option<(bool, String)>,
    pub attached: bool,
    pub result: Result<V, Error>,
}

impl Target {
    pub async fn submit(
        mut self,
        api: Api,
        prompt: String,
        mode: bool,
        project: i32,
        file: Option<PathBuf>,
    ) -> Response {
        let attached = file.is_some();
        let mut created = None;
        let result = self
            .dispatch(api, prompt, mode, project, file, &mut created)
            .await;
        Response {
            created,
            attached,
            result,
        }
    }

    async fn dispatch(
        &mut self,
        api: Api,
        prompt: String,
        mode: bool,
        project: i32,
        file: Option<PathBuf>,
        created: &mut Option<(bool, String)>,
    ) -> Result<V, Error> {
        if let Some((path, key)) = &self.followup {
            return api
                .send(
                    Method::POST,
                    path.clone(),
                    json!({"question":prompt,"idempotency_key":key}),
                    None,
                )
                .await;
        }
        let attached = file.is_some();
        let mut key = self
            .projects
            .get(project as usize)
            .cloned()
            .unwrap_or_default();
        if self.id.is_empty() {
            if self.story && key.is_empty() {
                let filename = file
                    .as_deref()
                    .and_then(|f| f.file_name())
                    .and_then(|s| s.to_str())
                    .into_iter()
                    .collect::<Vec<_>>();
                let r = api
                    .send(
                        Method::POST,
                        format!("{STORIES}/identify"),
                        json!({"text":prompt,"files":filename}),
                        None,
                    )
                    .await?;
                key = s(&r, "project_key");
                if key.is_empty() || !self.projects.contains(&key) {
                    return Err(Error::Message(
                        "未能确定所属项目，请在输入框下方选择。已保留输入内容。".into(),
                    ));
                }
            }
            let (route, body) = if self.story {
                (STORIES, json!({"project_key":key}))
            } else {
                (QA, json!({"id":new_id(),"project_key":key}))
            };
            let v = api.send(Method::POST, route.into(), body, None).await?;
            self.id = if self.story {
                s(&v, "id")
            } else {
                s(&v["conversation"], "id")
            };
            if uuid::Uuid::parse_str(&self.id).is_err() {
                return Err(Error::Message("会话创建结果无效，请刷新历史。".into()));
            }
            self.revision = v["revision"].clone();
            *created = Some((self.story, self.id.clone()));
        }
        let path = format!("{}/{}", if self.story { STORIES } else { QA }, self.id);
        let (verb, to, body) = if attached {
            if self.story {
                (
                    Method::POST,
                    format!("{path}/assets?revision={}", self.revision),
                    V::Null,
                )
            } else {
                (Method::PUT, format!("{path}/assets/{}", new_id()), V::Null)
            }
        } else if self.story {
            (
                Method::POST,
                format!("{path}/jobs"),
                json!({"id":new_id(),"revision":self.revision,"kind":if mode{"research"}else{"ask"},"text":prompt,"pending_index":self.answer}),
            )
        } else {
            (
                Method::POST,
                format!("{path}/turns"),
                json!({"id":new_id(),"assets":self.assets,"question":prompt,
                    "project_key":key,"imagegen":mode}),
            )
        };
        api.send(verb, to, body, file).await
    }
}

fn link(label: impl Into<String>, note: impl Into<String>, slot: usize, button: bool) -> ChatLink {
    ChatLink {
        label: label.into().into(),
        note: note.into().into(),
        slot: slot as i32,
        button,
        ..Default::default()
    }
}

fn parts(body: &str, kind: &str) -> Vec<crate::ChatBlock> {
    let block = |body: &str, style: &str| crate::ChatBlock {
        text: body.into(),
        style: style.into(),
    };
    if kind != "assistant" {
        return vec![block(body, "text")];
    }
    let mut result = vec![];
    let mut stack = Vec::new();
    let mut code = false;
    let flush = |v: &mut Vec<crate::ChatBlock>, lines: &mut Vec<&str>, fenced: bool| {
        let value = lines.join("\n");
        let trimmed = value.trim_matches('\n');
        if !trimmed.is_empty() {
            v.push(block(trimmed, if fenced { "code" } else { "text" }));
        }
        lines.clear();
    };
    for line in body.lines() {
        if line.trim_start().starts_with("```") {
            flush(&mut result, &mut stack, code);
            code = !code;
        } else if !code
            && let Some(t) = line
                .strip_prefix("### ")
                .or_else(|| line.strip_prefix("## "))
                .or_else(|| line.strip_prefix("# "))
        {
            flush(&mut result, &mut stack, false);
            result.push(block(t, "heading"));
        } else {
            stack.push(line);
        }
    }
    flush(&mut result, &mut stack, code);
    if result.is_empty() {
        result.push(block(body, "text"));
    }
    result
}

fn entry(title: impl Into<String>, text: impl Into<String>, kind: &str) -> ChatEntry {
    let body = text.into();
    ChatEntry {
        title: title.into().into(),
        blocks: model(parts(&body, kind)),
        answer: -1,
        body: body.into(),
        kind: kind.into(),
        ..Default::default()
    }
}
fn push(lines: &mut Vec<ChatEntry>, label: &str, value: String, kind: &str) {
    if !value.trim().is_empty() {
        lines.push(entry(label, value, kind));
    }
}

// Match the web transcript: the next user turn can point at a different
// question from the one originally suggested by the assistant.
fn story_lines(v: &V) -> Vec<ChatEntry> {
    let messages = arr(v, "messages");
    let mut lines = Vec::new();
    for (index, msg) in messages.iter().enumerate() {
        let body = first(msg, &["text", "content", "answer"]);
        let me = msg["role"] == "user";
        let mut row = entry(
            if me { "我" } else { "DevCore" },
            body,
            if me { "user" } else { "assistant" },
        );
        if me {
            let files = join(arr(msg, "files").iter().map(text), "、");
            if !files.is_empty() {
                row.annotation = format!("附件　{files}").into();
            }
            let answers = arr(msg, "answers");
            if !answers.is_empty() {
                row.detail_label = "查看确认明细".into();
                row.detail_text = join(
                    answers.iter().enumerate().map(|(i, pair)| {
                        format!("{}. {}\n{}", i + 1, s(pair, "question"), s(pair, "answer"))
                    }),
                    "\n\n",
                )
                .into();
            }
        } else {
            row.annotation = join(arr(msg, "skills").iter().map(text), " / ").into();
            let next = messages.get(index + 1).unwrap_or(&V::Null);
            let last = index + 1 == messages.len();
            if !(last && !arr(v, "pending").is_empty()) && arr(next, "answers").is_empty() {
                let question = [
                    s(next, "answer_to"),
                    s(&msg["question"], "text"),
                    s(msg, "question"),
                ]
                .into_iter()
                .find(|value| !value.trim().is_empty())
                .unwrap_or_default();
                if !row.body.ends_with(&question) {
                    row.question = question.into();
                }
            }
            if last {
                let sources: Vec<_> = arr(v, "sources")
                    .iter()
                    .map(|item| {
                        if item.is_string() {
                            text(item)
                        } else {
                            join([s(item, "ref"), s(item, "fact")], "　")
                        }
                    })
                    .filter(|value| !value.is_empty())
                    .collect();
                if !sources.is_empty() {
                    row.detail_label = format!("参考资料与依据（{}）", sources.len()).into();
                    row.detail_text = sources.join("\n\n").into();
                }
            }
        }
        if !row.body.trim().is_empty()
            || !row.question.is_empty()
            || !row.detail_text.is_empty()
            || !row.annotation.is_empty()
        {
            lines.push(row);
        }
    }
    lines
}

fn story_paper(v: &V) -> Vec<ChatEntry> {
    let doc = &v["document"];
    let mut paper = Vec::new();
    push(&mut paper, "需求标题", s(doc, "title"), "title");
    for (key, label) in [("background", "需求背景"), ("scope", "适用范围")] {
        push(&mut paper, label, s(doc, key), "field");
    }
    for (key, heading, kind) in [
        ("checks", "需求与验收", "check"),
        ("pending", "待确认事项", "pending"),
    ] {
        let items = if key == "checks" {
            arr(doc, key)
        } else {
            arr(v, key)
        };
        let mut count = 0;
        for item in items
            .iter()
            .map(text)
            .filter(|value| !value.trim().is_empty())
        {
            count += 1;
            if count == 1 {
                paper.push(entry(heading, "", "section"));
            }
            paper.push(entry(format!("{count}."), item, kind));
        }
    }
    if s(v, "created_item").is_empty()
        && arr(v, "pending").is_empty()
        && !s(doc, "title").is_empty()
    {
        push(
            &mut paper,
            "核对提示",
            join(arr(v, "blockers").iter().map(text), "，"),
            "hint",
        );
    }
    paper
}

fn story_status(v: &V, review: bool, waiting: bool) -> String {
    if review {
        return "只读".into();
    }
    let count = arr(v, "pending").len();
    if !s(v, "created_item").is_empty() {
        "已创建".into()
    } else if count > 0 {
        format!("{count} 项待确认")
    } else if yes(v, "locked") {
        "待核对".into()
    } else if waiting || !arr(v, "blockers").is_empty() || s(&v["document"], "title").is_empty() {
        "整理中".into()
    } else {
        "可核对".into()
    }
}

impl Notebook {
    pub fn select(&mut self, ui: &Desk, path: &str) {
        if !self.current.is_empty() {
            let text = ui.get_prompt().to_string();
            if text.is_empty() && !ui.get_special_mode() && ui.get_project_index() == 0 {
                self.inputs.remove(&self.current);
            } else {
                self.inputs.insert(
                    self.current.clone(),
                    InputState {
                        text,
                        mode: ui.get_special_mode(),
                        project: self
                            .request
                            .as_ref()
                            .and_then(|r| r.projects.get(ui.get_project_index() as usize))
                            .cloned()
                            .unwrap_or_default(),
                    },
                );
            }
        }
        self.current = if Family::parse(path).is_some()
            || (path.starts_with("/api/requests/") && path.ends_with("/followups"))
        {
            path.to_string()
        } else {
            String::new()
        };
        let draft = self.inputs.get(&self.current).cloned().unwrap_or_default();
        ui.set_prompt(draft.text.into());
        ui.set_special_mode(draft.mode);
        // Store a project identity, never a list position that can become a different project.
        self.remembered_project = draft.project;
        ui.set_project_index(0);
        ui.set_answer_index(-1);
        self.request = None;
        self.directory = V::Null;
        self.fingerprint.clear();
        ui.set_room(ChatData::default());
    }
    pub fn cleared(&mut self, ui: &Desk) {
        *self = Self::default();
        self.select(ui, "");
    }
    pub fn transfer(&mut self, ui: &Desk, dest: &str) {
        // After the first upload (or failure after creation), move the composition
        // to the actual thread. Never duplicate it into the next empty thread.
        self.inputs.insert(
            dest.into(),
            InputState {
                text: ui.get_prompt().into(),
                mode: ui.get_special_mode(),
                project: String::new(),
            },
        );
        ui.set_prompt("".into());
        ui.set_special_mode(false);
        ui.set_project_index(0);
    }
    pub fn target(&mut self, ui: &Desk, file: bool) -> Result<Target, String> {
        let mut target = self.request.clone().ok_or("当前页面不能发送消息")?;
        if ui.get_busy() {
            return Err("正在同步会话，请稍候。".into());
        }
        let index = ui.get_answer_index();
        if index >= 0 && target.story && !file {
            if target.questions.get(index as usize).is_none() {
                return Err("待确认项已变化，请重新选择。".into());
            }
            target.answer = Some(index as usize);
        }
        if target.waiting {
            return Err("上一轮正在处理，可先输入下一条内容。".into());
        }
        let text = ui.get_prompt();
        if let Some((path, key)) = &mut target.followup {
            if file || text.trim().is_empty() {
                return Err("请输入追问内容。".into());
            }
            if text.trim().chars().count() > 6000 {
                return Err("请将问题控制在 6000 字以内。".into());
            }
            // A connection loss may happen after the server has accepted this exact question.
            let attempt = self.attempts.entry(path.clone()).or_default();
            if attempt.0 != text.trim() {
                *attempt = (text.trim().to_owned(), new_id());
            }
            key.clone_from(&attempt.1);
        }
        if text.chars().count() > 12000 {
            return Err("请将消息控制在 12000 字以内。".into());
        }
        if !file && text.trim().is_empty() && target.assets.is_empty() {
            return Err("请输入内容或添加附件。".into());
        }
        Ok(target)
    }
    pub fn sent(&mut self) {
        self.attempts.remove(&self.current);
    }
    pub fn followup(&mut self, ui: &Desk, path: &str, data: &V) -> u64 {
        let items = arr(data, "items");
        let waiting = items
            .iter()
            .any(|item| matches!(item["status"].as_str(), Some("queued" | "running")));
        let locked = !yes(data, "can_submit");
        self.request = (!locked).then(|| Target {
            followup: Some((path.into(), String::new())),
            waiting,
            ..Default::default()
        });
        let fingerprint = data.to_string();
        if self.fingerprint != fingerprint || ui.get_room().key != path {
            self.fingerprint = fingerprint;
            ui.set_room(followup_frame(path, data, waiting, locked));
        }
        if waiting { 2 } else { 10 }
    }
    pub fn copy(&self, ui: &Desk, index: i32) -> Result<(), String> {
        let row = ui
            .get_room()
            .lines
            .row_data(index as usize)
            .ok_or("消息已更新")?;
        let value = join(
            [
                row.body.to_string(),
                row.question.to_string(),
                row.detail_text.to_string(),
            ],
            "\n\n",
        );
        arboard::Clipboard::new()
            .and_then(|mut c| c.set_text(value))
            .map_err(|_| "无法访问剪贴板。".into())
    }

    pub fn show(
        &mut self,
        ui: &Desk,
        path: &str,
        p: &mut Panel,
        v: &V,
        actor: &crate::storage::Session,
    ) -> Option<u64> {
        let group = Family::parse(path)?;
        let (story, review, landing) = (group.story(), group.review(), group.opening(path));
        let input = if landing { v } else { &v["_index"] };
        if input.is_object() {
            self.directory = input.clone();
        }
        let index = &self.directory;
        let id = if landing {
            String::new()
        } else {
            path.rsplit('/').next().unwrap_or_default().to_owned()
        };
        let mut nav = vec![];
        let mut rail_actions = vec![];
        let mut controls = vec![];
        let mut files = vec![];
        let mut lines = vec![];
        let mut paper = vec![];
        let mut paper_status = String::new();
        let mut paper_edit = ChatLink::default();
        let mut paper_link = ChatLink::default();
        let mut review_link = ChatLink::default();
        let mut buttons = vec![];
        let mut pending = vec![];
        let mut stop = -1;
        let mut stop_button = false;
        let mut waiting = false;
        let mut progress = String::new();
        let mut locked = review;
        let mut draft_ids = vec![];
        let mut projects = vec![String::new()];
        let mut labels = vec![String::from("自动识别项目")];
        let mut project = s(v, "project");
        let mut banner = String::new();
        let history_start = p.items.len();
        let toolbar_start = p.buttons.len();
        if !landing {
            let root = group.index();
            let directory = (root.draw)(index, actor);
            p.items.extend(directory.items);
            p.buttons.extend(directory.buttons);
        }
        let history = if landing { 0 } else { history_start };
        for (i, (r, cmd)) in p.items.iter().enumerate().skip(history) {
            if let Cmd::Page(page) = cmd {
                let mut item = link(
                    r.title.to_string(),
                    line([r.sub.to_string(), r.stamp.chars().take(10).collect()]),
                    i,
                    false,
                );
                item.selected = page.path == path;
                if item.selected && !p.title.is_empty() {
                    let number = s(v, "created_item");
                    item.label = if story && !number.is_empty() {
                        format!("#{number} {}", p.title).into()
                    } else {
                        p.title.clone().into()
                    };
                }

                nav.push(item);
            }
        }
        if !landing && !nav.iter().any(|n| n.selected) {
            let mut item = link(p.title.clone(), "当前对话", p.items.len(), false);
            item.selected = true;
            nav.insert(0, item);
        }
        if landing {
            for t in arr(index, "projects") {
                projects.push(s(t, "project_key"));
                labels.push(s(t, "name"));
            }
        } else if story {
            paper = story_paper(v);
            let job = &v["job"];
            locked |= yes(v, "locked") || !s(v, "created_item").is_empty();
            waiting = matches!(job["status"].as_str(), Some("queued" | "running"));
            paper_status = story_status(v, review, waiting);
            lines = story_lines(v);
            if waiting {
                push(&mut lines, "我", s(job, "text"), "user");
                progress = first(job, &["progress", "status"]);
                push(&mut lines, "正在整理", s(job, "partial"), "assistant");
            } else if matches!(
                job["status"].as_str(),
                Some("failed" | "stopped" | "cancelled")
            ) {
                push(
                    &mut lines,
                    "处理提示",
                    first(job, &["error_message", "progress"]),
                    "alert",
                );
            }
            for (i, q) in arr(v, "pending").iter().enumerate() {
                let mut card = entry(format!("待确认  {}", i + 1), text(q), "pending");
                if !locked && !waiting {
                    card.answer = i as i32;
                }
                lines.push(card);
            }
            draft_ids.extend(arr(v, "files").iter().map(|f| s(f, "id")));
            if locked {
                banner = if review {
                    "管理员只读审阅"
                } else if !s(v, "created_item").is_empty() {
                    "已创建用户情景"
                } else {
                    "请核对创建结果，避免重复写入"
                }
                .into();
            }
            projects[0] = s(v, "project_key");
        } else {
            let c = &v["conversation"];
            projects[0] = s(c, "project_key");
            project = first(c, &["project_name", "project_key"]);
            if let Some(t) = arr(index, "conversations")
                .iter()
                .find(|t| t["id"] == c["id"])
                && !s(t, "project_name").is_empty()
            {
                project = s(t, "project_name");
            }
            if project.is_empty() {
                project = "自动识别项目".into();
            }
            for turn in arr(v, "turns") {
                let state = s(turn, "status");
                let active = matches!(state.as_str(), "queued" | "running" | "stopping");
                waiting |= active;
                let names = join(
                    arr(turn, "inputs")
                        .iter()
                        .map(|f| first(f, &["filename", "name"])),
                    "、",
                );
                push(
                    &mut lines,
                    &line(["我".into(), when(turn)]),
                    join([s(turn, "question"), names], "\n"),
                    "user",
                );
                let response = first(turn, &["answer", "error_message"]);
                push(
                    &mut lines,
                    if turn["mode"] == "image" {
                        "图片生成"
                    } else {
                        "系统问答"
                    },
                    response,
                    if state == "failed" {
                        "alert"
                    } else {
                        "assistant"
                    },
                );
                if active {
                    progress = s(turn, "progress");
                } else if state == "stopped" {
                    push(&mut lines, "已停止", s(turn, "progress"), "source");
                }
                push(&mut lines, "资料来源", describe(&turn["sources"]), "source");
            }
            draft_ids.extend(arr(v, "draft_assets").iter().map(|f| s(f, "id")));
        }
        for (i, (name, _)) in p.buttons.iter().enumerate() {
            let action = link(name, "", i, true);
            if landing || i >= toolbar_start {
                if story && name == "审阅对话" {
                    review_link = action.clone();
                }
                if landing || !matches!(name.as_str(), "新建需求" | "新建会话") {
                    rail_actions.push(action);
                }
            } else if name == "停止处理" {
                stop = i as i32;
                stop_button = true;
            } else if matches!(name.as_str(), "继续对话" | "提问" | "添加附件" | "上传附件")
            {
                continue;
            } else if story && name == "编辑草稿" {
                paper_edit = action;
            } else if story && name == "查看 TFS" {
                paper_link = link(
                    format!("已创建 TFS #{} ↗", s(v, "created_item")),
                    "",
                    i,
                    true,
                );
            } else if story
                && matches!(
                    name.as_str(),
                    "复制草稿" | "核对创建" | "创建用户情景" | "发起研发"
                )
            {
                buttons.push(action);
            } else {
                controls.push(action);
            }
        }
        if !landing {
            for (i, (row, _)) in p.items.iter().enumerate().take(history_start) {
                let action = link(row.title.to_string(), row.sub.to_string(), i, false);
                if row.badge == "移除" {
                    pending.push(action);
                } else if row.title == "停止回答" {
                    stop = i as i32;
                } else if row.title == "重试回答" {
                    controls.push(link("重试回答", row.sub.to_string(), i, false));
                } else if matches!(row.sub.as_str(), "预览附件" | "另存文件") {
                    files.push(link(
                        format!(
                            "{} · {}",
                            if row.sub == "预览附件" {
                                "预览"
                            } else {
                                "下载"
                            },
                            row.title
                        ),
                        "",
                        i,
                        false,
                    ));
                }
            }
            let root = group.index();
            p.btn(
                if review {
                    "返回审阅列表"
                } else {
                    "新对话"
                },
                root.go(),
            );
            rail_actions.insert(
                0,
                link(&p.buttons.last().unwrap().0, "", p.buttons.len() - 1, true),
            );
        }
        let questions = arr(v, "pending").iter().map(text).collect::<Vec<_>>();
        if self
            .request
            .as_ref()
            .is_some_and(|prev| prev.questions != questions)
        {
            ui.set_answer_index(-1);
        }
        if landing {
            if let Some(old) = &self.request
                && let Some(key) = old.projects.get(ui.get_project_index() as usize)
            {
                self.remembered_project.clone_from(key);
            }
            ui.set_project_index(
                projects
                    .iter()
                    .position(|k| k == &self.remembered_project)
                    .unwrap_or(0) as i32,
            );
        }
        self.request = (!locked).then_some(Target {
            followup: None,
            answer: None,
            questions,
            story,
            id,
            revision: v["revision"].clone(),
            assets: draft_ids,
            projects,
            waiting,
        });
        if waiting && progress.is_empty() {
            progress = "正在处理，请稍候…".into();
        }
        let title = if landing {
            group.title().to_string()
        } else {
            p.title.clone()
        };
        let frame = ChatData {
            title: title.into(),
            story,
            review,
            landing,
            locked,
            waiting,
            progress: progress.into(),
            banner: banner.into(),
            project: project.into(),
            projects: strings(labels.into_iter()),
            history: model(nav),
            rail: model(rail_actions),
            tools: model(controls),
            lines: model(lines),
            paper: model(paper),
            paper_status: paper_status.into(),
            paper_link,
            paper_edit,
            review_link,
            extras: model(files),
            pending: model(pending),
            paper_buttons: model(buttons),
            stop,
            stop_button,
            channel: group.title().into(),
            key: path.into(),
        };
        // A network poll must not destroy a text selection or reset the viewport.
        let fingerprint = v.to_string();
        if self.fingerprint != fingerprint || ui.get_room().key != path {
            self.fingerprint = fingerprint;
            ui.set_room(frame);
        }
        Some(if waiting {
            1
        } else if landing || review {
            0
        } else {
            12
        })
    }
}
fn followup_frame(path: &str, data: &V, waiting: bool, locked: bool) -> ChatData {
    let mut lines = vec![];
    let mut progress = String::new();
    for item in arr(data, "items") {
        let actor = s(item, "actor_name");
        let stamp = when(&json!({"at":item["created_at"]}));
        lines.push(entry(
            line([
                if actor.is_empty() {
                    "我的问题".into()
                } else {
                    actor
                },
                stamp,
            ]),
            s(item, "question"),
            "user",
        ));
        match item["status"].as_str() {
            Some("queued" | "running") => {
                progress = if item["status"] == "queued" && data["runner_online"] == false {
                    "已排队，执行器上线后将继续回答。".into()
                } else {
                    let msg = s(item, "progress");
                    if !msg.is_empty() {
                        msg
                    } else if item["status"] == "queued" {
                        "已排队，等待执行器处理…".into()
                    } else {
                        "正在查阅本次交付记录…".into()
                    }
                };
            }
            Some("failed") => lines.push(entry("回答失败", s(item, "error_message"), "alert")),
            _ => {
                let elapsed = item["elapsed_seconds"]
                    .as_u64()
                    .filter(|n| *n > 0)
                    .map(|n| format!("   ·   耗时 {n} 秒"))
                    .unwrap_or_default();
                lines.push(entry(
                    format!("DevCore   ·   已回答{elapsed}"),
                    s(item, "answer"),
                    "assistant",
                ));
            }
        }
    }
    ChatData {
        channel: "需求追问".into(),
        title: "需求追问".into(),
        key: path.into(),
        waiting,
        locked,
        stop: -1,
        banner: "这次交付目前只可查看历史对话。".into(),
        progress: progress.into(),
        project: "基于本次交付记录回答，不会修改代码".into(),
        lines: model(lines),
        ..Default::default()
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn story_message_keeps_the_question_that_was_actually_answered() {
        let data = json!({"messages":[
            {"role":"assistant","text":"待确认","question":{"text":"哪个字段？"},"skills":["流程","入口"]},
            {"role":"user","text":"最后一次","answer_to":"显示哪个时间？","files":["示例.png"]},
            {"role":"assistant","text":"已确认。"}],
            "sources":[{"ref":"TFS #123","fact":"以最近一次为准"}]});
        let lines = story_lines(&data);
        assert_eq!(lines.len(), 3);
        assert_eq!(lines[0].title, "DevCore");
        assert_eq!(lines[0].annotation, "流程 / 入口");
        assert_eq!(lines[0].question, "显示哪个时间？");
        assert_eq!(lines[1].annotation, "附件　示例.png");
        assert_eq!(lines[2].detail_label, "参考资料与依据（1）");
        assert_eq!(lines[2].detail_text, "TFS #123　以最近一次为准");
    }
    #[test]
    fn story_questions_do_not_duplicate_pending_cards_or_batched_answers() {
        let data = json!({"messages":[
            {"role":"assistant","text":"请确认。","question":"格式？"},
            {"role":"user","text":"已回答","answers":[{"question":"格式？","answer":"Excel"}]},
            {"role":"assistant","text":"还有一项。","question":{"text":"顺序？"}}],
            "pending":["顺序？"]});
        let lines = story_lines(&data);
        assert!(lines[0].question.is_empty() && lines[2].question.is_empty());
        assert_eq!(lines[1].detail_text, "1. 格式？\nExcel");
        assert_eq!(story_status(&data, false, false), "1 项待确认");
        assert_eq!(story_status(&data, true, false), "只读");
    }
    #[test]
    fn created_story_is_a_document_without_tfs_form_options() {
        let data = json!({"created_item":1786080,"document":{
             "title":"增加审核时间列","background":"缺少时间","scope":"拟定中",
             "checks":["显示时间","不影响其他视图"]},
             "review":{"choices":{"迭代路径":["不应出现在正文中"]}},"blockers":["旧提示"]});
        let paper = story_paper(&data);
        assert_eq!(story_status(&data, false, false), "已创建");
        assert_eq!(
            paper.iter().map(|r| r.title.as_str()).collect::<Vec<_>>(),
            ["需求标题", "需求背景", "适用范围", "需求与验收", "1.", "2."]
        );
        assert_eq!(paper[0].kind, "title");
        assert_eq!(paper[5].body, "不影响其他视图");
        assert!(
            !paper
                .iter()
                .any(|r| r.body.contains("迭代路径") || r.body.contains("旧提示"))
        );
    }
    #[test]
    fn followups_are_read_only_conversations_with_the_actual_answers() {
        let frame = followup_frame(
            "/api/requests/demo/followups",
            &json!({
            "runner_online":false, "items":[
                {"question":"范围？","answer":"仅导出清单。","status":"completed"},
                {"question":"后续？","status":"queued"}
            ]}),
            true,
            false,
        );
        assert_eq!(frame.lines.row_count(), 3);
        assert_eq!(frame.lines.row_data(1).unwrap().body, "仅导出清单。");
        assert_eq!(frame.lines.row_data(2).unwrap().kind, "user");
        assert!(frame.waiting && frame.progress.contains("执行器上线"));
        assert_eq!(frame.stop, -1);
        assert_eq!(frame.extras.row_count(), 0);
    }
    #[test]
    fn distinguishes_history_from_review_and_non_chat_pages() {
        for family in [
            Family::Story,
            Family::Qa,
            Family::StoryReview,
            Family::QaReview,
        ] {
            let path = family.root();
            assert_eq!(Family::parse(path), Some(family));
            assert!(family.opening(&format!("{path}?search=hello")));
            let thread = format!("{path}/{}", new_id());
            assert_eq!(Family::parse(&thread), Some(family));
            assert!(!family.opening(&thread));
        }
        assert!(Family::parse("/api/stories-other").is_none());
        assert!(Family::parse("/api/projects").is_none());
    }
    #[test]
    fn reply_blocks_keep_literal_code_and_unfinished_streams() {
        let body = "## 结论\n说明\n```rust\nlet x = 2;\n# header";
        let rendered = parts(body, "assistant");
        assert_eq!(rendered[0].style, "heading");
        assert_eq!(rendered[1].text, "说明");
        assert_eq!(rendered[2].style, "code");
        assert_eq!(rendered[2].text, "let x = 2;\n# header");
        assert_eq!(parts(body, "user")[0].text, body);
    }
}
