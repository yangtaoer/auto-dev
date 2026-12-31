#![windows_subsystem = "windows"]
mod admin;
mod alerts;
mod api;
mod assistants;
mod cards;
mod companion;
mod conversation;
mod daily;
mod dictation;
mod motion;
mod navigation;
mod pickers;
mod shell;
mod skills;
mod skin;
mod stage;
mod startup;
mod storage;
mod task_detail;
mod tasks;
mod update;
mod view;
mod workshop;

slint::include_modules!();
use alerts::{Role, Watch};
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
use storage::{DesktopMotion, Preferences, Session, Store, Vault};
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
    TaskSection(Id, u64, Reply<Value>),
    Result(Id, u64, Reply<Value>),
    Preview(Id, u64, String, bool, Reply<Vec<u8>>),
    Progress(u64, usize, u64, Option<u64>),
    Finished(u64, usize, Reply<PathBuf>),
    Navigate(Id, i32),
    Key(Id, &'static str),
    Report(Id, String, i32),
    StudioInput(Id, String, i32),
    Picture(Id, u64, String, Vec<u8>),
    Tool(Id, String),
    Art(u64, u64, skin::Resources),
    Compose(Id, bool),
    CopyLine(Id, i32),
    Composed(Id, u64, conversation::Response),
    Preference(Id, String, i32),
    SoundResult(Id, bool),
    VoiceReady(Id, u64, bool, Reply<Vec<u8>>),
    VoicePlayed(Id, u64, bool, bool),
    Record(Id, String, i32),
    Transcript(Id, i32, u64, Reply<String>),
    Hypothesis(Id, i32, u64, String),
    ReadAloud(Id, String),
    ReadDone(Id, u64, Reply<()>),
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
        add("", "\u{ea18}", admin::audit());
        add("", "\u{e9d9}", admin::models());
    }
    add("", "\u{e790}", workshop::studio());
    add("", "\u{e735}", skills::library());
    items
}

fn menu(session: &Session) -> Vec<(Nav, Page)> {
    routes(session.admin)
        .into_iter()
        .filter(|(_, p)| session.can(navigation::feature(&p.name)))
        .collect()
}
fn initial_page(session: &Session) -> Page {
    menu(session)
        .into_iter()
        .next()
        .map(|(_, p)| p)
        .unwrap_or_else(|| local_page("桌面设置", "local:settings"))
}

