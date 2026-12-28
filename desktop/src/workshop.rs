//! Native workshop: selection, draft text and reference files belong to one
//! window and one design. Polling updates server facts, never user input.
use crate::{
    Desk, StudioData, StudioDraft, StudioEntry, StudioMessage,
    api::{Api, Error},
    skin,
    storage::{DesktopMotion, Session},
    view::*,
};
use reqwest::Method;
use serde_json::{Value as V, json};
use slint::Image;
use std::{collections::HashMap, path::PathBuf};
const DESIGNS: &str = "/api/workshop/designs";
const THEMES: &str = "/api/ui/themes";
const STUDIO: &str = "/api/workshop";

pub fn studio() -> Page {
    Page::new("创意工坊", STUDIO, |_, _| Panel::new("创意工坊", "")).auto(15)
}
pub fn themes() -> Page {
    gallery("system")
}
fn gallery(mode: &str) -> Page {
    Page::new("主题外观", format!("{THEMES}?view={mode}"), |_, _| {
        Panel::new("工作台外观", "")
    })
}
fn usage(mode: &str) -> Page {
    Page::new(
        "主题排行",
        format!("/api/workshop/usage?view={mode}"),
        |_, _| Panel::new("使用排行", ""),
    )
}
fn design(key: &str) -> Page {
    Page::new("作品详情", format!("{DESIGNS}/{key}"), |_, _| {
        Panel::new("创意工坊", "")
    })
    .auto(7)
}
pub fn path_is_studio(path: &str) -> bool {
    path.starts_with("/api/workshop") || path.starts_with(THEMES)
}
fn code(v: &V) -> &str {
    v.as_str().unwrap_or_default()
}
fn label(state: &str) -> &str {
    match state {
        "design_queued" => "等待设计",
        "draft" => "等待你的想法",
        "designing" => "正在设计",
        "design_review" => "设计待确认",
        "production_queued" => "等待制作",
        "producing" => "正在制作",
        "production_review" => "制作待确认",
        "published" | "live" => "已上线",
        "publishing" | "publish_queued" => "正在上线",
        "share_queued" | "sharing" => "正在公开",
        "completed" => "已完成",
        "queued" => "已排队",
        "running" => "进行中",
        "failed" => "未完成",
        "design_failed" => "设计未完成",
        "production_failed" => "制作未完成",
        "publish_failed" => "上线未完成",
        "share_failed" => "公开未完成",
        "design" => "设计",
        "production" => "制作",
        "publish" => "上线",
        "share" => "公开",
        "recommendation" => "推荐邮件",
        "notification" => "上线通知",
        "activate" => "设为个人壁纸",
        "open" => "打开工作台",
        "preview" => "预览",
        _ => state,
    }
}
pub async fn fetch(api: &Api, path: &str, user: u64, workshop: bool) -> Result<V, Error> {
    let mode = path.split_once("?view=").map_or("mine", |(_, mode)| mode);
    let mut base = if workshop {
        api.get(STUDIO).await?
    } else {
        json!({})
    };
    base["mode"] = mode.into();
    base["themes"] = api.get(THEMES).await?["themes"].clone();
    if mode == "mine" {
        let id = if let Some(k) = path.strip_prefix("/api/workshop/designs/") {
            k.to_string()
        } else {
            let items = arr(&base, "items");
            items
                .iter()
                .find(|i| i["owner_id"] == user)
                .or_else(|| items.first())
                .map(|t| s(t, "id"))
                .unwrap_or_default()
        };
        if !id.is_empty() {
            base["design"] = api.get(&format!("{DESIGNS}/{id}")).await?["design"].clone();
        }
    } else if matches!(mode, "history" | "ranking") {
        base["usage"] = api.get("/api/workshop/usage").await?;
    }
    Ok(base)
}

