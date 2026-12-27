#![windows_subsystem = "windows"]
mod admin;
mod alerts;
mod api;
mod assistants;
mod cards;
mod conversation;
mod daily;
mod motion;
mod pickers;
mod shell;
mod skills;
mod startup;
mod storage;
mod tasks;
mod update;
mod view;
mod workshop;

slint::include_modules!();
use alerts::{Role, Speaker, Watch};
use api::{Api, Error};
use serde_json::Value;
use slint::{ComponentHandle, Model};
use std::{
    collections::HashMap,
    path::PathBuf,
    rc::Rc,
    sync::mpsc::{Sender, channel},
    time::{Duration, Instant},
};
use storage::{Preferences, Session, Store, Vault};
use tokio::runtime::Runtime;
use view::*;
use windows::Win32::System::Com::{COINIT_APARTMENTTHREADED, CoInitializeEx};
use windows_sys::{
    Win32::UI::WindowsAndMessaging::{MB_ICONERROR, MessageBoxW},
    w,
};

const VERSION: &str = include_str!("../../VERSION");
#[cfg(not(feature = "local-fixture"))]
const CREDENTIAL: &str = "AutoDev.Workspace/auto.yangtaoer.com.cn";
#[cfg(feature = "local-fixture")]
const CREDENTIAL: &str = "AutoDev.Workspace/TestFixture";

