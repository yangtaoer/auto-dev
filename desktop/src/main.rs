#![windows_subsystem = "windows"]

mod alerts;
mod shell;

use alerts::{Command, Speaker, Watch};
use serde::{Deserialize, Serialize};
use std::{
    env, fs,
    path::PathBuf,
    time::{Duration, Instant},
};
use tao::{
    dpi::{LogicalSize, PhysicalPosition},
    event::{Event, WindowEvent},
    event_loop::{ControlFlow, EventLoopBuilder},
    platform::windows::{IconExtWindows, WindowBuilderExtWindows, WindowExtWindows},
    window::{Icon, WindowBuilder},
};
use url::Url;
use webview2_com::Microsoft::Web::WebView2::Win32::ICoreWebView2Settings4;
use windows::core::Interface;
use windows_sys::{
    Win32::UI::WindowsAndMessaging::{MB_ICONERROR, MessageBoxW},
    w,
};
use wry::{NewWindowResponse, WebContext, WebViewBuilder, WebViewExtWindows};

const HOME: &str = "https://auto.yangtaoer.com.cn/";
const VERSION: &str = include_str!("../../VERSION");
const TICK: Duration = Duration::from_secs(15);

#[derive(Debug)]
enum Action {
    Client(Command),
    Show,
    Settings,
    Exit,
    OpenNotice,
    TaskbarCreated,
    Link(Url),
}

fn trusted(url: &Url) -> bool {
    url.origin() == Url::parse(HOME).unwrap().origin()
        && url.scheme() == "https"
        && url.username().is_empty()
        && url.password().is_none()
}

fn workspace(url: &Url) -> bool {
    trusted(url) && matches!(url.path(), "/" | "/login" | "/requirements" | "/project-qa")
}

fn internal(url: &Url) -> bool {
    workspace(url) || (trusted(url) && url.path().starts_with("/api/"))
}

fn command(source: &str, message: &str) -> Option<Command> {
    if message.len() > 16384 || !workspace(&Url::parse(source).ok()?) {
        return None;
    }
    serde_json::from_str(message).ok()
}

#[derive(Serialize, Deserialize)]
struct Placement {
    width: f64,
    height: f64,
    maximized: bool,
}