struct Surface {
    ui: Desk,
    hooked: bool,
    clock: motion::Clock,
    current: Option<Page>,
    history: Vec<(Page, String, f32)>,
    restore_position: Option<f32>,
    panel: Panel,
    notebook: conversation::Notebook,
    report: daily::State,
    room: workshop::Room,
    filtered: Vec<usize>,
    writing: HashMap<String, (String, f32, i32)>,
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
        let clock = motion::Clock::new(placement.with_file_name("LoginFilms"));
        stage::bind(&ui, clock.actor.body.clone());
        pickers::bind(&ui);
        ui.global::<Studio>().on_writing(|text, prefix, elapsed| {
            let start = prefix.max(1) as usize;
            let remaining = text.chars().count().saturating_sub(start);
            let duration = (remaining as f32 * 0.034).clamp(0.55, 2.35);
            if elapsed >= duration || elapsed < 0. || remaining == 0 {
                return text;
            }
            let count = start + (remaining as f32 * elapsed / duration) as usize;
            text.chars().take(count).collect::<String>().into()
        });
        skin::Theme::default().paint(&ui);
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
        ui.global::<Studio>().on_record(move |command, ticket| {
            let _ = sender.send(Action::Record(id, command.to_string(), ticket));
        });
        let sender = tx.clone();
        ui.global::<Studio>().on_read_aloud(move |text| {
            let _ = sender.send(Action::ReadAloud(id, text.to_string()));
        });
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
        ui.on_studio_action(move |key, n| {
            let _ = sender.send(Action::StudioInput(id, key.into(), n));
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
        Ok((
            id,
            Self {
                ui,
                hooked: false,
                clock,
                current: None,
                history: vec![],
                restore_position: None,
                panel: Panel::new("", ""),
                notebook: conversation::Notebook::default(),
                report: daily::State::default(),
                room: workshop::Room::default(),
                filtered: vec![],
                writing: HashMap::new(),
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
        self.ui.set_project_count("".into());
        self.ui.set_runner_online(false);
        self.ui.set_totals(Default::default());
        self.ui.set_capacity("".into());
        self.ui.set_capacity_detail("".into());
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
        navigation::flags(&self.ui, session);
        self.ui.set_signed_in(true);
        self.ui.set_nav(model(
            menu(session).into_iter().map(|entry| entry.0).collect(),
        ));
    }
    fn page(&self) -> &Page {
        self.current.as_ref().expect("current page")
    }
    fn message(&mut self, body: impl Into<String>) {
        self.ui.set_message(body.into().into());
        self.ui.set_has_link(false);
        self.dismiss = Some(Instant::now() + Duration::from_secs(8))
    }
    fn filter(&mut self) {
        let term = self.ui.get_search().trim().to_lowercase();
        let stage = self.ui.get_stage();
        let detail = self.panel.layout == Layout::Detail;
        self.filtered = self
            .panel
            .items
            .iter()
            .enumerate()
            .filter_map(|(i, (r, _))| {
                if detail && (r.kind == "download-action" || term.is_empty() && r.tab != stage) {
                    return None;
                }
                (term.is_empty()
                    || (r.kind != "section"
                        && [&r.title, &r.sub, &r.note, &r.badge, &r.stamp]
                            .iter()
                            .any(|s| s.to_lowercase().contains(&term))))
                .then_some(i)
            })
            .collect();
        let (mut cards, mut list) = (Vec::new(), Vec::new());
        for (slot, &i) in self.filtered.iter().enumerate() {
            let mut entry = self.panel.items[i].0.clone();
            // File previews have a second action. Both use stable indices in the original panel.
            entry.slot = if detail { i } else { slot } as i32;
            match entry.kind.as_str() {
                "active" => {
                    let note = entry.note.to_string();
                    let record = self
                        .writing
                        .entry(entry.identity.to_string())
                        .or_insert_with(|| (String::new(), 0., 1));
                    if record.0 != note {
                        let prefix = if note.starts_with(&record.0) {
                            record.0.chars().count().max(1)
                        } else {
                            1
                        };
                        *record = (note, self.ui.get_clock(), prefix as i32);
                    }
                    entry.started = record.1;
                    entry.prefix = record.2;
                    cards.push(entry);
                }
                _ => list.push(entry),
            }
        }
        if self.writing.len() > 256 {
            self.writing
                .retain(|k, _| cards.iter().any(|r| r.identity == k.as_str()));
        }
        self.ui.set_cards(model(cards));
        let page = if self.current.is_none() {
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
        if panel.layout == Layout::Detail
            && (panel.task.id != self.panel.task.id
                || !task_detail::has_tab(&panel, self.ui.get_stage().as_str()))
        {
            self.ui.set_stage(panel.task.initial.clone());
        }
        self.ui.set_task(panel.task.clone());
        self.ui.set_dashboard(panel.layout == Layout::Dashboard);
        self.ui
            .set_settings(self.current.is_some() && self.page().path == "local:settings");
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
        if matches!(self.panel.layout, Layout::Dashboard | Layout::Ledger)
            && let Some(offset) = self.restore_position.take()
        {
            self.ui.invoke_restore_position(offset);
        }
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
    skin: skin::Theme,
    epoch: u64,
    offline: bool,
    pulse_at: Instant,
    probing: bool,
    downloads: Vec<Download>,
    voice_request: Option<tokio::task::AbortHandle>,
    voice_serial: u64,
    dictation: Option<dictation::Session>,
    reading: Option<Id>,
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
        self.paint_settings();
        self.dress(None);
        self.go(self.main, initial_page(self.session.as_ref().unwrap()));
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
        self.skin.paint(&w.ui);
        if id != self.main {
            let owner = &self.windows[&self.main].ui;
            w.ui.set_totals(owner.get_totals());
            w.ui.set_options(owner.get_options());
            w.ui.set_runner_online(owner.get_runner_online());
            w.ui.set_project_count(owner.get_project_count());
            w.ui.set_capacity(owner.get_capacity());
            w.ui.set_capacity_detail(owner.get_capacity_detail());
        }
    }
    fn clear(&mut self, reason: &str) {
        self.epoch += 1;
        self.session = None;
        self.probing = false;
        self.api = Api::new();
        self.notice = None;
        self.watch = Watch::default();
        self.cancel_recording();
        self.cancel_voice();
        self.prefs = Preferences::default();
        self.skin = Default::default();
        self.paint_theme();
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
        w.writing.clear();
        w.notebook.cleared(&w.ui);
        w.room.leave(&w.ui);
        w.room = Default::default();
        w.report = Default::default();
        daily::State::reset(&w.ui);
        w.current = None;
        w.history.clear();
        w.next = None;
        w.close_form();
        w.render(Panel::new("", ""));
        w.ui.set_search("".into());
        w.ui.set_sending(false);
        w.ui.set_busy(false);
        w.ui.set_signed_in(false);
        w.ui.set_account("".into());
        w.ui.set_totals(model(vec![]));
        w.ui.set_capacity("".into());
        w.ui.set_capacity_detail("".into());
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
    fn go(&mut self, id: Id, mut page: Page) {
        if self.reading == Some(id) {
            self.cancel_voice();
        }
        if self.dictation.as_ref().is_some_and(|d| d.owner == id) {
            self.cancel_recording();
        }
        let Some(session) = self.session.as_ref() else {
            return;
        };
        let w = self.windows.get_mut(&id).unwrap();
        let feature = if page.path == "/api/ui/themes?view=new" {
            "design"
        } else {
            navigation::feature(&page.name)
        };
        if !session.can(feature) {
            w.message("当前账号没有该功能权限");
            return;
        }
        if page.name == "每日填报" && page.path == "/api/daily" && w.report.unsaved(&w.ui) {
            page.path = w.report.path().to_string();
        }
        if let Some(existing) = w.current.take()
            && existing.name != page.name
        {
            if w.history.len() >= 24 {
                w.history.remove(0);
            }
            w.history.push((
                existing,
                w.ui.get_search().to_string(),
                w.ui.get_list_position(),
            ));
        }
        w.current = Some(page);
        self.select(id);
    }
    fn back(&mut self, id: Id) {
        let w = self.windows.get_mut(&id).unwrap();
        if let Some((page, search, offset)) = w.history.pop() {
            w.current = Some(page);
            self.select(id);
            let w = self.windows.get_mut(&id).unwrap();
            w.ui.set_search(search.into());
            if w.pending {
                w.restore_position = Some(offset);
            } else {
                w.filter();
                w.ui.invoke_restore_position(offset);
            }
        }
    }
    fn task_list(&mut self, id: Id) {
        let w = self.windows.get_mut(&id).unwrap();
        if let Some(index) = w
            .history
            .iter()
            .rposition(|(p, _, _)| matches!(p.name.as_str(), "任务总览" | "交付记录"))
        {
            w.history.truncate(index + 1);
            self.back(id);
        } else {
            let page = if w.ui.get_may_records() {
                tasks::records()
            } else {
                tasks::home()
            };
            w.current = Some(page);
            self.select(id);
        }
    }
    fn select(&mut self, id: Id) {
        self.stop_watcher(id);
        let w = self.windows.get_mut(&id).unwrap();
        w.close_form();
        w.room.leave(&w.ui);
        let path = w.page().path.clone();
        w.notebook.select(&w.ui, &path);
        w.ui.set_search("".into());
        w.ui.invoke_top();
        w.restore_position = None;
        w.ui.set_stage("".into());
        w.ui.set_can_back(!w.history.is_empty());
        let nav = menu(self.session.as_ref().unwrap());
        w.ui.set_selected(
            nav.iter()
                .position(|(n, _)| {
                    n.title == w.page().name
                        || (w.page().name == "填报历史" && n.title == "每日填报")
                        || (workshop::path_is_studio(&path) && n.title == "创意工坊")
                        || (matches!(
                            w.page().name.as_str(),
                            "任务追问" | "任务详情" | "验收反馈" | "识别项目"
                        ) && n.title == "任务总览")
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
    fn task_stage(&mut self, id: Id, tab: &str) {
        let w = self.windows.get_mut(&id).unwrap();
        if w.panel.layout != Layout::Detail || !task_detail::has_tab(&w.panel, tab) {
            return;
        }
        let previous = w.ui.get_stage();
        w.ui.set_search("".into());
        w.ui.set_stage(tab.into());
        let extra = matches!(tab, "acceptance" | "followup");
        let leaving = matches!(previous.as_str(), "acceptance" | "followup");
        if previous != tab && (extra || leaving) {
            // Changing sections invalidates in-flight replies, but never a pending write.
            w.seq += 1;
            w.pending = false;
            w.ui.set_busy(false);
            let path = if tab == "followup" {
                format!("{}/followups", w.page().path)
            } else {
                String::new()
            };
            w.notebook.select(&w.ui, &path);
        }
        w.filter();
        if extra || leaving {
            self.load(id, extra);
        }
    }
    fn load(&mut self, id: Id, show: bool) {
        let w = self.windows.get_mut(&id).unwrap();
        if w.current.is_none() || w.next.is_some() {
            return;
        }
        w.seq += 1;
        let seq = w.seq;
        let page = w.page().clone();
        w.due = Instant::now() + Duration::from_secs(page.interval.max(1));
        w.pending = false;
        let tab = w.ui.get_stage();
        if w.panel.layout == Layout::Detail && matches!(tab.as_str(), "followup" | "acceptance") {
            if self.offline {
                w.ui.set_busy(false);
                w.ui.set_empty("此内容没有可用的离线快照，连接恢复后可查看。".into());
                return;
            }
            let path = format!(
                "{}/{}",
                page.path,
                if tab == "followup" {
                    "followups"
                } else {
                    "acceptance"
                }
            );
            w.ui.set_busy(show);
            w.pending = true;
            let api = self.api.clone();
            self.spawn(async move { api.get(&path).await }, move |r| {
                Action::TaskSection(id, seq, r)
            });
            return;
        }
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
        let session = self.session.as_ref().unwrap();
        let (account, may_workshop) = (session.id, session.can("workshop"));
        let api = self.api.clone();
        self.spawn(
            async move {
                if workshop::path_is_studio(&page.path) {
                    workshop::fetch(&api, &page.path, account, may_workshop).await
                } else {
                    conversation::fetch(&api, &page.path, show).await
                }
            },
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
            if page.path == HOME {
                navigation::metrics(&w.ui, &v, session.admin);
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
                admin::settings(self.session.as_ref().unwrap().can("wallpaper"))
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

            Cmd::MakeDesign(job) => {
                if self.offline {
                    w.message("当前离线，连接后再发送。");
                    return;
                }
                w.seq += 1;
                let seq = w.seq;
                w.pending = false;
                w.ui.set_busy(true);
                w.ui.set_sending(true);
                w.next = Some(Rc::new(|v| Cmd::DesignSent(s(v, "id"))));
                let api = self.api.clone();
                self.spawn(async move { job.run(api).await }, move |r| {
                    Action::Result(id, seq, r)
                });
            }
            Cmd::Older(v) => {
                w.room.older(&w.ui, self.session.as_ref().unwrap(), &v);
            }
            Cmd::DesignSent(key) => {
                let next = w.room.sent(&w.ui, &key);
                self.command(id, next)
            }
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
            Cmd::Copy(text) => {
                w.message(
                    if arboard::Clipboard::new()
                        .and_then(|mut c| c.set_text(text))
                        .is_ok()
                    {
                        if w.ui.get_room().story {
                            "草稿已复制"
                        } else {
                            "菜单链接已复制"
                        }
                    } else {
                        "无法访问剪贴板。"
                    },
                );
            }
            Cmd::Theme(item) => self.try_theme(id, item),
            Cmd::Applied { shared, motion } => {
                w.close_form();
                let changed = shared.is_some();
                if let Some(settings) = shared {
                    if let Some(s) = self.session.as_mut() {
                        s.appearance = settings;
                        if s.remembered {
                            self.vault.save(s);
                        }
                    }
                    self.dress(None);
                    if let Some(actor) = &self.session {
                        for w in self.windows.values_mut() {
                            if !w.ui.get_room_studio().mode.is_empty() {
                                w.room.paint(&w.ui, actor);
                            }
                        }
                    }
                }
                let mut text = if changed {
                    "外观已应用，偏好已同步"
                } else {
                    "本机动画设置已保存"
                };
                if let Some(mode) = motion
                    && let Some(actor) = self.session.as_ref()
                {
                    let mut prefs = self.prefs.clone();
                    prefs.set_motion(mode);
                    if self.store.save_prefs(&actor.scope(), &prefs) {
                        self.prefs = prefs;
                        self.paint_settings();
                        if changed {
                            text = "外观已同步，动画设置仅保存在本机";
                        }
                    } else {
                        text = if changed {
                            "外观已同步，但本机动画设置保存失败"
                        } else {
                            "本机动画设置保存失败，请检查可用空间"
                        };
                    }
                }
                w_message(&mut self.windows, id, text);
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
                let file = None;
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
                let path = match shell::download_dir(self.prefs.download_dir.as_deref()) {
                    Ok(dir) => dir.join(shell::suggested(&name)),
                    Err(error) => return w.message(error),
                };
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
            Cmd::PreviewVoice(voice) => self.speak(id, "preview".into(), Some(voice)),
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
            download_dir: shell::download_dir(prefs.download_dir.as_deref())
                .map(|p| p.display().to_string())
                .unwrap_or_else(|e| e)
                .into(),
            custom_dir: prefs.download_dir.is_some(),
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
            eco: prefs.eco_motion,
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
        if w.current.is_none()
            || (key != "sound" && w.page().path != "local:settings")
            || w.form.is_some()
        {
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
            "directory" => {
                let dir =
                    match shell::choose_directory(shell::handle(w.ui.window()).unwrap_or_default())
                    {
                        Ok(Some(path)) => path,
                        Ok(None) => return,
                        Err(e) => return w.message(e),
                    };
                if !dir.is_absolute() || tempfile::tempfile_in(&dir).is_err() {
                    return w.message("无法写入所选目录，请选择有写入权限的文件夹。");
                }
                prefs.download_dir = Some(dir);
            }
            "default-directory" => prefs.download_dir = None,
            "sound" => prefs.sound = enabled,
            "quiet" => prefs.quiet_nights = enabled,
            "volume" => prefs.volume = value.clamp(0, 100) as u8,
            "popup" => prefs.popup = enabled,
            "voice" => prefs.voice = enabled,
            "reduce" => prefs.set_motion(if enabled {
                DesktopMotion::Still
            } else {
                DesktopMotion::Full
            }),
            "eco" if prefs.motion() != DesktopMotion::Still => prefs.set_motion(if enabled {
                DesktopMotion::Eco
            } else {
                DesktopMotion::Full
            }),
            "tray" if self.tray.is_some() => prefs.tray = enabled,
            _ => return,
        }
        if self.store.save_prefs(&session.scope(), &prefs) {
            self.prefs = prefs;
            if matches!(key, "quiet" | "voice" | "volume") {
                self.cancel_voice();
            }
        } else {
            w.message("保存失败，请检查本机存储空间和权限。");
        }
        self.paint_settings();
    }
    fn pictures(&self, id: Id, seq: u64, urls: Vec<workshop::Picture>) {
        let api = self.api.clone();
        let tx = self.tx.clone();
        self.runtime.spawn(async move {
            for (key, primary, backup) in urls {
                let mut bytes = api.preview(&primary).await.unwrap_or_default();
                if bytes.is_empty() && !backup.is_empty() && primary != backup {
                    bytes = api.preview(&backup).await.unwrap_or_default();
                }
                if !bytes.is_empty() {
                    let _ = tx.send(Action::Picture(id, seq, key, bytes));
                }
            }
        });
    }
    fn paint_theme(&self) {
        for w in self.windows.values() {
            self.skin.paint(&w.ui);
        }
    }
    fn dress(&mut self, sample: Option<Value>) {
        let Some(session) = self.session.as_ref() else {
            return;
        };
        self.skin.serial += 1;
        let id = self.skin.serial;
        let epoch = self.epoch;
        let preview = sample.is_some();
        let permitted = session.can("wallpaper");
        let prefs = session.appearance.clone();
        let key = if let Some(t) = &sample {
            s(t, "id")
        } else if permitted {
            s(&prefs, "theme_id")
        } else {
            "mint-garden".to_string()
        };
        let item = sample.clone().unwrap_or_else(|| {
            if key.starts_with("workshop-") {
                Value::Null
            } else {
                skin::builtin(&key)
            }
        });
        self.skin.settings = prefs;
        self.skin.sample = sample;
        self.skin.sample_art = Default::default();
        if !preview {
            self.skin.applied = item.clone();
            self.skin.art = Default::default();
        }
        self.skin.loading = true;
        self.paint_theme();
        let cache = self.placement.with_file_name("theme-cache");
        let api = self.api.clone();
        let online = !self.offline;
        self.spawn(
            async move { skin::fetch(api, cache, key, item, preview, online).await },
            move |resources| Action::Art(epoch, id, resources),
        );
    }
    fn restore_theme(&mut self) {
        self.skin.sample = None;
        self.skin.serial += 1;
        self.skin.sample_art = Default::default();
        if self.skin.loading || !self.skin.applied.is_object() || self.skin.art.atlas.is_none() {
            self.dress(None)
        } else {
            self.paint_theme();
        }
    }
    fn try_theme(&mut self, id: Id, item: Value) {
        if self.session.as_ref().is_none_or(|s| !s.can("wallpaper")) {
            w_message(&mut self.windows, id, "当前账号未开放壁纸预览与应用");
            return;
        }
        self.windows.get_mut(&id).unwrap().close_form();
        let api = self.api.clone();
        let raw = s(&item, "id");
        self.dress(Some(item));
        if !self.offline {
            self.runtime.spawn(async move {
                let _ = api
                    .send(
                        reqwest::Method::POST,
                        "/api/workshop/usage/preview".into(),
                        serde_json::json!({"theme_id":raw}),
                        None,
                    )
                    .await;
            });
        }
    }
    fn apply_theme(&mut self, id: Id) {
        if let Some(t) = self.skin.sample.as_ref()
            && !yes(t, "trial")
            && self.session.as_ref().is_some_and(|s| s.can("wallpaper"))
        {
            let values = self.skin.values(t);
            self.command(
                id,
                call(reqwest::Method::PUT, "/api/me/appearance", values, |r| {
                    Cmd::Applied {
                        shared: Some(r["appearance"].clone()),
                        motion: None,
                    }
                }),
            );
        }
    }
    fn render_downloads(&mut self) {
        for w in self.windows.values_mut() {
            if w.current.is_some() && w.page().path == "local:downloads" {
                w.render(downloads(&self.downloads))
            }
        }
    }
    fn cancel_recording(&mut self) {
        if let Some(recording) = self.dictation.take()
            && let Some(w) = self.windows.get(&recording.owner)
        {
            w.ui.global::<Studio>().set_recording(0);
            w.ui.global::<Studio>().set_live_text("".into());
        }
    }
    fn record(&mut self, id: Id, command: &str, ticket: i32) {
        if self.session.is_none() || !self.windows.contains_key(&id) {
            return;
        }
        if command == "start" {
            if self.offline || self.dictation.is_some() {
                return w_message(
                    &mut self.windows,
                    id,
                    "请检查网络，并先结束其他窗口中的录音。",
                );
            }
            self.cancel_voice();
            let (frames, rx) = tokio::sync::mpsc::unbounded_channel();
            let capture = match dictation::Capture::open(frames) {
                Ok(capture) => capture,
                Err(e) => return w_message(&mut self.windows, id, e),
            };
            let tx = self.tx.clone();
            let api = self.api.clone();
            let epoch = self.epoch;
            let request = self
                .runtime
                .spawn(async move {
                    let result = api
                        .dictate(rx, |text| {
                            let _ = tx.send(Action::Hypothesis(id, ticket, epoch, text));
                        })
                        .await;
                    let _ = tx.send(Action::Transcript(id, ticket, epoch, result));
                })
                .abort_handle();
            self.dictation = Some(dictation::Session {
                owner: id,
                ticket,
                capture: Some(capture),
                request,
            });
            let studio = self.windows[&id].ui.global::<Studio>();
            studio.set_seconds(0);
            studio.set_transcript("".into());
            studio.set_live_text("".into());
            studio.set_recording(1);
            return;
        }
        let Some(d) = self
            .dictation
            .as_mut()
            .filter(|d| d.owner == id && d.ticket == ticket)
        else {
            return;
        };
        if command == "cancel" {
            return self.cancel_recording();
        }
        if let Some(capture) = d.capture.take() {
            if let Err(e) = capture.finish() {
                self.cancel_recording();
                return w_message(&mut self.windows, id, e);
            }
            self.windows[&id].ui.global::<Studio>().set_recording(3);
        }
    }
    fn read_aloud(&mut self, id: Id, text: String) {
        if self.session.is_none() || !self.windows.contains_key(&id) || self.dictation.is_some() {
            return;
        }
        let same = self.reading == Some(id)
            && self.windows[&id].ui.global::<Studio>().get_reading() == text.as_str();
        self.cancel_voice();
        if same {
            return;
        }
        let volume = self.prefs.volume;
        if volume == 0 {
            return w_message(&mut self.windows, id, "请先在桌面设置中调高提醒音量。");
        }
        let parts = alerts::passages(&text);
        if parts.is_empty() {
            return w_message(&mut self.windows, id, "没有可朗读的正文。");
        }
        self.windows[&id]
            .ui
            .global::<Studio>()
            .set_reading(text.into());
        self.reading = Some(id);
        let serial = self.voice_serial;
        let api = self.api.clone();
        self.voice_request = Some(self.spawn(
            async move {
                for part in parts {
                    let data = api
                        .audio("/api/voice/read", serde_json::json!({"text":part}))
                        .await?;
                    if !tokio::task::spawn_blocking(move || alerts::voice(data, volume))
                        .await
                        .unwrap_or(false)
                    {
                        return Err(Error::Message("请检查音频设备。".into()));
                    }
                }
                Ok(())
            },
            move |result| Action::ReadDone(id, serial, result),
        ));
    }
    fn cancel_voice(&mut self) {
        self.voice_serial = self.voice_serial.wrapping_add(1);
        if let Some(handle) = self.voice_request.take() {
            handle.abort();
        }
        if let Some(id) = self.reading.take()
            && let Some(w) = self.windows.get(&id)
        {
            w.ui.global::<Studio>().set_reading("".into());
        }
        alerts::silence();
    }
    fn voice_enabled(&self) -> bool {
        use chrono::Timelike;
        self.prefs.voice && self.prefs.audible(chrono::Local::now().hour())
    }
    fn speak(&mut self, id: Id, cue: String, voice: Option<String>) {
        let preview = cue == "preview";
        if self.session.is_none()
            || self.dictation.is_some()
            || (!preview && (!self.voice_enabled() || self.reading.is_some()))
        {
            return;
        }
        if self.prefs.volume == 0 {
            return w_message(&mut self.windows, id, "提醒音量为零，请先调高音量。");
        }
        if preview {
            w_message(&mut self.windows, id, "正在准备试听…");
        }
        self.cancel_voice();
        let serial = self.voice_serial;
        let api = self.api.clone();
        self.voice_request = Some(
            self.spawn(async move { api.voice(&cue, voice).await }, move |r| {
                Action::VoiceReady(id, serial, preview, r)
            }),
        );
    }
    fn tool(&mut self, id: Id, key: &str) {
        let Some(w) = self.windows.get_mut(&id) else {
            return;
        };
        if w.ui.get_showing_scene() {
            if key == "cancel" {
                w.ui.invoke_close_scene();
            }
            return;
        }
        if w.ui.get_picking() {
            if key == "cancel" {
                w.ui.invoke_cancel_picker();
            }
            return;
        }
        if key == "menu" {
            if let Some(session) = &self.session {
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
                match self
                    .updater
                    .act(&self.runtime, blocked, self.prefs.download_dir.as_deref())
                {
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
            "restore-theme" => self.restore_theme(),
            "apply-theme" => self.apply_theme(id),
            "themes" => self.go(id, workshop::themes()),
            "profile-pat" => self.go(id, admin::pat()),
            "projects" => self.go(id, admin::projects()),
            "stories" => self.go(id, assistants::stories()),
            "capacity" => {
                let note = w.ui.get_capacity_detail().to_string();
                self.command(id, read("研发容量", note))
            }
            "new" if !w.ui.get_may_submit() => w.message("当前账号未开放发起任务"),
            "back" => self.back(id),
            "task-list" => self.task_list(id),
            "rollback-sent" => {
                w.notebook.select(&w.ui, "");
                w.ui.set_stage("actions".into());
                w.ui.set_search("".into());
                w.message("回退已提交，正在核对执行进度。");
                self.load(id, true);
            }
            _ if key.starts_with("stage:") => self.task_stage(id, &key[6..]),
            "new" => self.command(id, tasks::new_task(String::new())),
            "downloads" => self.go(id, local_page("下载中心", "local:downloads")),
            "settings" => self.go(id, local_page("桌面设置", "local:settings")),
            "home" => self.go(id, tasks::home()),
            "records" => self.go(id, tasks::records()),
            "refresh" if w.ui.get_daily() && (w.pending || self.offline) => {
                if self.offline {
                    w.message("连接恢复后再刷新，当前输入已保留。");
                }
            }
            "refresh" if w.ui.get_daily() && w.report.unsaved(&w.ui) => self.command(
                id,
                confirm(
                    "刷新日报",
                    "将丢弃本窗口未保存的修改，重新读取日报。已保存的内容不受影响。",
                    "丢弃并刷新",
                    Cmd::Refresh("正在重新读取日报".into()),
                ),
            ),
            "refresh" => {
                self.pulse_at = Instant::now();
                self.load(id, true);
            }
            "search" if !w.ui.get_settings() => w.ui.invoke_focus_search(),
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
            "preview" => self.speak(id, key.into(), None),
            _ if key.starts_with("greet-") => self.speak(id, key.into(), None),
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
        if let Some(d) = &mut self.dictation
            && let Some(rec) = &mut d.capture
        {
            let seconds = rec.start.elapsed().as_secs();
            if let Some(w) = self.windows.get(&d.owner) {
                w.ui.global::<Studio>().set_seconds(seconds as i32);
            }
            let (owner, ticket) = (d.owner, d.ticket);
            match rec.pump() {
                Ok(true) => self.record(owner, "submit", ticket),
                Err(e) => {
                    self.cancel_recording();
                    w_message(&mut self.windows, owner, e);
                }
                Ok(false) => {}
            }
        }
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
                .advance(&w.ui, frame_time, self.prefs.motion(), &self.runtime);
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
                || w.current.is_none()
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
        if data["permissions"].is_object() && session.permissions != data["permissions"] {
            session.permissions = data["permissions"].clone();
            session.revision = data["permission_revision"].as_u64().unwrap_or_default();
            if session.remembered {
                self.vault.save(session);
            }
            self.store.purge();
            self.notice = None;
            if data["appearance"].is_object() {
                session.appearance = data["appearance"].clone();
            }
            let landing = initial_page(session);
            let ids = self.windows.keys().copied().collect::<Vec<_>>();
            for w in self.windows.values_mut() {
                w.identity(session);
                w.history.clear();
                w.seq += 1;
                w.pending = false;
                w.next = None;
                w.ui.set_sending(false);
                w.room.leave(&w.ui);
                w.room = Default::default();
                w.notebook.cleared(&w.ui);
                if !session.can("daily") {
                    w.report = Default::default();
                    daily::State::reset(&w.ui);
                }
                w.current = None;
            }
            for id in ids {
                self.go(id, landing.clone());
            }
            self.dress(None);
            w_message(
                &mut self.windows,
                self.main,
                "管理员已更新你的权限，菜单已刷新。",
            );
            return;
        }
        for w in self.windows.values() {
            navigation::metrics(&w.ui, &data["summary"], session.admin);
        }
        if data["summary"]["stats"]["running"]
            .as_u64()
            .unwrap_or_default()
            > 0
        {
            self.pulse_at = Instant::now() + Duration::from_secs(5);
        }
        let style_changed =
            data["appearance"].is_object() && data["appearance"] != session.appearance;
        if style_changed {
            session.appearance = data["appearance"].clone();
        }
        if changed || style_changed || storage::now().saturating_sub(session.last_online) > 3600 {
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
            if let Some(main) = self.windows.get_mut(&self.main) {
                main.clock
                    .actor
                    .request(companion::Reason::task(&notice.status));
            }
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
            if audible && self.prefs.sound && self.dictation.is_none() && self.reading.is_none() {
                self.runtime.spawn_blocking(move || alerts::chime(volume));
            }
            self.speak(self.main, notice.cue, None);
        }
        if style_changed || (changed && self.skin.sample.is_none()) {
            self.dress(None);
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
        if let Some(d) = &self.dictation {
            match &event {
                Action::Close(id) if *id == d.owner => self.cancel_recording(),
                Action::Key(_, "cancel") => return self.cancel_recording(),
                Action::Submit(_)
                | Action::Compose(..)
                | Action::Navigate(..)
                | Action::Pick(..)
                | Action::Tool(..)
                | Action::Key(..)
                | Action::Settings
                | Action::Updates => return,
                _ => {}
            }
        }
        match event {
            Action::Record(id, cmd, ticket) => self.record(id, &cmd, ticket),
            Action::Hypothesis(id, ticket, epoch, text)
                if epoch == self.epoch
                    && self
                        .dictation
                        .as_ref()
                        .is_some_and(|d| d.owner == id && d.ticket == ticket) =>
            {
                if let Some(w) = self.windows.get(&id) {
                    w.ui.global::<Studio>().set_live_text(text.into());
                }
            }
            Action::Transcript(id, ticket, epoch, result)
                if epoch == self.epoch
                    && self
                        .dictation
                        .as_ref()
                        .is_some_and(|d| d.owner == id && d.ticket == ticket) =>
            {
                self.cancel_recording();
                match result {
                    Ok(text) => {
                        if let Some(w) = self.windows.get(&id) {
                            let studio = w.ui.global::<Studio>();
                            studio.set_transcript(text.into());
                            studio.set_completed_ticket(ticket);
                        }
                    }
                    Err(Error::Unauthorized) => self.clear("登录已失效，请重新登录。"),
                    Err(e) => w_message(&mut self.windows, id, e.text()),
                }
            }
            Action::ReadAloud(id, text) => self.read_aloud(id, text),
            Action::ReadDone(id, serial, result) if serial == self.voice_serial => {
                self.cancel_voice();
                if let Err(e) = result {
                    w_message(&mut self.windows, id, e.text());
                }
            }
            Action::Art(epoch, serial, assets) => {
                if epoch == self.epoch && self.skin.serial == serial {
                    let images = assets.images();
                    self.skin.loading = false;
                    if self.skin.sample.is_some() {
                        self.skin.sample_art = images;
                    } else {
                        self.skin.applied = assets.theme;
                        self.skin.art = images;
                    }
                    self.paint_theme();
                }
            }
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
            Action::TaskSection(id, seq, result) => {
                let Some(w) = self.windows.get_mut(&id).filter(|w| w.seq == seq) else {
                    return;
                };
                w.ui.set_busy(false);
                w.pending = false;
                match result {
                    Err(Error::Unauthorized) => self.clear("登录已失效，请重新登录。"),
                    Err(e) => {
                        let offline = matches!(e, Error::Offline);
                        let message = e.text();
                        w.ui.set_empty(message.clone().into());
                        w.message(message);
                        if offline {
                            self.connectivity(true);
                        }
                    }
                    Ok(data) if w.ui.get_stage() == "followup" => {
                        let path = format!("{}/followups", w.page().path);
                        let interval = w.notebook.followup(&w.ui, &path, &data);
                        w.due = Instant::now() + Duration::from_secs(interval);
                    }
                    Ok(data) => {
                        let page = tasks::acceptance(w.panel.task.id.as_str());
                        let feedback = (page.draw)(&data, self.session.as_ref().unwrap());
                        w.panel.items.retain(|(r, _)| r.tab != "acceptance");
                        w.panel.tab = "acceptance";
                        w.panel.block("人工验收", feedback.subtitle);
                        for (label, cmd) in feedback.buttons {
                            w.panel.item(row(label, "").badge("办理", 1), cmd);
                        }
                        for (entry, cmd) in feedback.items {
                            w.panel.item(entry, cmd);
                        }
                        w.filter();
                    }
                }
            }
            Action::Page(id, seq, r) => {
                let Some(w) = self.windows.get_mut(&id).filter(|w| w.seq == seq) else {
                    return;
                };
                w.ui.set_busy(false);
                w.pending = false;
                match r {
                    Err(Error::Unauthorized) => self.clear("登录已失效，请重新登录。"),
                    Err(Error::Offline) => {
                        let keep_draft = w.ui.get_daily() && w.report.unsaved(&w.ui);
                        self.connectivity(true);
                        if !keep_draft {
                            self.cached(id);
                        }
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
                            if w.page().path == HOME {
                                navigation::metrics(&w.ui, &data, session.admin);
                            }
                            self.store.save(session, &w.page().path, &data);
                            let mut panel = (w.page().draw)(&data, session);
                            let path = w.page().path.clone();
                            if w.page().name == "每日填报" {
                                w.report.show(&w.ui, &path, &data);
                            }
                            if let Some(interval) =
                                w.notebook.show(&w.ui, &path, &mut panel, &data, session)
                            {
                                if let Some(current) = w.current.as_mut() {
                                    current.interval = interval;
                                }
                                w.due = Instant::now() + Duration::from_secs(interval);
                            }
                            let photos = if workshop::path_is_studio(&path) {
                                w.room.show(&w.ui, data, session)
                            } else {
                                vec![]
                            };
                            w.render(panel);
                            if !photos.is_empty() {
                                self.pictures(id, seq, photos);
                            }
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
                    Err(Error::Conflict { path, .. })
                        if w.ui.get_daily() && path == "/api/daily/entry" =>
                    {
                        w.report.conflict(&w.ui);
                    }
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
                        Ok(path) => {
                            d.path = path;
                            "下载完成".into()
                        }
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
                    && let Some((_, page)) = menu(self.session.as_ref().unwrap()).get(n as usize)
                {
                    self.go(id, page.clone());
                }
            }
            Action::Pick(id, n, button) => {
                if !self.interactive(id) {
                    return;
                }
                let w = &self.windows[&id];
                let cmd = if button {
                    w.panel.buttons.get(n as usize).map(|(_, c)| c)
                } else if w.panel.layout == Layout::Detail {
                    w.panel.items.get(n as usize).map(|(_, c)| c)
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
                        shell::choose_file(shell::handle(w.ui.window()).unwrap_or_default())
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
                            w.notebook.sent();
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
            Action::Picture(id, seq, key, data) => {
                if let Some(w) = self.windows.get_mut(&id).filter(|w| w.seq == seq)
                    && let Some(user) = &self.session
                {
                    w.room.picture(&w.ui, user, key, &data);
                }
            }
            Action::StudioInput(id, key, n) => {
                if !self.interactive(id) {
                    return;
                }
                let w = self.windows.get_mut(&id).unwrap();
                if w.ui.get_room_studio().mode.is_empty() {
                    return;
                }
                match w.room.action(
                    &w.ui,
                    &key,
                    n,
                    self.session.as_ref().unwrap(),
                    self.prefs.motion(),
                ) {
                    Ok(next) => {
                        if key == "revision" {
                            let photos = w.room.pictures();
                            let seq = w.seq;
                            self.pictures(id, seq, photos);
                        }
                        self.command(id, next);
                    }
                    Err(e) => w.message(e),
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
            Action::VoiceReady(id, serial, preview, result) if serial == self.voice_serial => {
                self.voice_request = None;
                if !self.windows.contains_key(&id) || (!preview && !self.voice_enabled()) {
                    return;
                }
                match result {
                    Ok(bytes) => {
                        let volume = self.prefs.volume;
                        let tx = self.tx.clone();
                        self.runtime.spawn_blocking(move || {
                            let ok = alerts::voice(bytes, volume);
                            let _ = tx.send(Action::VoicePlayed(id, serial, preview, ok));
                        });
                    }
                    Err(Error::Unauthorized) => self.clear("登录已失效，请重新登录。"),
                    Err(err) if preview => w_message(&mut self.windows, id, &err.text()),
                    Err(_) => {} // Keep the task notification visible on a provider outage.
                }
            }
            Action::VoicePlayed(id, serial, true, ok) if serial == self.voice_serial => {
                w_message(
                    &mut self.windows,
                    id,
                    if ok {
                        "语音试听完成。"
                    } else {
                        "无法播放语音，请检查音频设备。"
                    },
                );
            }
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
        } else if job.progress == "下载完成" && job.path.is_file() {
            Cmd::Folder(job.path.clone())
        } else {
            Cmd::None
        };
        p.item(
            row(name.to_string(), job.path.display().to_string()).badge(
                &job.progress,
                if !job.done {
                    0
                } else if job.progress == "下载完成" && job.path.is_file() {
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
        skin: skin::Theme::default(),
        epoch: 0,
        offline: false,
        pulse_at: Instant::now(),
        probing: false,
        downloads: vec![],
        voice_request: None,
        voice_serial: 0,
        dictation: None,
        reading: None,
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
        Duration::from_millis(8),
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