type Reply<T> = Result<T, Error>;
type Id = isize;
enum Action {
    Login(String, String, bool),
    Auth(Reply<Session>, bool),
    Revoked(u64, bool),
    Pulse(u64, Reply<Value>),
    Page(Id, u64, Reply<Value>),
    Result(Id, u64, Reply<Value>),
    Preview(Id, u64, String, bool, Reply<Vec<u8>>),
    Progress(u64, usize, u64, Option<u64>),
    Finished(u64, usize, Reply<()>),
    Navigate(Id, i32),
    Tab(Id, i32, bool),
    Key(Id, &'static str),
    Report(Id, String, i32),
    Tool(Id, String),
    Compose(Id, bool),
    CopyLine(Id, i32),
    Composed(Id, u64, conversation::Response),
    Preference(Id, String, i32),
    SoundResult(Id, bool),
    Pick(Id, i32, bool),
    Filter(Id),
    Submit(Id),
    Close(Id),
    Show,
    Settings,
    Updates,
    Exit,
    OpenNotice,
    TaskbarCreated,
}

fn routes(admin: bool) -> Vec<(Nav, Page)> {
    let mut items = Vec::new();
    let mut add = |group: &str, icon: &str, page: Page| {
        items.push((
            Nav {
                title: page.name.clone().into(),
                icon: icon.into(),
                group: group.into(),
            },
            page,
        ))
    };
    add("研发交付", "\u{e80f}", tasks::home());
    add("", "\u{e9f9}", tasks::records());
    add("", "\u{e7b8}", tasks::releases());
    add("协作工具", "\u{e70f}", assistants::stories());
    add("", "\u{e823}", daily::today());
    add("", "\u{e8bd}", assistants::questions());
    if admin {
        add("运营管理", "\u{e8b7}", admin::projects());
        add("", "\u{e82d}", admin::experiences());
        add("", "\u{e9d2}", admin::analytics());
        add("平台管理", "\u{e716}", admin::users());
        add("", "\u{e9d9}", admin::models());
    }
    add("", "\u{e790}", workshop::studio());
    add("", "\u{e735}", skills::library());
    items
}

struct Surface {
    ui: Desk,
    hooked: bool,
    clock: motion::Clock,
    tabs: Vec<Page>,
    index: usize,
    panel: Panel,
    notebook: conversation::Notebook,
    report: daily::State,
    filtered: Vec<usize>,
    form: Option<Rc<Dialog>>,
    next: Option<Next>,
    seq: u64,
    pending: bool,
    due: Instant,
    dismiss: Option<Instant>,
    watcher: Option<(String, u64, Vec<Value>)>,
}
impl Surface {
    fn new(
        tx: &Sender<Action>,
        child: bool,
        placement: &std::path::Path,
    ) -> Result<(Id, Self), String> {
        let ui = Desk::new().map_err(|e| e.to_string())?;
        pickers::bind(&ui);
        ui.on_matches(|label, q| label.to_lowercase().contains(&q.trim().to_lowercase()));
        ui.set_secondary(child);
        ui.set_caption(shell::TITLE.into());
        ui.set_prefix(
            if cfg!(feature = "local-fixture") {
                "AutoDev QA · "
            } else {
                "AutoDev · "
            }
            .into(),
        );
        ui.set_version(VERSION.trim().into());
        if !child
            && let Ok(raw) = std::fs::read(placement)
            && let Ok([width, height, max]) = serde_json::from_slice::<[u32; 3]>(&raw)
        {
            ui.window().set_size(slint::PhysicalSize::new(
                width.clamp(800, 3840),
                height.clamp(520, 2160),
            ));
            ui.window().set_maximized(max == 1);
        }
        ui.show().map_err(|e| e.to_string())?;
        // Winit creates the Win32 handle only after the first event-loop resume.
        static NEXT_ID: std::sync::atomic::AtomicIsize = std::sync::atomic::AtomicIsize::new(1);
        let id = NEXT_ID.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
        let sender = tx.clone();
        ui.window().on_close_requested(move || {
            let _ = sender.send(Action::Close(id));
            slint::CloseRequestResponse::KeepWindowShown
        });
        let sender = tx.clone();
        ui.on_login(move |name, pw, save| {
            let _ = sender.send(Action::Login(name.to_string(), pw.to_string(), save));
        });
        let sender = tx.clone();
        ui.on_report(move |key, n| {
            let _ = sender.send(Action::Report(id, key.to_string(), n));
        });
        let sender = tx.clone();
        ui.on_tool(move |name| {
            let _ = sender.send(Action::Tool(id, name.to_string()));
        });
        let sender = tx.clone();
        ui.on_compose(move |file| {
            let _ = sender.send(Action::Compose(id, file));
        });
        let sender = tx.clone();
        ui.on_copy_line(move |i| {
            let _ = sender.send(Action::CopyLine(id, i));
        });
        let sender = tx.clone();
        ui.on_preference(move |name, value| {
            let _ = sender.send(Action::Preference(id, name.to_string(), value));
        });
        let sender = tx.clone();
        ui.on_filter(move |_| {
            let _ = sender.send(Action::Filter(id));
        });
        let sender = tx.clone();
        ui.on_submit(move || {
            let _ = sender.send(Action::Submit(id));
        });
        let sender = tx.clone();
        ui.on_navigate(move |n| {
            let _ = sender.send(Action::Navigate(id, n));
        });
        let sender = tx.clone();
        ui.on_run(move |n| {
            let _ = sender.send(Action::Pick(id, n, true));
        });
        let sender = tx.clone();
        ui.on_pick(move |n| {
            let _ = sender.send(Action::Pick(id, n, false));
        });
        let sender = tx.clone();
        ui.on_close_tab(move |n| {
            let _ = sender.send(Action::Tab(id, n, true));
        });
        let sender = tx.clone();
        ui.on_switch_tab(move |n| {
            let _ = sender.send(Action::Tab(id, n, false));
        });
        Ok((
            id,
            Self {
                ui,
                hooked: false,
                clock: motion::Clock::default(),
                tabs: vec![],
                index: 0,
                panel: Panel::new("", ""),
                notebook: conversation::Notebook::default(),
                report: daily::State::default(),
                filtered: vec![],
                form: None,
                next: None,
                seq: 0,
                pending: false,
                due: Instant::now(),
                dismiss: None,
                watcher: None,
            },
        ))
    }
    fn identity(&self, session: &Session) {
        self.ui.set_account(session.name.clone().into());
        self.ui
            .set_initial(session.name.chars().take(1).collect::<String>().into());
        self.ui.set_role(
            if session.admin {
                "管理员"
            } else {
                "项目经理"
            }
            .into(),
        );
        self.ui.set_signed_in(true);
        self.ui.set_nav(model(
            routes(session.admin)
                .into_iter()
                .map(|entry| entry.0)
                .collect(),
        ));
    }
    fn page(&self) -> &Page {
        &self.tabs[self.index]
    }
    fn message(&mut self, body: impl Into<String>) {
        self.ui.set_message(body.into().into());
        self.ui.set_has_link(false);
        self.dismiss = Some(Instant::now() + Duration::from_secs(8))
    }
    fn filter(&mut self) {
        let term = self.ui.get_search().trim().to_lowercase();
        self.filtered = self
            .panel
            .items
            .iter()
            .enumerate()
            .filter_map(|(i, (r, _))| {
                (term.is_empty()
                    || (r.kind != "section"
                        && [&r.title, &r.sub, &r.note, &r.badge, &r.stamp]
                            .iter()
                            .any(|s| s.to_lowercase().contains(&term))))
                .then_some(i)
            })
            .collect();
        // All three collections use one selection index so a filtered card opens the correct task.
        let (mut cards, mut steps, mut list) = (Vec::new(), Vec::new(), Vec::new());
        for (slot, &i) in self.filtered.iter().enumerate() {
            let mut entry = self.panel.items[i].0.clone();
            entry.slot = slot as i32;
            match entry.kind.as_str() {
                "active" => cards.push(entry),
                "step" => steps.push(entry),
                _ => list.push(entry),
            }
        }
        self.ui.set_cards(model(cards));
        self.ui.set_steps(model(steps));
        let page = if self.tabs.is_empty() {
            ""
        } else {
            self.page().name.as_str()
        };
        self.ui.set_card_groups(model(cards::groups(page, &list)));
        self.ui.set_rows(model(list));
        self.ui.set_empty(
            if term.is_empty() {
                self.panel.empty.clone()
            } else {
                "没有匹配的内容".into()
            }
            .into(),
        );
    }
    fn render(&mut self, panel: Panel) {
        if !self.tabs.is_empty()
            && panel.title != self.page().name
            && matches!(
                self.page().name.as_str(),
                "任务详情"
                    | "需求草稿"
                    | "项目会话"
                    | "作品详情"
                    | "项目信息"
                    | "发版详情"
                    | "识别项目"
                    | "经验详情"
                    | "审阅草稿"
                    | "自主项目"
            )
        {
            let tab = &mut self.tabs[self.index];
            if !panel.title.is_empty() {
                // Leave route identity stable. Renaming a draft or conversation must
                // also refresh its tab, including after a polling response.
                let caption = if tab.name == "需求草稿" || tab.name == "审阅草稿" {
                    panel
                        .title
                        .split_once('】')
                        .map(|(_, t)| t.trim())
                        .filter(|t| !t.is_empty())
                        .unwrap_or(&panel.title)
                } else {
                    &panel.title
                };
                tab.caption = caption.chars().take(24).collect();
            }
            self.ui
                .set_tabs(strings(self.tabs.iter().map(Page::tab_label)));
        }
        self.ui.set_dashboard(panel.layout == Layout::Dashboard);
        self.ui
            .set_settings(!self.tabs.is_empty() && self.page().path == "local:settings");
        self.ui.set_ledger(panel.layout == Layout::Ledger);
        self.ui.set_detail(panel.layout == Layout::Detail);
        self.ui.set_state_label(panel.status.clone().into());
        self.ui.set_state_tone(panel.tone);
        self.ui.set_heading(panel.title.clone().into());
        self.ui.set_subtitle(panel.subtitle.clone().into());
        self.ui.set_stats(model(panel.stats.clone()));
        self.ui.set_days(model(panel.days.clone()));
        self.ui.set_peak(
            panel
                .days
                .iter()
                .map(|d| d.created.max(d.delivered).max(d.failed))
                .max()
                .unwrap_or(1)
                .max(1),
        );
        self.ui.set_buttons(strings(
            panel.buttons.iter().map(|(label, _)| label.clone()),
        ));
        self.panel = panel;
        self.filter();
    }
    fn close_form(&mut self) {
        self.ui.invoke_cancel_picker();
        self.form = None;
        self.ui.set_dialog_title("".into());
        self.ui.set_fields(model(vec![]));
        self.ui.set_preview(Default::default());
        self.ui.set_show_image(false);
        self.message("");
    }
    fn dialog(&mut self, d: Rc<Dialog>) {
        self.close_form();
        self.ui.set_dialog_note(d.note.clone().into());
        self.ui.set_commit_label(d.commit.clone().into());
        self.ui.set_destructive(d.danger);
        self.ui
            .set_fields(model(d.fields.iter().map(|i| i.data.clone()).collect()));
        self.ui.set_dialog_title(d.title.clone().into());
        self.form = Some(d);
    }
    fn answer(&self) -> Result<Cmd, String> {
        let Some(form) = &self.form else {
            return Ok(Cmd::None);
        };
        let mut values = HashMap::new();
        for (field, data) in form.fields.iter().zip(self.ui.get_fields().iter()) {
            let value = match data.kind.as_str() {
                "bool" => data.checked.to_string(),
                "choice" => field
                    .values
                    .get(data.choice as usize)
                    .cloned()
                    .unwrap_or_default(),
                _ => data.value.to_string(),
            };
            values.insert(field.key.clone(), value);
        }
        (form.apply)(&Answers(values))
    }
}
struct Download {
    path: PathBuf,
    progress: String,
    done: bool,
    worker: tokio::task::AbortHandle,
}

struct App {
    updater: update::Center,
    runtime: Runtime,
    tx: Sender<Action>,
    windows: HashMap<Id, Surface>,
    main: Id,
    tray: Option<shell::Tray>,
    start_hidden: bool,
    api: Api,
    session: Option<Session>,
    vault: Vault,
    store: Store,
    prefs: Preferences,
    epoch: u64,
    offline: bool,
    pulse_at: Instant,
    probing: bool,
    downloads: Vec<Download>,
    speaker: Speaker,
    watch: Watch,
    notice: Option<String>,
    placement: PathBuf,
}
impl App {
    fn spawn<T: Send + 'static>(
        &self,
        work: impl std::future::Future<Output = T> + Send + 'static,
        done: impl FnOnce(T) -> Action + Send + 'static,
    ) -> tokio::task::AbortHandle {
        let sender = self.tx.clone();
        self.runtime
            .spawn(async move {
                let _ = sender.send(done(work.await));
            })
            .abort_handle()
    }
    fn login(&mut self, result: Reply<Session>, restoring: bool) {
        let win = self.windows.get_mut(&self.main).unwrap();
        win.ui.set_busy(false);
        win.ui.invoke_clear_password();
        let mut offline = false;
        let mut session = match result {
            Ok(s) => s,
            Err(Error::Offline)
                if restoring && self.session.as_ref().is_some_and(Session::offline_allowed) =>
            {
                offline = true;
                self.session.clone().unwrap()
            }
            Err(error) => {
                if matches!(error, Error::Unauthorized) {
                    self.vault.clear();
                    self.store.purge();
                }
                self.session = None;
                if restoring && let Some(hwnd) = shell::handle(win.ui.window()) {
                    shell::visible(hwnd, true);
                }
                self.start_hidden = false;
                win.message(error.text());
                return;
            }
        };
        let save_failed = !offline && !self.vault.save(&session);
        if save_failed {
            session.remembered = false;
            self.vault.clear();
            self.store.purge();
        }
        self.epoch += 1;
        self.offline = offline;
        self.prefs = self.store.prefs(&session.scope());
        self.api = self.api.authenticated(&session);
        self.session = Some(session);
        self.init_surface(self.main);
        self.go(self.main, tasks::home());
        if save_failed {
            w_message(
                &mut self.windows,
                self.main,
                "Windows 凭据管理器不可用，本次仅临时登录。",
            );
        }
        self.pulse_at = Instant::now();
    }
    fn init_surface(&self, id: Id) {
        let w = &self.windows[&id];
        w.identity(self.session.as_ref().unwrap());
        self.updater.paint(&w.ui);
        w.ui.set_offline(self.offline);
        w.ui.set_compact_menu(self.prefs.compact_menu);
        w.ui.set_rail(color(&self.prefs.color));
    }
    fn clear(&mut self, reason: &str) {
        self.epoch += 1;
        self.session = None;
        self.probing = false;
        self.api = Api::new();
        self.notice = None;
        self.watch = Watch::default();
        self.speaker = Speaker::default();
        self.prefs = Preferences::default();
        self.offline = false;
        for d in self.downloads.drain(..) {
            d.worker.abort()
        }
        self.windows.retain(|id, w| {
            if *id != self.main {
                let _ = w.ui.hide();
                false
            } else {
                true
            }
        });
        let w = self.windows.get_mut(&self.main).unwrap();
        w.seq += 1;
        w.pending = false;
        w.watcher = None;
        w.notebook.cleared(&w.ui);
        w.report = Default::default();
        daily::State::reset(&w.ui);
        w.tabs.clear();
        w.next = None;
        w.close_form();
        w.render(Panel::new("", ""));
        w.ui.set_search("".into());
        w.ui.set_sending(false);
        w.ui.set_busy(false);
        w.ui.set_signed_in(false);
        w.ui.set_account("".into());
        w.ui.set_tabs(model(vec![]));
        w.ui.set_nav(model(vec![]));
        self.store.purge();
        if self.vault.clear() {
            w.message(reason)
        } else {
            w.message("系统未能删除凭据，请检查 Windows 凭据管理器。")
        }
        shell::visible(
            shell::handle(self.windows[&self.main].ui.window()).unwrap_or_default(),
            true,
        );
    }
    fn go(&mut self, id: Id, page: Page) {
        let w = self.windows.get_mut(&id).unwrap();
        let page =
            if page.name == "每日填报" && page.path == "/api/daily" && w.report.unsaved(&w.ui) {
                w.tabs
                    .iter()
                    .find(|p| p.name == "每日填报")
                    .cloned()
                    .unwrap_or(page)
            } else {
                page
            };
        let family = conversation::Family::parse(&page.path);
        if let Some(pos) = w.tabs.iter().position(|t| {
            t.path == page.path
                || (matches!(page.name.as_str(), "每日填报" | "填报历史" | "交付记录")
                    && t.name == page.name)
                || (family.is_some() && conversation::Family::parse(&t.path) == family)
        }) {
            w.tabs[pos] = page;
            w.index = pos
        } else {
            let max = if id == self.main { 5 } else { 3 };
            if w.tabs.len() == max {
                w.tabs.remove(if id == self.main { 1 } else { 0 });
            }
            w.tabs.push(page);
            w.index = w.tabs.len() - 1;
        }
        self.select(id);
    }
    fn select(&mut self, id: Id) {
        self.stop_watcher(id);
        let w = self.windows.get_mut(&id).unwrap();
        w.close_form();
        let path = w.page().path.clone();
        w.ui.set_chat_menu(false);
        w.ui.set_in_chat(conversation::Family::parse(&path).is_some());
        w.notebook.select(&w.ui, &path);
        w.ui.set_search("".into());
        w.ui.invoke_top();
        w.ui.set_tabs(strings(w.tabs.iter().map(Page::tab_label)));
        w.ui.set_tab(w.index as i32);
        let nav = routes(self.session.as_ref().unwrap().admin);
        w.ui.set_selected(
            nav.iter()
                .position(|(n, _)| {
                    n.title == w.page().name
                        || (w.page().name == "填报历史" && n.title == "每日填报")
                        || match conversation::Family::parse(&path) {
                            Some(
                                conversation::Family::Story | conversation::Family::StoryReview,
                            ) => n.title == "需求助手",
                            Some(_) => n.title == "系统问答",
                            None => false,
                        }
                })
                .map_or(-1, |i| i as i32),
        );
        let keep = w.page().name == "每日填报" && w.report.keep(&w.ui, &path);
        w.ui.set_daily(keep);
        w.render(Panel::new(&w.page().name, ""));
        if keep {
            w.seq += 1;
            w.pending = false;
            w.ui.set_busy(false);
            return;
        }
        self.load(id, true);
    }
    fn load(&mut self, id: Id, show: bool) {
        let w = self.windows.get_mut(&id).unwrap();
        if w.tabs.is_empty() || w.next.is_some() {
            return;
        }
        w.seq += 1;
        let seq = w.seq;
        let page = w.page().clone();
        w.due = Instant::now() + Duration::from_secs(page.interval.max(1));
        w.pending = false;
        if page.path.starts_with("local:") {
            w.ui.set_busy(false);
            self.local(id, &page.path);
            return;
        }
        if self.offline {
            w.ui.set_busy(false);
            self.cached(id);
            return;
        }
        w.ui.set_busy(show);
        w.pending = true;
        let api = self.api.clone();
        self.spawn(
            async move { conversation::fetch(&api, &page.path, show).await },
            move |r| Action::Page(id, seq, r),
        );
    }
    fn cached(&mut self, id: Id) {
        let w = self.windows.get_mut(&id).unwrap();
        w.ui.set_room(ChatData::default());
        let session = self.session.as_ref().unwrap();
        let page = w.page().clone();
        if let Some((saved, v)) = self.store.read(session, &page.path) {
            if page.name == "每日填报" {
                w.report.show(&w.ui, &page.path, &v);
            }
            let mut p = (page.draw)(&v, session);
            p.subtitle = format!(
                "{} 分钟前同步    ·    {}",
                storage::now().saturating_sub(saved) / 60,
                p.subtitle
            );
            w.render(p);
        } else {
            let mut p = Panel::new(&page.name, "暂时无法访问服务端");
            p.empty = "此页面没有可用的离线快照，连接恢复后可查看。".into();
            w.render(p)
        }
    }
    fn connectivity(&mut self, offline: bool) {
        if self.offline == offline {
            return;
        }
        self.offline = offline;
        for w in self.windows.values_mut() {
            w.ui.set_offline(offline);
            if !offline {
                w.due = Instant::now();
            }
        }
    }
    fn local(&mut self, id: Id, path: &str) {
        let mut p = match path {
            "local:downloads" => downloads(&self.downloads),
            "local:settings" => {
                self.paint_settings();
                admin::settings()
            }
            _ => Panel::new("实时输出", "离开本页时自动解除订阅"),
        };
        if path == "local:watch" {
            if let Some((_, _, events)) = &self.windows[&id].watcher {
                for e in events.iter().rev() {
                    p.block(
                        first(e, &["kind", "type"]),
                        first(e, &["text", "message", "content"]),
                    );
                }
            }
            p.empty = "正在等待新的 DevCore 输出…".into();
        }
        self.windows.get_mut(&id).unwrap().render(p)
    }
    fn stop_watcher(&mut self, id: Id) {
        if let Some((url, _, _)) = self.windows.get_mut(&id).and_then(|w| w.watcher.take()) {
            let api = self.api.clone();
            self.runtime.spawn(async move {
                let _ = api
                    .send(
                        reqwest::Method::POST,
                        format!("{url}/stop"),
                        Value::Null,
                        None,
                    )
                    .await;
            });
        }
    }
    fn command(&mut self, id: Id, cmd: Cmd) {
        if !self.windows.contains_key(&id) {
            return;
        }
        let w = self.windows.get_mut(&id).unwrap();
        if w.next.is_some() {
            return;
        }
        match cmd {
            Cmd::None => w.close_form(),

            Cmd::Report(key, data) => {
                w.close_form();
                match w.report.receive(&w.ui, key, &data) {
                    Ok(next) => self.command(id, next),
                    Err(e) => w.message(e),
                }
            }
            Cmd::Refresh(msg) => {
                w.close_form();
                self.load(id, true);
                self.windows.get_mut(&id).unwrap().message(msg);
            }
            Cmd::Page(page) => self.go(id, page),
            Cmd::Form(d) => w.dialog(d),
            Cmd::Tool(name) => self.tool(id, name),
            Cmd::Website(url) => {
                if let Ok(link) = url::Url::parse(&url) {
                    shell::browser(&link)
                }
            }
            Cmd::Folder(path) => shell::folder(&path),
            Cmd::Theme(hex) => {
                self.prefs.color = hex;
                self.update_prefs(id)
            }
            Cmd::CancelDownload(n) => {
                if let Some(d) = self.downloads.get_mut(n) {
                    d.worker.abort();
                    d.done = true;
                    d.progress = "已取消".into();
                }
                self.render_downloads();
            }
            _ if self.offline => w.message("离线时只能查看缓存，连接恢复后请重新操作。"),
            Cmd::Call(call) => {
                let file = if call.upload {
                    let Some(f) =
                        shell::choose_file(shell::handle(w.ui.window()).unwrap_or_default(), None)
                    else {
                        return;
                    };
                    Some(f)
                } else {
                    None
                };
                w.seq += 1;
                let seq = w.seq;
                w.pending = false;
                w.ui.set_busy(true);
                w.ui.set_sending(true);
                w.next = Some(call.next.clone());
                let api = self.api.clone();
                let (method, path, body) =
                    (call.method.clone(), call.path.clone(), call.body.clone());
                self.spawn(
                    async move {
                        if method == reqwest::Method::GET {
                            api.get(&path).await
                        } else {
                            api.send(method, path, body, file).await
                        }
                    },
                    move |res| Action::Result(id, seq, res),
                );
            }
            Cmd::Watch(request) => {
                let path = format!("/api/requests/{request}/devcore-watch");
                self.command(
                    id,
                    post(format!("{path}/start"), Value::Null, move |v| {
                        Cmd::StartWatch(
                            format!("{path}/{}", s(v, "watcher_id")),
                            v["cursor"].as_u64().unwrap_or_default(),
                        )
                    }),
                )
            }
            Cmd::StartWatch(path, cursor) => {
                self.go(id, local_page("实时输出", "local:watch"));
                self.windows.get_mut(&id).unwrap().watcher = Some((path, cursor, vec![]));
            }
            Cmd::Download(source, name) => {
                let Some(path) = shell::choose_file(
                    shell::handle(w.ui.window()).unwrap_or_default(),
                    Some(&name),
                ) else {
                    return;
                };
                if path.exists() {
                    w.message("文件已经存在，请选择新名称。");
                    return;
                }
                let (epoch, index) = (self.epoch, self.downloads.len());
                let api = self.api.clone();
                let sender = self.tx.clone();
                let target = path.clone();
                let worker = self.spawn(
                    async move {
                        api.download(source, target, move |bytes, total| {
                            let _ = sender.send(Action::Progress(epoch, index, bytes, total));
                        })
                        .await
                    },
                    move |result| Action::Finished(epoch, index, result),
                );
                self.downloads.push(Download {
                    path,
                    progress: "正在连接…".into(),
                    done: false,
                    worker,
                });
                w_message(&mut self.windows, id, "开始下载，可在下载中心查看进度。");
                self.render_downloads();
            }
            Cmd::Preview(path, name, image) => {
                let seq = w.seq;
                let api = self.api.clone();
                w.message("正在打开预览…");
                self.spawn(async move { api.preview(&path).await }, move |r| {
                    Action::Preview(id, seq, name, image, r)
                });
            }
        }
    }
    fn paint_settings(&self) {
        use startup::Mode;
        let registration = startup::read();
        let mode = registration.unwrap_or_default();
        let prefs = &self.prefs;
        let settings = DesktopOptions {
            registered: mode != Mode::Off,
            hidden: mode == Mode::Tray,
            startup_error: registration.err().unwrap_or_default().into(),
            has_tray: self.tray.is_some(),
            tray: prefs.tray,
            popup: prefs.popup,
            sound: prefs.sound,
            voice: prefs.voice,
            volume: prefs.volume.min(100).into(),
            quiet: prefs.quiet_nights,
            reduce: prefs.reduced_motion,
        };
        for w in self.windows.values() {
            w.ui.set_options(settings.clone());
        }
    }
    fn preference(&mut self, id: Id, key: &str, value: i32) {
        use startup::Mode;
        let Some(w) = self.windows.get_mut(&id) else {
            return;
        };
        let Some(session) = self.session.as_ref() else {
            return;
        };
        if w.tabs.is_empty() || w.page().path != "local:settings" || w.form.is_some() {
            return;
        }
        let enabled = value != 0;
        if key == "startup" || key == "hidden" {
            let result = match key {
                "startup" => startup::set(if enabled { Mode::Window } else { Mode::Off }),
                _ if startup::read().is_ok_and(|m| m != Mode::Off) && self.tray.is_some() => {
                    startup::set(if enabled { Mode::Tray } else { Mode::Window })
                }
                _ => Err("请先开启自启动，并确认系统托盘可用。"),
            };
            if let Err(reason) = result {
                w.message(reason);
            }
            self.paint_settings();
            return;
        }
        let mut prefs = self.prefs.clone();
        match key {
            "sound" => prefs.sound = enabled,
            "quiet" => prefs.quiet_nights = enabled,
            "volume" => prefs.volume = value.clamp(0, 100) as u8,
            "popup" => prefs.popup = enabled,
            "voice" => prefs.voice = enabled,
            "reduce" => prefs.reduced_motion = enabled,
            "tray" if self.tray.is_some() => prefs.tray = enabled,
            _ => return,
        }
        if self.store.save_prefs(&session.scope(), &prefs) {
            self.prefs = prefs;
        } else {
            w.message("保存失败，请检查本机存储空间和权限。");
        }
        self.paint_settings();
    }
    fn update_prefs(&mut self, id: Id) {
        let saved = self
            .store
            .save_prefs(&self.session.as_ref().unwrap().scope(), &self.prefs);
        for w in self.windows.values() {
            w.ui.set_rail(color(&self.prefs.color))
        }
        self.command(
            id,
            Cmd::Refresh(
                if saved {
                    "偏好已保存"
                } else {
                    "偏好仅在本次运行期间有效"
                }
                .into(),
            ),
        )
    }
    fn render_downloads(&mut self) {
        for w in self.windows.values_mut() {
            if !w.tabs.is_empty() && w.page().path == "local:downloads" {
                w.render(downloads(&self.downloads))
            }
        }
    }
    fn tool(&mut self, id: Id, key: &str) {
        let Some(w) = self.windows.get_mut(&id) else {
            return;
        };
        if w.ui.get_picking() {
            if key == "cancel" {
                w.ui.invoke_cancel_picker();
            }
            return;
        }
        if key == "menu" {
            if w.ui.get_in_chat() {
                w.ui.set_chat_menu(!w.ui.get_chat_menu());
            } else if let Some(session) = &self.session {
                self.prefs.compact_menu = !self.prefs.compact_menu;
                w.ui.set_compact_menu(self.prefs.compact_menu);
                if !self.store.save_prefs(&session.scope(), &self.prefs) {
                    w.message("此设备未能保存菜单偏好");
                }
            }
            return;
        }
        if key == "updates" && w.form.is_none() {
            self.updater.paint(&w.ui);
            w.ui.set_update_error("".into());
            w.ui.set_update_open(true);
            return;
        }
        if w.ui.get_update_open() {
            if matches!(key, "cancel" | "updates-close") {
                w.ui.set_update_open(false)
            }
            if key == "update-action" {
                let blocked = self.windows.values().any(|window| {
                    window.form.is_some() || window.next.is_some() || window.ui.get_busy()
                }) || self.downloads.iter().any(|d| !d.done);
                self.windows[&id].ui.set_update_error("".into());
                match self.updater.act(&self.runtime, blocked) {
                    Ok(true) => self.exit(),
                    Err(e) => self.windows[&id].ui.set_update_error(e.into()),
                    _ => {}
                }
            }
            return;
        }
        if !w.ui.get_signed_in() {
            return;
        }
        if key == "dismiss" {
            w.message("");
            return;
        }
        if w.next.is_some() {
            return;
        }
        if key == "cancel" {
            w.close_form();
            return;
        }
        if (w.form.is_some() || w.ui.get_show_image()) && !matches!(key, "logout-now" | "exit-now")
        {
            return;
        }
        match key {
            "notice" => {
                if let Some(task) = self.notice.as_ref() {
                    self.go(id, tasks::detail(task))
                }
            }
            "new" => self.command(id, tasks::new_task(String::new())),
            "downloads" => self.go(id, local_page("下载中心", "local:downloads")),
            "settings" => self.go(id, local_page("桌面设置", "local:settings")),
            "home" => self.go(id, tasks::home()),
            "records" => self.go(id, tasks::records()),
            "refresh" if w.ui.get_daily() && w.report.unsaved(&w.ui) => self.command(
                id,
                confirm(
                    "刷新日报",
                    "要丢弃未保存的修改并重新读取此日报吗？",
                    "丢弃并刷新",
                    Cmd::Refresh("正在重新读取日报".into()),
                ),
            ),
            "refresh" => {
                self.pulse_at = Instant::now();
                self.load(id, true);
            }
            "search" if !w.ui.get_settings() => w.ui.invoke_focus_search(),
            "cycle" => {
                w.index = (w.index + 1) % w.tabs.len();
                self.select(id)
            }
            "close" => {
                let i = w.index as i32;
                self.handle(Action::Tab(id, i, true))
            }
            "chime" | "preview" if self.prefs.volume == 0 => {
                w.message("提醒音量为零，请先调高音量。")
            }
            "chime" => {
                let tx = self.tx.clone();
                let volume = self.prefs.volume;
                self.runtime.spawn_blocking(move || {
                    let _ = tx.send(Action::SoundResult(id, alerts::chime(volume)));
                });
            }
            "preview" => match self
                .speaker
                .say("中文语音已就绪，任务有进展时会提醒你。", self.prefs.volume)
            {
                Ok(_) => w.message("已请求系统播放中文语音。"),
                Err(_) => w.message("请在 Windows 语言设置中安装简体中文语音包。"),
            },
            "detach" => {
                let page = w.page().clone();
                if page.path == "local:watch" {
                    w.message("实时输出仅在原窗口订阅。");
                    return;
                }
                match Surface::new(&self.tx, true, &self.placement) {
                    Ok((key, new)) => {
                        self.windows.insert(key, new);
                        self.init_surface(key);
                        self.go(key, page)
                    }
                    Err(e) => w_message(&mut self.windows, id, e),
                }
            }
            "logout" => w.dialog(confirm_dialog(
                "退出登录",
                "将清除本机登录状态和离线任务缓存，未完成的下载会停止。",
                "退出登录",
                "logout-now",
            )),
            "logout-now" => {
                let api = self.api.clone();
                self.clear("本机已退出，正在撤销服务端会话…");
                let epoch = self.epoch;
                self.spawn(
                    async move {
                        let result = tokio::time::timeout(
                            Duration::from_secs(8),
                            api.send(
                                reqwest::Method::POST,
                                "/api/auth/logout".into(),
                                Value::Null,
                                None,
                            ),
                        )
                        .await;
                        matches!(result, Ok(Ok(_) | Err(Error::Unauthorized)))
                    },
                    move |done| Action::Revoked(epoch, done),
                );
            }
            "exit-now" => self.exit(),
            _ => {}
        }
    }
    fn tick(&mut self) {
        if self.updater.tick(&self.runtime) {
            if let Some(tray) = &self.tray {
                tray.set_update(self.updater.target());
            }
            for w in self.windows.values() {
                self.updater.paint(&w.ui);
            }
        }
        let frame_time = Instant::now();
        for (&id, w) in &mut self.windows {
            w.clock
                .advance(&w.ui, frame_time, self.prefs.reduced_motion);
            if !w.hooked
                && let Some(hwnd) = shell::handle(w.ui.window())
            {
                if id == self.main {
                    self.tray = shell::Tray::new(hwnd, self.tx.clone());
                    if let Some(tray) = &self.tray {
                        tray.set_update(self.updater.target());
                    }
                    if self.start_hidden {
                        self.start_hidden = false;
                        shell::visible(hwnd, self.tray.is_none());
                    }
                } else {
                    shell::hook_child(hwnd)
                }
                w.hooked = true;
            }
        }
        let now = Instant::now();
        if self.offline
            && self
                .session
                .as_ref()
                .is_some_and(|s| s.remembered && !s.offline_allowed())
        {
            self.clear("离线权限已过期，请联网登录。");
            return;
        }
        let ids = self.windows.keys().copied().collect::<Vec<_>>();
        for id in ids {
            let w = self.windows.get_mut(&id).unwrap();
            if w.dismiss.is_some_and(|due| now >= due) {
                w.ui.set_message("".into());
                w.dismiss = None;
            }
            if !w.ui.get_signed_in()
                || w.tabs.is_empty()
                || w.next.is_some()
                || w.pending
                || w.ui.get_picking()
                || w.form.is_some()
            {
                continue;
            }
            if w.ui.get_daily() && !self.offline && !w.ui.get_update_open() {
                if let Some(cmd) = w.report.tick(&w.ui, now) {
                    self.command(id, cmd);
                }
                continue;
            }
            if now < w.due {
                continue;
            }
            if let Some((url, cursor, _)) = &w.watcher {
                let path = format!("{url}?after={cursor}");
                let seq = w.seq;
                w.pending = true;
                w.due = now + Duration::from_secs(2);
                let api = self.api.clone();
                self.spawn(async move { api.get(&path).await }, move |r| {
                    Action::Page(id, seq, r)
                });
            } else if w.page().interval > 0 && !self.offline {
                self.load(id, false)
            }
        }
        if !self.windows[&self.main].ui.get_signed_in() || self.probing || now < self.pulse_at {
            return;
        }
        self.pulse_at = now + Duration::from_secs(15);
        self.probing = true;
        let api = self.api.clone();
        let epoch = self.epoch;
        self.spawn(
            async move { api.get("/api/desktop/pulse").await },
            move |r| Action::Pulse(epoch, r),
        );
    }