fn run() -> Result<(), String> {
    if shell::activate_existing() {
        return Ok(());
    }
    let data = PathBuf::from(env::var_os("LOCALAPPDATA").ok_or("找不到本机用户目录")?)
        .join("AutoDev")
        .join("Workspace");
    fs::create_dir_all(&data).map_err(|e| e.to_string())?;
    let placement = data.join("window.json");
    let mut layout: Placement = fs::read(&placement)
        .ok()
        .and_then(|bytes| serde_json::from_slice(&bytes).ok())
        .unwrap_or(Placement {
            width: 1480.,
            height: 910.,
            maximized: false,
        });
    let events = EventLoopBuilder::<Action>::with_user_event().build();
    let mut builder = WindowBuilder::new()
        .with_title("AutoDev · 研发工作台")
        .with_window_classname(shell::CLASS.to_string())
        .with_window_icon(Icon::from_resource(1, None).ok())
        .with_maximized(layout.maximized)
        .with_min_inner_size(LogicalSize::new(800., 500.));
    if let Some(m) = events.primary_monitor() {
        let dpi = m.scale_factor();
        let screen = m.size().to_logical::<f64>(dpi);
        let origin = m.position();
        layout.width = layout.width.max(800.).min(screen.width - 36.);
        layout.height = layout.height.max(500.).min(screen.height - 100.);
        builder = builder
            .with_inner_size(LogicalSize::new(layout.width, layout.height))
            .with_position(PhysicalPosition::new(
                origin.x + ((screen.width - layout.width) * dpi / 2.) as i32,
                origin.y + ((screen.height - layout.height - 50.).max(0.) * dpi / 2.) as i32,
            ));
    }
    let window = builder.build(&events).map_err(|e| e.to_string())?;
    let mut tray = shell::Tray::new(window.hwnd() as _, events.create_proxy());
    let (client, links) = (events.create_proxy(), events.create_proxy());
    let mut profile = WebContext::new(Some(data.join("WebView2")));
    let init = format!(
        "if (location.origin + '/' === '{HOME}' && window === top) Object.defineProperty(window, 'autoDevDesktop', {{ value: '{}' }});",
        VERSION.trim()
    );
    let view = WebViewBuilder::new_with_web_context(&mut profile)
        .with_devtools(false)
        .with_general_autofill_enabled(false)
        .with_initialization_script(init)
        .with_navigation_handler(|s| Url::parse(&s).is_ok_and(|url| internal(&url)))
        .with_new_window_req_handler(move |s, _| {
            if let Ok(url) = Url::parse(&s) {
                let _ = links.send_event(Action::Link(url));
            }
            NewWindowResponse::Deny
        })
        .with_ipc_handler(move |req| {
            if let Some(cmd) = command(&req.uri().to_string(), req.body()) {
                let _ = client.send_event(Action::Client(cmd));
            }
        })
        .build(&window)
        .map_err(|e| format!("无法打开工作台，请检查 Microsoft Edge WebView2 运行时。\n{e}"))?;
    unsafe {
        let settings: ICoreWebView2Settings4 = view
            .webview()
            .Settings()
            .and_then(|s| s.cast())
            .map_err(|e| e.to_string())?;
        settings
            .SetIsPasswordAutosaveEnabled(false)
            .map_err(|e| e.to_string())?;
    }
    view.load_url(HOME).map_err(|e| e.to_string())?;

    let mut watch = Watch::default();
    let mut speaker = Speaker::default();
    let mut hide_on_close = false;
    let mut last_task = None;
    let mut next = Instant::now() + TICK;
    events.run(move |event, _, flow| {
        let js = |script: &str| {
            let _ = view.evaluate_script(script);
        };
        let show = || {
            window.set_visible(true);
            if window.is_minimized() {
                window.set_minimized(false);
            }
            window.set_focus();
            let _ = view.focus();
        };
        let speak = |speaker: &mut Speaker, text: &str| {
            if speaker.say(text).is_err() {
                js("window.desktopUI?.noVoice()");
            }
        };
        if Instant::now() >= next {
            // Web timers are throttled when minimized. A single native timer also covers the tray.
            next = Instant::now() + TICK;
            js("window.desktopUI?.poll()");
        }
        *flow = ControlFlow::WaitUntil(next);
        match event {
            Event::UserEvent(Action::Client(cmd)) => match cmd {
                Command::SignedOut {} => {
                    watch = Watch::default();
                    last_task = None;
                    hide_on_close = false;
                    speaker = Speaker::default();
                }
                Command::Preferences { tray: keep } => hide_on_close = keep,
                Command::PreviewVoice {} => {
                    speak(&mut speaker, "语音提醒已就绪，任务有进展时会通知你。")
                }
                Command::Snapshot {
                    account,
                    role,
                    tasks,
                    popup,
                    voice,
                } => {
                    if let Some(notice) = watch.update(account, role, tasks) {
                        if popup {
                            last_task = Some(notice.task.clone());
                            let args = serde_json::json!([notice.text, notice.task]);
                            js(&format!("window.desktopUI?.notice(...{args})"));
                            if (!window.is_visible()
                                || window.is_minimized()
                                || unsafe { windows_sys::Win32::UI::WindowsAndMessaging::GetForegroundWindow() != window.hwnd() as _ })
                                && let Some(t) = &tray
                            {
                                t.notify(&notice.text);
                            }
                        }
                        if voice {
                            speak(&mut speaker, &notice.text);
                        }
                    }
                }
            },
            Event::UserEvent(Action::Link(url)) => {
                if internal(&url) {
                    let _ = view.load_url(url.as_str());
                } else {
                    shell::browser(&url);
                }
            }
            Event::UserEvent(Action::TaskbarCreated) => {
                if tray.as_ref().is_some_and(|t| !t.add()) {
                    tray = None;
                    show();
                }
            }
            Event::UserEvent(Action::Show) => show(),
            Event::UserEvent(Action::Settings) => {
                show();
                js("window.desktopUI?.settings()");
            }
            Event::UserEvent(Action::OpenNotice) => {
                show();
                if let Some(id) = &last_task {
                    js(&format!(
                        "window.desktopUI?.open({})",
                        serde_json::json!(id)
                    ));
                }
            }
            Event::WindowEvent {
                event: WindowEvent::Resized(size),
                ..
            } if !window.is_minimized() => {
                layout.maximized = window.is_maximized();
                if !layout.maximized && size.width > 0 && size.height > 0 {
                    let size = size.to_logical::<f64>(window.scale_factor());
                    layout.width = size.width;
                    layout.height = size.height;
                }
            }
            Event::WindowEvent {
                event: WindowEvent::CloseRequested,
                ..
            } if hide_on_close && tray.is_some() => {
                window.set_visible(false);
            }
            Event::WindowEvent {
                event: WindowEvent::CloseRequested,
                ..
            }
            | Event::UserEvent(Action::Exit) => {
                if let Ok(bytes) = serde_json::to_vec(&layout) {
                    let _ = fs::write(&placement, bytes);
                }
                tray.take();
                *flow = ControlFlow::Exit;
            }
            _ => {}
        }
    });
}

fn main() {
    if let Err(error) = run() {
        unsafe {
            MessageBoxW(
                std::ptr::null_mut(),
                shell::wide(&error).as_ptr(),
                w!("AutoDev"),
                MB_ICONERROR,
            );
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bridge_is_only_for_the_official_workspace() {
        let message = r#"{"action":"preferences","tray":true}"#;
        assert!(command(HOME, message).is_some());
        assert!(command(&format!("{HOME}project-qa?project=demo"), message).is_some());
        for url in [
            "https://auto.yangtaoer.com.cn.fake.test/",
            "http://auto.yangtaoer.com.cn/",
            "https://auto.yangtaoer.com.cn:444/",
            "https://auto.yangtaoer.com.cn@other.test/",
            "file:///C:/",
            "javascript:alert(0)",
            "https://auto.yangtaoer.com.cn/api/artifacts/a",
            "https://auto.yangtaoer.com.cn/official/",
        ] {
            assert!(command(url, message).is_none(), "{url}");
        }
        assert!(internal(
            &Url::parse(&format!("{HOME}api/artifacts/123")).unwrap()
        ));
    }
}