#[derive(Clone)]
pub struct Submission {
    key: String,
    id: String,
    name: String,
    base: String,
    prompt: String,
    production: bool,
    references: Vec<String>,
    files: Vec<PathBuf>,
}
impl Submission {
    pub async fn run(mut self, api: Api) -> Result<V, Error> {
        if self.id.is_empty() {
            let made = api
                .send(
                    Method::POST,
                    STUDIO.into(),
                    json!({"name":self.name,"base_theme_id":self.base,"idempotency_key":self.key}),
                    None,
                )
                .await?;
            self.id = s(&made["design"], "id");
        }
        if self.id.is_empty() {
            return Err(Error::Message("未收到作品标识".into()));
        }
        let target = format!("{DESIGNS}/{}", self.id);
        for file in self.files {
            let res = api
                .send(
                    Method::POST,
                    format!("{target}/references"),
                    V::Null,
                    Some(file),
                )
                .await?;
            self.references.push(s(&res["asset"], "id"));
        }
        if !self.prompt.is_empty() {
            let body = json!({"idempotency_key":format!("{}-round",self.key),
            "stage":if self.production{"production"}else{"design"},"description":self.prompt,"reference_ids":self.references});
            api.send(Method::POST, format!("{target}/rounds"), body, None)
                .await?;
        }
        Ok(json!({"id":self.id}))
    }
}
#[derive(Default)]
struct Draft {
    values: StudioDraft,
    files: Vec<PathBuf>,
    refs: Vec<(String, String)>,
    retry: Option<(String, String)>,
}
pub type Picture = (String, String, String);
#[derive(Default)]
pub struct Room {
    data: V,
    focus: String,
    chosen: String,
    images: HashMap<String, Image>,
    drafts: HashMap<String, Draft>,
    gallery: Vec<V>,
    older: Vec<V>,
}
fn design_asset<'a>(design: &'a V, key: &V) -> &'a V {
    arr(design, "assets")
        .iter()
        .find(|v| v["id"] == *key)
        .unwrap_or(&V::Null)
}
fn thumb(v: &V, images: &HashMap<String, Image>, tag: &str, position: usize) -> StudioEntry {
    let usage = &v["usage"];
    let image = images.get(&s(v, "id"));
    StudioEntry {
        title: s(v, "name").into(),
        note: first(v, &["author", "subtitle"]).into(),
        detail: format!(
            "{} 人使用  ·  {} 次启用",
            s(usage, "users"),
            s(usage, "activations")
        )
        .into(),
        status: if v["mode"] == "dark" {
            "深色"
        } else {
            "浅色"
        }
        .into(),
        selected: v["id"] == tag,
        custom: yes(v, "is_custom"),
        scene: skin::number(v),
        ready: image.is_some(),
        cover: image.cloned().unwrap_or_default(),
        trial: yes(v, "trial"),
        published: !yes(v, "trial"),
        index: position as i32,
        ..Default::default()
    }
}
fn usage_for(v: &V) -> String {
    format!(
        "{} 人使用过  ·  {} 人正在使用  ·  启用 {} 次",
        s(v, "users"),
        s(v, "current"),
        s(v, "activations")
    )
}
fn gallery_data(base: &V, actor: &Session) -> Vec<V> {
    let themes = arr(base, "themes");
    let mode = code(&base["mode"]);
    if matches!(mode, "ranking" | "history") {
        return arr(
            &base["usage"],
            if mode == "ranking" {
                "rankings"
            } else {
                "history"
            },
        )
        .iter()
        .map(|record| {
            let id = first(record, &["theme_id", "id"]);
            let mut item = themes
                .iter()
                .find(|t| t["id"] == id)
                .cloned()
                .unwrap_or_else(|| json!({"name":"已下线壁纸","missing":true}));
            item["event"] = record.clone();
            item
        })
        .collect();
    }
    themes
        .iter()
        .filter(|t| match mode {
            "system" | "new" => !yes(t, "is_custom"),
            "public" => yes(t, "is_custom") && yes(t, "is_public") && !yes(t, "trial"),
            "owned" => yes(t, "is_custom") && t["owner_id"] == actor.id,
            _ => false,
        })
        .cloned()
        .collect()
}
fn kind_permission(job: &V) -> &'static str {
    match code(&job["kind"]) {
        "recommend" | "recommendation" => "recommend",
        "publish" | "notification" => "publish",
        "share" => "share",
        _ => "design",
    }
}
impl Room {
    pub fn leave(&mut self, ui: &Desk) {
        if !self.focus.is_empty() {
            self.drafts.entry(self.focus.clone()).or_default().values = ui.get_artist();
        }
        ui.set_room_studio(Default::default());
        ui.set_artist(Default::default());
        self.focus.clear();
        self.older.clear();
        self.chosen.clear();
    }
    pub fn show(&mut self, ui: &Desk, data: V, actor: &Session) -> Vec<Picture> {
        let d = &data["design"];
        let next = if data["mode"] == "new" {
            "new".to_string()
        } else {
            s(d, "id")
        };
        if next != self.focus {
            self.leave(ui);
            self.focus = next;
            if !self.focus.is_empty() {
                let draft = self
                    .drafts
                    .entry(self.focus.clone())
                    .or_insert_with(|| Draft {
                        values: StudioDraft {
                            production: d["approved_design_id"].is_string(),
                            ..Default::default()
                        },
                        ..Default::default()
                    });
                ui.set_artist(draft.values.clone());
            }
        }
        self.gallery = gallery_data(&data, actor);
        self.data = data;
        self.paint(ui, actor);
        self.pictures()
    }
    fn revision(&self) -> &V {
        let d = &self.data["design"];
        let key = if self.chosen.is_empty() {
            s(d, "current_revision_id")
        } else {
            self.chosen.clone()
        };
        arr(d, "revisions")
            .iter()
            .find(|v| v["id"] == key)
            .unwrap_or(&V::Null)
    }
    fn asset(&self, raw: bool) -> &V {
        design_asset(
            &self.data["design"],
            &self.revision()[if raw {
                "background_asset_id"
            } else {
                "preview_asset_id"
            }],
        )
    }
    pub fn pictures(&self) -> Vec<Picture> {
        let mut pics = vec![];
        for v in self.gallery.iter().filter(|t| yes(t, "is_custom")) {
            let id = s(v, "id");
            if !self.images.contains_key(&id) && !pics.iter().any(|(k, _, _)| k == &id) {
                pics.push((id, s(v, "preview"), s(v, "preview_fallback")));
            }
        }
        let preview = self.asset(false);
        if preview["id"].is_string() && !self.images.contains_key(&s(preview, "id")) {
            pics.insert(
                0,
                (
                    s(preview, "id"),
                    s(preview, "url"),
                    format!("/api/workshop/assets/{}", s(preview, "id")),
                ),
            );
        }
        pics
    }
    pub fn picture(&mut self, ui: &Desk, actor: &Session, key: String, data: &[u8]) {
        if let Some(pic) = skin::decode(data, false) {
            if self.images.len() > 35 {
                self.images.clear();
            }
            self.images.insert(key, pic);
            self.paint(ui, actor);
        }
    }
    fn jobs(&self) -> Vec<&V> {
        self.older
            .iter()
            .chain(arr(&self.data["design"], "jobs"))
            .collect()
    }
    pub fn paint(&self, ui: &Desk, actor: &Session) {
        let d = &self.data["design"];
        let revision = self.revision();
        let revs = arr(d, "revisions");
        let selected = revs
            .iter()
            .position(|v| v["id"] == revision["id"])
            .unwrap_or(0);
        let image = self.images.get(&s(self.asset(false), "id"));
        let jobs = self.jobs();
        let owner = yes(d, "can_edit");
        let live = !s(d, "live_revision_id").is_empty();
        let current = self.chosen.is_empty() || d["current_revision_id"] == self.chosen;
        let ids = arr(&self.data, "items");
        let designs = ids
            .iter()
            .enumerate()
            .map(|(i, row)| StudioEntry {
                title: s(row, "name").into(),
                index: i as i32,
                selected: row["id"] == self.focus,
                note: line([s(row, "author"), when(row)]).into(),
                status: label(&s(row, "status")).into(),
                ..Default::default()
            })
            .collect();
        let cards = self
            .gallery
            .iter()
            .enumerate()
            .map(|(i, t)| {
                let mut card = thumb(t, &self.images, &s(&actor.appearance, "theme_id"), i);
                let event = &t["event"];
                if self.data["mode"] == "history" {
                    card.detail = when(event).into();
                    card.note = label(&s(event, "kind")).into();
                } else if self.data["mode"] == "ranking" {
                    card.detail = format!(
                        "{} 人使用  ·  启用次数 {}  ·  访问 {}",
                        s(event, "users"),
                        s(event, "activations"),
                        s(event, "visits")
                    )
                    .into();
                    card.note = s(event, "author").into();
                }
                if yes(t, "missing") {
                    card.scene = -1;
                    card.custom = true;
                }
                card
            })
            .collect();
        let turns = jobs
            .iter()
            .enumerate()
            .map(|(i, v)| {
                let status = s(v, "status");
                StudioMessage {
                    index: i as i32,
                    title: line([label(&s(v, "kind")).into(), when(v)]).into(),
                    prompt: s(v, "question").into(),
                    reply: first(v, &["error_message", "answer", "progress"]).into(),
                    status: label(&status).into(),
                    elapsed: format!("{} 秒", s(v, "elapsed_seconds")).into(),
                    failed: status == "failed",
                    busy: status == "queued" || status == "running",
                    retry: status == "failed" && owner && actor.can(kind_permission(v)),
                    details: v["output"].as_object().is_some_and(|m| !m.is_empty()),
                }
            })
            .collect();
        let refs = self
            .drafts
            .get(&self.focus)
            .map(|r| {
                strings(
                    r.refs
                        .iter()
                        .map(|(_, name)| name.clone())
                        .chain(r.files.iter().map(|p| {
                            p.file_name()
                                .unwrap_or_default()
                                .to_string_lossy()
                                .to_string()
                        })),
                )
            })
            .unwrap_or_default();
        let busy = jobs.iter().any(|j| {
            matches!(code(&j["status"]), "queued" | "running")
                && matches!(
                    code(&j["kind"]),
                    "design" | "production" | "publish" | "share"
                )
        });
        let data = StudioData {
            mode: s(&self.data, "mode").into(),
            title: s(d, "name").into(),
            author: s(d, "author").into(),
            status: label(&s(d, "status")).into(),
            details: if current {
                usage_for(&d["usage"])
            } else {
                "历史版本 · 仅供预览和引用".into()
            }
            .into(),
            online: yes(&self.data, "runner_online"),
            mine: owner,
            editable: owner && actor.can("design"),
            can_create: actor.can("design"),
            can_use: actor.can("wallpaper"),
            has_workshop: actor.can("workshop"),
            can_publish: owner && actor.can("publish"),
            can_share: owner && actor.can("share"),
            can_recommend: owner && actor.can("recommend"),
            approved: d["approved_design_id"].is_string(),
            published: live && revision["id"] == d["live_revision_id"],
            is_public: yes(d, "is_public"),
            busy,
            preview: image.cloned().unwrap_or_default(),
            ready: image.is_some(),
            has_preview: revision["preview_asset_id"].is_string(),
            base: skin::number(d),
            recommendations: yes(&self.data, "recommendations_enabled"),
            revisions: strings(revs.iter().map(|r| {
                format!(
                    "R{} · {}  {}",
                    s(r, "number"),
                    label(&s(r, "stage")),
                    when(r)
                )
            })),
            revision: selected as i32,
            stage: s(revision, "stage").into(),
            current,
            design_names: strings(ids.iter().map(|r| s(r, "name"))),
            selected_design: ids
                .iter()
                .position(|r| r["id"] == self.focus)
                .unwrap_or_default() as i32,
            designs: model(designs),
            gallery: model(cards),
            turns: model(turns),
            references: refs,
            more: d["job_count"].as_u64().unwrap_or_default() > jobs.len() as u64,
            show_raw: self.asset(true)["id"].is_string(),
            ..Default::default()
        };
        ui.set_room_studio(data);
    }