    fn pulse(&mut self, response: Reply<Value>) {
        self.probing = false;
        let data = match response {
            Ok(d) => d,
            Err(Error::Unauthorized) => {
                self.clear("登录已失效，请重新登录。");
                return;
            }
            Err(_) => {
                self.connectivity(true);
                return;
            }
        };
        let changed = self.offline;
        self.connectivity(false);
        let Some(session) = self.session.as_mut() else {
            return;
        };
        if data["account"] != session.id
            || data["role"] != if session.admin { "admin" } else { "pm" }
        {
            self.clear("账号权限已变更，请重新登录。");
            return;
        }
        if changed || storage::now().saturating_sub(session.last_online) > 3600 {
            session.last_online = storage::now();
            if session.remembered {
                self.vault.save(session);
            }
        }
        let server = s(&data, "version");
        if !server.is_empty() {
            let label = if server == VERSION.trim() {
                server
            } else {
                format!("本机 {}   ·   平台 {server}", VERSION.trim())
            };
            for w in self.windows.values() {
                w.ui.set_version(label.clone().into());
            }
        }
        let role = if session.admin { Role::Admin } else { Role::Pm };
        if let Ok(tasks) = serde_json::from_value(data["tasks"].clone())
            && let Some(notice) = self.watch.update(session.id, role, tasks)
        {
            if self.prefs.popup {
                self.notice = Some(notice.task);
                let target = self.windows.keys().copied().find(|id| {
                    shell::handle(self.windows[id].ui.window()).is_some_and(shell::foreground)
                });
                if target.is_none()
                    && let Some(tray) = &self.tray
                {
                    tray.notify(&notice.text)
                }
                let w = self.windows.get_mut(&target.unwrap_or(self.main)).unwrap();
                w.message(&notice.text);
                w.ui.set_has_link(true);
            }
            use chrono::Timelike;
            let audible = self.prefs.audible(chrono::Local::now().hour());
            let volume = self.prefs.volume;
            if audible && self.prefs.sound {
                self.runtime.spawn_blocking(move || alerts::chime(volume));
            }
            if audible && self.prefs.voice && self.speaker.say(&notice.text, volume).is_err() {
                w_message(
                    &mut self.windows,
                    self.main,
                    "未找到中文语音，请在 Windows 中安装简体中文语音包。",
                )
            }
        }
        if changed {
            for id in self.windows.keys().copied().collect::<Vec<_>>() {
                if self.windows[&id].form.is_none() && !self.windows[&id].pending {
                    self.load(id, true);
                }
            }
        }
    }
    fn exit(&mut self) {
        let w = self.windows[&self.main].ui.window();
        let size = w.size();
        if !w.is_minimized() {
            let _ = std::fs::write(
                &self.placement,
                format!(
                    "[{},{},{}]",
                    size.width,
                    size.height,
                    w.is_maximized() as u32
                ),
            );
        }
        for id in self.windows.keys().copied().collect::<Vec<_>>() {
            self.stop_watcher(id);
        }
        if self.session.as_ref().is_some_and(|s| !s.remembered) {
            let api = self.api.clone();
            self.runtime.block_on(async {
                let _ = tokio::time::timeout(
                    Duration::from_secs(3),
                    api.send(
                        reqwest::Method::POST,
                        "/api/auth/logout".into(),
                        Value::Null,
                        None,
                    ),
                )
                .await;
            });
        }
        self.tray.take();
        let _ = slint::quit_event_loop();
    }
    fn handle(&mut self, event: Action) {
        match event {
            Action::Login(name, password, save) => {
                let w = self.windows.get_mut(&self.main).unwrap();
                if w.ui.get_busy() || w.ui.get_signed_in() {
                    return;
                }
                if name.trim().is_empty() || password.is_empty() {
                    w.message("请填写用户名和密码");
                    return;
                }
                w.ui.set_busy(true);
                w.message("");
                let api = self.api.clone();
                self.spawn(async move { api.login(name, password, save).await }, |r| {
                    Action::Auth(r, false)
                });
            }
            Action::Revoked(epoch, ok) => {
                if epoch == self.epoch && !self.windows[&self.main].ui.get_busy() {
                    w_message(
                        &mut self.windows,
                        self.main,
                        if ok {
                            "已退出登录"
                        } else {
                            "本机已退出，连接中断，服务端会话可能尚未撤销。"
                        },
                    );
                }
            }
            Action::Auth(r, restore) => self.login(r, restore),
            Action::Pulse(epoch, r) if epoch == self.epoch => self.pulse(r),
            Action::Page(id, seq, r) => {
                let Some(w) = self.windows.get_mut(&id).filter(|w| w.seq == seq) else {
                    return;
                };
                w.ui.set_busy(false);
                w.pending = false;
                match r {
                    Err(Error::Unauthorized) => self.clear("登录已失效，请重新登录。"),
                    Err(Error::Offline) => {
                        self.connectivity(true);
                        self.cached(id);
                    }
                    Err(e) => {
                        if w.watcher.is_some() {
                            self.stop_watcher(id)
                        }
                        let w = self.windows.get_mut(&id).unwrap();
                        let message = e.text();
                        w.ui.set_room(ChatData::default());
                        w.render(Panel::new(&w.page().name, &message));
                        w.message(message)
                    }
                    Ok(data) => {
                        if let Some((_, cursor, events)) = &mut w.watcher {
                            *cursor = data["cursor"].as_u64().unwrap_or(*cursor);
                            events.extend(arr(&data, "events").iter().cloned());
                            if events.len() > 160 {
                                events.drain(..events.len() - 160);
                            }
                            self.local(id, "local:watch");
                        } else if let Some(session) = &self.session {
                            self.store.save(session, &w.page().path, &data);
                            let mut panel = (w.page().draw)(&data, session);
                            let path = w.page().path.clone();
                            if w.page().name == "每日填报" {
                                w.report.show(&w.ui, &path, &data);
                            }
                            if let Some(interval) =
                                w.notebook.show(&w.ui, &path, &mut panel, &data, session)
                            {
                                w.tabs[w.index].interval = interval;
                                w.due = Instant::now() + Duration::from_secs(interval);
                            }
                            w.render(panel);
                        }
                    }
                }
            }
            Action::Result(id, seq, r) => {
                let Some(w) = self.windows.get_mut(&id).filter(|w| w.seq == seq) else {
                    return;
                };
                let Some(next) = w.next.take() else { return };
                w.ui.set_busy(false);
                w.ui.set_sending(false);
                match r {
                    Ok(data) => {
                        w.close_form();
                        self.command(id, next(&data))
                    }
                    Err(Error::Unauthorized) => self.clear("登录已失效，请重新登录。"),
                    Err(e) => w.message(e.text()),
                }
            }
            Action::Preview(id, seq, name, image, r) => {
                let Some(w) = self.windows.get_mut(&id).filter(|w| w.seq == seq) else {
                    return;
                };
                w.message("");
                match r {
                    Err(Error::Unauthorized) => self.clear("登录已失效，请重新登录。"),
                    Err(e) => w.message(e.text()),
                    Ok(bytes) if image => match slint::Image::load_from_data(&bytes, None) {
                        Ok(picture) => {
                            w.ui.set_preview(picture);
                            w.ui.set_show_image(true);
                        }
                        Err(_) => w.message("暂不支持此图片格式，请下载后打开。"),
                    },
                    Ok(bytes) => self.command(id, read(&name, String::from_utf8_lossy(&bytes))),
                }
            }
            Action::Progress(epoch, n, written, total) if epoch == self.epoch => {
                if let Some(d) = self.downloads.get_mut(n).filter(|d| !d.done) {
                    d.progress = match total {
                        Some(t) if t > 0 => {
                            format!("{}%    ·    {} KB", written * 100 / t, written / 1024)
                        }
                        _ => format!("已下载 {} KB", written / 1024),
                    };
                    self.render_downloads()
                }
            }
            Action::Finished(epoch, n, result) if epoch == self.epoch => {
                if let Some(d) = self.downloads.get_mut(n).filter(|d| !d.done) {
                    d.done = true;
                    d.progress = match result {
                        Ok(()) => "下载完成".into(),
                        Err(Error::Unauthorized) => {
                            self.clear("登录已失效");
                            return;
                        }
                        Err(e) => e.text(),
                    };
                    w_message(&mut self.windows, self.main, &d.progress);
                    self.render_downloads()
                }
            }
            Action::Navigate(id, n) => {
                if self.interactive(id)
                    && let Some((_, page)) =
                        routes(self.session.as_ref().unwrap().admin).get(n as usize)
                {
                    self.go(id, page.clone());
                }
            }
            Action::Tab(id, n, close) => {
                if !self.interactive(id) {
                    return;
                }
                let w = self.windows.get_mut(&id).unwrap();
                let n = n as usize;
                if n >= w.tabs.len() {
                    return;
                }
                if close {
                    if w.tabs.len() == 1 {
                        if id != self.main {
                            self.handle(Action::Close(id))
                        } else {
                            self.go(id, tasks::home())
                        }
                        return;
                    }
                    w.tabs.remove(n);
                    if n < w.index || w.index == w.tabs.len() {
                        w.index -= 1
                    }
                } else {
                    w.index = n;
                }
                self.select(id);
            }
            Action::Pick(id, n, button) => {
                if !self.interactive(id) {
                    return;
                }
                let w = &self.windows[&id];
                let cmd = if button {
                    w.panel.buttons.get(n as usize).map(|(_, c)| c)
                } else {
                    w.filtered
                        .get(n as usize)
                        .and_then(|&index| w.panel.items.get(index))
                        .map(|(_, c)| c)
                };
                if let Some(c) = cmd {
                    self.command(id, c.clone());
                }
            }
            Action::Submit(id) => {
                if let Some(w) = self.windows.get_mut(&id)
                    && w.next.is_none()
                {
                    match w.answer() {
                        Ok(cmd) => self.command(id, cmd),
                        Err(error) => w.message(error),
                    }
                }
            }
            Action::Compose(id, attach) if self.interactive(id) => {
                let w = self.windows.get_mut(&id).unwrap();
                if self.offline {
                    w.message("连接恢复后再发送。");
                    return;
                }
                let target = match w.notebook.target(&w.ui, attach) {
                    Ok(t) => t,
                    Err(e) => {
                        w.message(e);
                        return;
                    }
                };
                let file = if attach {
                    let Some(path) =
                        shell::choose_file(shell::handle(w.ui.window()).unwrap_or_default(), None)
                    else {
                        return;
                    };
                    Some(path)
                } else {
                    None
                };
                w.seq += 1;
                let seq = w.seq;
                // Use the same in-flight guard as native forms. A second click
                // or a stale polling response cannot supersede a submission.
                w.next = Some(Rc::new(|_| Cmd::None));
                w.pending = false;
                w.ui.set_sending(true);
                w.ui.set_busy(true);
                w.message("");
                let (api, prompt, special, project) = (
                    self.api.clone(),
                    w.ui.get_prompt().trim().to_string(),
                    w.ui.get_special_mode(),
                    w.ui.get_project_index(),
                );
                self.spawn(
                    target.submit(api, prompt, special, project, file),
                    move |res| Action::Composed(id, seq, res),
                );
            }
            Action::Composed(id, seq, res) => {
                let Some(w) = self.windows.get_mut(&id).filter(|w| w.seq == seq) else {
                    return;
                };
                w.next = None;
                w.ui.set_busy(false);
                w.ui.set_sending(false);
                let error = match res.result {
                    Err(Error::Unauthorized) => {
                        self.clear("登录已失效，请重新登录。");
                        return;
                    }
                    Err(e) => Some(e.text()),
                    Ok(_) => {
                        if !res.attached {
                            w.ui.set_answer_index(-1);
                            w.ui.set_prompt("".into());
                            w.ui.set_special_mode(false);
                        }
                        None
                    }
                };
                if let Some((story, key)) = res.created {
                    let dest = if story {
                        assistants::story(&key)
                    } else {
                        assistants::chat(&key, false)
                    };
                    w.notebook.transfer(&w.ui, &dest.path);
                    self.go(id, dest);
                } else {
                    self.load(id, true);
                }
                if let Some(error) = error {
                    w_message(&mut self.windows, id, &error)
                }
            }
            Action::CopyLine(id, n) if self.interactive(id) => {
                let w = self.windows.get_mut(&id).unwrap();
                match w.notebook.copy(&w.ui, n) {
                    Ok(()) => w.message("消息已复制"),
                    Err(error) => w.message(error),
                }
            }
            Action::Compose(..) | Action::CopyLine(..) => {}
            Action::Filter(id) => {
                if let Some(w) = self.windows.get_mut(&id) {
                    w.filter();
                    w.ui.invoke_top()
                }
            }
            Action::Key(raw, key) => {
                let id = self.windows.iter().find_map(|(&id, w)| {
                    (shell::handle(w.ui.window()).map(|h| h as isize) == Some(raw)).then_some(id)
                });
                if let Some(id) = id {
                    self.tool(id, key)
                }
            }
            Action::Report(id, key, n) => {
                if !self.interactive(id) {
                    return;
                }
                let w = self.windows.get_mut(&id).unwrap();
                if !w.ui.get_daily() || w.pending {
                    return;
                }
                match w.report.act(&w.ui, &key, n) {
                    Ok(cmd) => self.command(id, cmd),
                    Err(msg) => w.message(msg),
                }
            }
            Action::Tool(id, key) => self.tool(id, &key),
            Action::Preference(id, key, value) => self.preference(id, &key, value),
            Action::SoundResult(id, ok) => {
                if let Some(w) = self.windows.get_mut(&id) {
                    w.message(if ok {
                        "已播放任务提示音。"
                    } else {
                        "无法播放提示音，请检查 Windows 音频设备。"
                    })
                }
            }
            Action::Show => shell::visible(
                shell::handle(self.windows[&self.main].ui.window()).unwrap_or_default(),
                true,
            ),
            Action::Updates => {
                self.handle(Action::Show);
                self.tool(self.main, "updates");
            }
            Action::Settings => {
                self.handle(Action::Show);
                self.tool(self.main, "settings");
            }
            Action::OpenNotice => {
                self.handle(Action::Show);
                self.tool(self.main, "notice");
            }
            Action::TaskbarCreated => {
                if self.tray.as_ref().is_some_and(|t| !t.add()) {
                    self.tray = None;
                    self.paint_settings();
                    self.handle(Action::Show);
                }
            }
            Action::Close(id) if id != self.main => {
                self.stop_watcher(id);
                if let Some(w) = self.windows.remove(&id) {
                    let _ = w.ui.hide();
                }
            }
            Action::Close(_) if self.prefs.tray && self.tray.is_some() => shell::visible(
                shell::handle(self.windows[&self.main].ui.window()).unwrap_or_default(),
                false,
            ),
            Action::Exit | Action::Close(_) => {
                if self.downloads.iter().any(|d| !d.done) {
                    self.handle(Action::Show);
                    self.windows
                        .get_mut(&self.main)
                        .unwrap()
                        .dialog(confirm_dialog(
                            "仍有文件正在下载",
                            "退出会取消尚未完成的下载。",
                            "退出",
                            "exit-now",
                        ));
                } else {
                    self.exit()
                }
            }
            _ => {}
        }
    }
    fn interactive(&self, id: Id) -> bool {
        self.windows.get(&id).is_some_and(|w| {
            w.ui.get_signed_in()
                && !w.ui.get_update_open()
                && !w.ui.get_picking()
                && w.form.is_none()
                && w.next.is_none()
                && !w.ui.get_show_image()
        })
    }
}

fn local_page(name: &str, path: &str) -> Page {
    Page::new(name, path, |_, _| Panel::new("", ""))
}
fn color(hex: &str) -> slint::Color {
    let n = u32::from_str_radix(hex.trim_start_matches('#'), 16).unwrap_or(0x133e36);
    slint::Color::from_rgb_u8((n >> 16) as u8, (n >> 8) as u8, n as u8)
}
fn w_message(windows: &mut HashMap<Id, Surface>, id: Id, s: impl Into<String>) {
    if let Some(w) = windows.get_mut(&id) {
        w.message(s)
    }
}
fn confirm_dialog(title: &str, note: &str, label: &str, key: &'static str) -> Rc<Dialog> {
    let Cmd::Form(d) = confirm(title, note, label, Cmd::Tool(key)) else {
        unreachable!()
    };
    d
}
fn downloads(jobs: &[Download]) -> Panel {
    let mut p = Panel::new(
        "下载中心",
        "本次启动的下载记录    ·    选择已完成的文件打开所在文件夹",
    );
    for (n, job) in jobs.iter().enumerate().rev() {
        let name = job.path.file_name().unwrap_or_default().to_string_lossy();
        let action = if !job.done {
            confirm(
                "取消下载",
                name.to_string(),
                "取消下载",
                Cmd::CancelDownload(n),
            )
        } else if job.path.is_file() {
            Cmd::Folder(job.path.clone())
        } else {
            Cmd::None
        };
        p.item(
            row(name.to_string(), job.path.display().to_string()).badge(
                &job.progress,
                if !job.done {
                    0
                } else if job.path.is_file() {
                    1
                } else {
                    2
                },
            ),
            action,
        );
    }
    p.empty = "还没有下载。在任务详情里选择交付文件即可保存。".into();
    p
}
fn run() -> Result<(), String> {
    let launch = std::env::args_os().nth(1);
    let background = launch.as_deref().is_some_and(|v| v == "--startup-tray");
    if shell::activate_existing(!background) {
        return Ok(());
    }
    unsafe {
        let _ = CoInitializeEx(None, COINIT_APARTMENTTHREADED);
    }
    let data = PathBuf::from(std::env::var_os("LOCALAPPDATA").ok_or("无法读取当前用户目录")?)
        .join("AutoDev/Workspace")
        .join(if cfg!(feature = "local-fixture") {
            "Fixture"
        } else {
            "Native"
        });
    std::fs::create_dir_all(&data).map_err(|e| e.to_string())?;
    let store = Store::open(&data.join("workspace.sqlite3")).map_err(|e| e.to_string())?;
    let vault = Vault::new(CREDENTIAL);
    let session = vault.read();
    let runtime = tokio::runtime::Builder::new_multi_thread()
        .worker_threads(3)
        .enable_all()
        .build()
        .map_err(|e| e.to_string())?;
    let (tx, rx) = channel();
    let placement = data.join("window.json");
    let (main, window) = Surface::new(&tx, false, &placement)?;
    let tray = None;
    let start_hidden = background && session.is_some();
    if start_hidden {
        window.ui.window().set_minimized(true);
    }
    let mut app = App {
        updater: update::Center::new(&data),
        runtime,
        tx,
        windows: HashMap::from([(main, window)]),
        main,
        tray,
        start_hidden,
        api: Api::new(),
        session,
        vault,
        store,
        prefs: Preferences::default(),
        epoch: 0,
        offline: false,
        pulse_at: Instant::now(),
        probing: false,
        downloads: vec![],
        speaker: Speaker::default(),
        watch: Watch::default(),
        notice: None,
        placement,
    };
    if let Some(saved) = app.session.clone() {
        app.windows[&main].ui.set_busy(true);
        let api = app.api.authenticated(&saved);
        app.spawn(
            async move {
                let user = api.get("/api/me").await?;
                let s = Session::verified(saved.token, &user["user"], true)
                    .ok_or(Error::Unauthorized)?;
                if s.id != saved.id || s.admin != saved.admin {
                    return Err(Error::Unauthorized);
                }
                Ok(s)
            },
            |r| Action::Auth(r, true),
        );
    } else {
        app.store.purge();
    }
    let timer = slint::Timer::default();
    timer.start(
        slint::TimerMode::Repeated,
        Duration::from_millis(20),
        move || {
            for evt in rx.try_iter().take(64) {
                app.handle(evt);
            }
            app.tick();
        },
    );
    slint::run_event_loop_until_quit().map_err(|e| e.to_string())
}
fn main() {
    if let Err(reason) = run() {
        unsafe {
            MessageBoxW(
                std::ptr::null_mut(),
                shell::wide(&reason).as_ptr(),
                w!("AutoDev"),
                MB_ICONERROR,
            );
        }
    }
}