    fn appearance(&self, actor: &Session, mode: DesktopMotion) -> Cmd {
        let prefs = &actor.appearance;
        let font = prefs["font_size"].as_str().unwrap_or("normal").to_owned();
        let density = prefs["density"].as_str().unwrap_or("compact").to_owned();
        let web_motion = prefs["motion"].as_str().unwrap_or("full").to_owned();
        let id = s(prefs, "theme_id");
        let id = if id.is_empty() {
            "mint-garden".into()
        } else {
            id
        };
        form(
            "外观设置",
            "字号和密度随账号同步。动画仅在本机生效，默认完整，遵循 Windows 动画设置。",
            "保存设置",
            vec![
                select(
                    "font",
                    "字号",
                    choices(&[("normal", "标准"), ("large", "大号")]),
                    &font,
                ),
                select(
                    "density",
                    "信息密度",
                    choices(&[("compact", "紧凑"), ("comfortable", "舒适")]),
                    &density,
                ),
                select(
                    "motion",
                    "本机动画",
                    choices(&[("full", "完整"), ("eco", "节能"), ("static", "静态")]),
                    mode.key(),
                ),
            ],
            move |f| {
                let selected = match f.string("motion").as_str() {
                    "full" => DesktopMotion::Full,
                    "eco" => DesktopMotion::Eco,
                    "static" => DesktopMotion::Still,
                    _ => return Err("请选择动画模式".into()),
                };
                let size = f.string("font");
                let spacing = f.string("density");
                if size == font && spacing == density {
                    return Ok(if selected == mode {
                        Cmd::None
                    } else {
                        Cmd::Applied {
                            shared: None,
                            motion: Some(selected),
                        }
                    });
                }
                // The appearance endpoint requires all four fields. A desktop
                // setting must never be copied into the account motion value.
                let motion = (selected != mode).then_some(selected);
                Ok(call(
                    Method::PUT,
                    "/api/me/appearance",
                    json!({"theme_id":id,"font_size":size,"density":spacing,"motion":web_motion}),
                    move |v| Cmd::Applied {
                        shared: Some(v["appearance"].clone()),
                        motion,
                    },
                ))
            },
        )
    }
    pub fn older(&mut self, ui: &Desk, actor: &Session, value: &V) {
        let mut list = arr(value, "items")
            .iter()
            .rev()
            .cloned()
            .collect::<Vec<_>>();
        list.append(&mut self.older);
        self.older = list;
        self.paint(ui, actor)
    }
    pub fn sent(&mut self, ui: &Desk, id: &str) -> Cmd {
        self.drafts.remove(&self.focus);
        self.drafts.remove(id);
        self.focus.clear();
        ui.set_artist(Default::default());
        design(id).go()
    }
    pub fn action(
        &mut self,
        ui: &Desk,
        key: &str,
        n: i32,
        actor: &Session,
        mode: DesktopMotion,
    ) -> Result<Cmd, String> {
        let idx = n as usize;
        let d = &self.data["design"];
        let owned = yes(d, "can_edit");
        let editable = owned && actor.can("design");
        let identifier = s(d, "id");
        let path = format!("{DESIGNS}/{identifier}");
        let revision = self.revision();
        let creating = self.data["mode"] == "new";
        let entry = match key {
            "refresh" => Cmd::Refresh(String::new()),
            "new" if actor.can("design") => gallery("new").go(),
            "mine" if actor.can("workshop") => studio().go(),
            "open" if actor.can("workshop") => design(&s(&self.data["items"][idx], "id")).go(),
            "appearance" if actor.can("wallpaper") => self.appearance(actor, mode),
            "system" | "public" | "owned" if actor.can("wallpaper") => gallery(key).go(),
            "ranking" | "history" if actor.can("workshop") => usage(key).go(),
            "mail" => save(
                Method::PUT,
                "/api/workshop/mail-preference",
                json!({"enabled":n==1}),
            ),
            "preview" | "choose" if actor.can("wallpaper") => {
                let t = self.gallery.get(idx).ok_or("请重新选择壁纸。")?.clone();
                if yes(&t, "missing") {
                    return Err("该作品已下线".into());
                }
                if key == "choose" && !yes(&t, "trial") {
                    let mut prefs = actor.appearance.clone();
                    if !prefs.is_object() {
                        prefs = json!({});
                    }
                    let body = json!({"theme_id":t["id"],"font_size":prefs["font_size"],"density":prefs["density"],"motion":prefs["motion"]});
                    confirm(
                        "确认使用壁纸",
                        format!(
                            "将「{}」设为当前账号的工作台外观，其他设备也会同步。",
                            s(&t, "name")
                        ),
                        "确认使用",
                        call(Method::PUT, "/api/me/appearance", body, |v| Cmd::Applied {
                            shared: Some(v["appearance"].clone()),
                            motion: None,
                        }),
                    )
                } else {
                    Cmd::Theme(t)
                }
            }
            "revision" => {
                self.chosen = s(&d["revisions"][idx], "id");
                self.paint(ui, actor);
                Cmd::None
            }
            "enlarge" | "raw" | "save" | "save-raw" => {
                let asset = self.asset(matches!(key, "raw" | "save-raw"));
                if !asset.is_object() {
                    return Err("当前版本还没有图片".into());
                }
                let url = format!("/api/workshop/assets/{}", s(asset, "id"));
                if key.starts_with("save") {
                    Cmd::Download(url, s(asset, "name"))
                } else {
                    Cmd::Preview(url, s(asset, "name"), true)
                }
            }
            "reference" if editable => {
                let id = s(self.asset(false), "id");
                let name = format!("R{} 预览", s(revision, "number"));
                let draft = self.drafts.entry(self.focus.clone()).or_default();
                if draft.files.len() + draft.refs.len() >= 5 {
                    return Err("每轮最多 5 张参考图".into());
                }
                if !draft.refs.iter().any(|v| v.0 == id) {
                    draft.refs.push((id, name));
                }
                self.paint(ui, actor);
                Cmd::None
            }
            "upload" if (creating || editable) && actor.can("design") => {
                use slint::ComponentHandle;
                let draft = self.drafts.entry(self.focus.clone()).or_default();
                if draft.files.len() + draft.refs.len() >= 5 {
                    return Err("每轮最多 5 张参考图".into());
                }
                if let Some(file) = crate::shell::choose_file(
                    crate::shell::handle(ui.window()).unwrap_or_default(),
                    None,
                ) {
                    if file.metadata().map_or(true, |m| m.len() > 12 * 1024 * 1024)
                        || !matches!(
                            file.extension()
                                .unwrap_or_default()
                                .to_string_lossy()
                                .to_ascii_lowercase()
                                .as_str(),
                            "png" | "jpeg" | "jpg" | "webp"
                        )
                    {
                        return Err("请选择 12 MB 以内的 PNG、JPEG 或 WebP 图片。".into());
                    }
                    if !draft.files.contains(&file) {
                        draft.files.push(file);
                    }
                }
                self.paint(ui, actor);
                Cmd::None
            }
            "remove" => {
                let draft = self.drafts.entry(self.focus.clone()).or_default();
                if idx < draft.refs.len() {
                    draft.refs.remove(idx);
                } else if idx - draft.refs.len() < draft.files.len() {
                    draft.files.remove(idx - draft.refs.len());
                }
                self.paint(ui, actor);
                Cmd::None
            }
            "send" if (creating || editable) && actor.can("design") => {
                let state = ui.get_artist();
                let prompt = state.prompt.trim().to_string();
                let title = state.name.trim().to_string();
                if ui.get_room_studio().busy {
                    return Err("请等待当前任务结束再发送。".into());
                }
                if creating && !(1..=60).contains(&title.chars().count()) {
                    return Err("作品名称限 1 至 60 个字。".into());
                }
                if (!creating && prompt.is_empty()) || prompt.chars().count() > 8000 {
                    return Err("请填写 1 至 8000 字的创作意见。".into());
                }
                let base = if creating {
                    s(
                        self.gallery
                            .get(state.base as usize)
                            .ok_or("请选择基础主题")?,
                        "id",
                    )
                } else {
                    String::new()
                };
                let draft = self.drafts.entry(self.focus.clone()).or_default();
                let fingerprint = format!(
                    "{title:?}{base:?}{prompt:?}{:?}{:?}{}",
                    draft.refs, draft.files, state.production
                );
                let token = draft
                    .retry
                    .as_ref()
                    .filter(|v| v.0 == fingerprint)
                    .map(|v| v.1.clone())
                    .unwrap_or_else(new_id);
                draft.retry = Some((fingerprint, token.clone()));
                Cmd::MakeDesign(Box::new(Submission {
                    key: token,
                    id: identifier,
                    name: title,
                    base,
                    prompt,
                    production: state.production && d["approved_design_id"].is_string(),
                    references: draft.refs.iter().map(|v| v.0.clone()).collect(),
                    files: draft.files.clone(),
                }))
            }
            "trial" | "use" if actor.can("wallpaper") => {
                let t = arr(&self.data, "themes")
                    .iter()
                    .find(|v| v["design_id"] == identifier && v["revision_id"] == revision["id"])
                    .ok_or("此版本尚未开放，请刷新后重新查看。")?;
                Cmd::Theme(t.clone())
            }
            "approve_design" | "publish" | "share" | "recommend" if owned => {
                let (needed, title, note) = match key {
                    "approve_design" => ("design", "确认设计", "锁定所选设计稿并进入制作。"),
                    "publish" => (
                        "publish",
                        "确认上线",
                        "上线当前制作版本。个人壁纸默认只有本人可见。",
                    ),
                    "share" => (
                        "share",
                        "公开分享",
                        "公开已上线的最终壁纸和预览，参考图和对话不会公开。",
                    ),
                    _ => (
                        "recommend",
                        "发送推荐邮件",
                        "向已订阅的用户发送这张已公开的壁纸推荐。",
                    ),
                };
                if !actor.can(needed) {
                    return Err("本账号未开放该动作。".into());
                }
                let rev = if matches!(key, "share" | "recommend") {
                    &d["live_revision_id"]
                } else {
                    &d["current_revision_id"]
                };
                if *rev != revision["id"] || !rev.is_string() {
                    return Err("请切到对应版本后再确认。".into());
                }
                confirm(
                    title,
                    note,
                    "确认",
                    save(
                        Method::POST,
                        format!("{path}/actions"),
                        json!({"action":key,"revision_id":rev,"idempotency_key":new_id()}),
                    ),
                )
            }
            "older" => get(
                format!("{path}/conversation?offset={}", self.jobs().len()),
                |v| Cmd::Older(v.clone()),
            ),
            "record" | "retry" => {
                let jobs = self.jobs();
                let j = jobs.get(idx).ok_or("请刷新记录")?;
                if key == "retry" && owned && actor.can(kind_permission(j)) {
                    confirm(
                        "重试此轮",
                        "保留历史记录，重新提交本轮任务。",
                        "重试",
                        save(
                            Method::POST,
                            format!("/api/workshop/jobs/{}/retry", s(j, "id")),
                            idempotent(),
                        ),
                    )
                } else {
                    read("生成详情", describe(&j["output"]))
                }
            }
            _ => return Err("此功能暂未开放。".into()),
        };
        Ok(entry)
    }
}
