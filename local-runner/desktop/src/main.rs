#![windows_subsystem = "windows"]

mod config;
mod monitor;

use config::Config;
use monitor::{Monitor, Selection};
use serde::Deserialize;
use serde_json::{Value, json};
use std::{
    os::windows::process::CommandExt,
    process::Command,
    sync::{Arc, Mutex, mpsc},
    thread,
};
use tao::{
    dpi::{LogicalSize, PhysicalPosition},
    event::{Event, WindowEvent},
    event_loop::{ControlFlow, EventLoopBuilder},
    platform::windows::IconExtWindows,
    window::{Icon, WindowBuilder},
};
use windows_sys::Win32::UI::WindowsAndMessaging::{MB_ICONERROR, MessageBoxW};
use wry::{NewWindowResponse, WebViewBuilder, WebViewBuilderExtWindows};

const VERSION: &str = include_str!("../../../VERSION");
const HTML: &str = include_str!("../ui/index.html");

#[derive(Deserialize)]
struct Request {
    id: u64,
    #[serde(flatten)]
    command: Action,
}

#[derive(Deserialize)]
#[serde(tag = "action", rename_all = "camelCase", deny_unknown_fields)]
enum Action {
    Info,
    Health,
    Tasks,
    Detail {
        task: String,
    },
    Logs,
    Aliases,
    SaveAliases {
        key: String,
        previous: Vec<String>,
        aliases: Vec<String>,
    },
    Control {
        operation: Operation,
    },
    Watch {
        task: Option<String>,
        generation: u64,
    },
}

#[derive(Deserialize, PartialEq, Debug)]
#[serde(rename_all = "lowercase")]
enum Operation {
    Start,
    Stop,
    Restart,
}

struct App {
    config: Config,
    monitor: Monitor,
    writes: Mutex<()>,
}

impl App {
    fn execute(&self, command: Action) -> Result<Value, String> {
        let c = &self.config;
        match command {
            Action::Info => Ok(
                json!({"runner":c.runner,"port":c.port,"configured":c.configured,"version":VERSION.trim()}),
            ),
            Action::Health => self.monitor.health(),
            Action::Tasks => self.monitor.tasks(),
            Action::Detail { task } => self.monitor.detail(&task),
            Action::Logs => c.logs(),
            Action::Aliases => c.aliases(),
            Action::SaveAliases {
                key,
                previous,
                aliases,
            } => {
                let _guard = self
                    .writes
                    .try_lock()
                    .map_err(|_| "正在保存或控制执行器，请稍后重试。")?;
                c.save_aliases(&key, previous, aliases)
            }
            Action::Control { operation } => {
                let _guard = self.writes.try_lock().map_err(|_| "已有操作正在执行。")?;
                if !c.configured {
                    return Err("请先运行 local-runner\\install.ps1 并配置 .env.runner。".into());
                }
                let ps = std::env::var_os("SystemRoot").ok_or("无法定位 Windows PowerShell")?;
                let result = Command::new(
                    std::path::PathBuf::from(ps)
                        .join("System32/WindowsPowerShell/v1.0/powershell.exe"),
                )
                .args([
                    "-NoProfile",
                    "-NonInteractive",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                ])
                .arg(c.root.join("local-runner/desktop-control.ps1"))
                .arg("-Action")
                .arg(format!("{operation:?}"))
                .arg("-Port")
                .arg(c.port.to_string())
                .env("AUTODEV_DESKTOP_RUNNER_ID", &c.runner)
                .current_dir(&c.root)
                .creation_flags(0x08000000) // CREATE_NO_WINDOW
                .output()
                .map_err(|e| format!("无法运行本机控制脚本 · {e}"))?;
                let stdout = String::from_utf8_lossy(&result.stdout).trim().to_owned();
                if !result.status.success() {
                    let error = String::from_utf8_lossy(&result.stderr);
                    return Err(error
                        .lines()
                        .next()
                        .filter(|s| !s.is_empty())
                        .unwrap_or("操作失败，请检查执行器日志。")
                        .to_owned());
                }
                Ok(json!(stdout))
            }
            Action::Watch { .. } => unreachable!(),
        }
    }
}

fn run() -> Result<(), String> {
    let config = Config::load()?;
    let app = Arc::new(App {
        monitor: Monitor::new(config.port),
        config,
        writes: Mutex::new(()),
    });
    let events = EventLoopBuilder::<Value>::with_user_event().build();
    let icon = Icon::from_path(app.config.root.join("app/static/brand/favicon.ico"), None).ok();
    let mut builder = WindowBuilder::new()
        .with_title("AutoDev 执行器")
        .with_window_icon(icon)
        .with_min_inner_size(LogicalSize::new(760., 500.))
        .with_inner_size(LogicalSize::new(1190., 715.));
    if let Some(m) = events.primary_monitor() {
        let dpi = m.scale_factor();
        let screen = m.size().to_logical::<f64>(dpi);
        let size = LogicalSize::new(
            1190_f64.min(screen.width - 48.),
            715_f64.min(screen.height - 110.),
        );
        let origin = m.position();
        builder = builder
            .with_inner_size(size)
            .with_position(PhysicalPosition::new(
                origin.x + ((screen.width - size.width) * dpi / 2.) as i32,
                origin.y + ((screen.height - size.height - 52.).max(0.) * dpi / 2.) as i32,
            ));
    }
    let window = builder.build(&events).map_err(|e| e.to_string())?;
    let proxy = events.create_proxy();
    let stream_proxy = proxy.clone();
    let (tx, rx) = mpsc::channel();
    let quit = tx.clone();
    let monitor = app.monitor.clone();
    let mut worker = Some(thread::spawn(move || {
        monitor.stream(rx, |msg| {
            let _ = stream_proxy.send_event(msg);
        })
    }));
    let page = HTML
        .replace("/*styles*/", include_str!("../ui/style.css"))
        .replace("/*application*/", include_str!("../ui/app.js"));
    // NavigateToString starts as a data: navigation, then WebView2 reports
    // about:blank as the document origin. Only the embedded page may load.
    let loaded = std::cell::Cell::new(false);
    let webview = WebViewBuilder::new()
        .with_incognito(true)
        .with_devtools(false)
        .with_default_context_menus(false)
        .with_browser_accelerator_keys(false)
        .with_hotkeys_zoom(false)
        .with_navigation_handler(move |url| {
            (url == "about:blank" || url.starts_with("data:text/html")) && !loaded.replace(true)
        })
        .with_new_window_req_handler(|_, _| NewWindowResponse::Deny)
        .with_html(page)
        .with_ipc_handler(move |message| {
            let Ok(request) = serde_json::from_str::<Request>(message.body()) else {
                return;
            };
            if let Action::Watch { task, generation } = request.command {
                let _ = tx.send(Selection::View { task, generation });
                return;
            }
            let (app, proxy) = (app.clone(), proxy.clone());
            thread::spawn(move || {
                let id = request.id;
                let reply = match app.execute(request.command) {
                    Ok(data) => json!({"id":id,"data":data}),
                    Err(error) => json!({"id":id,"error":error}),
                };
                let _ = proxy.send_event(reply);
            });
        })
        .build(&window)
        .map_err(|e| format!("窗口加载失败，请检查 Microsoft Edge WebView2 运行时。\n{e}"))?;
    events.run(move |event, _, flow| {
        *flow = ControlFlow::Wait;
        match event {
            Event::UserEvent(msg) => {
                let _ = webview.evaluate_script(&format!("window.receive({msg})"));
            }
            Event::WindowEvent {
                event: WindowEvent::CloseRequested,
                ..
            } => {
                window.set_visible(false);
                let _ = quit.send(Selection::Quit);
                if let Some(thread) = worker.take() {
                    let _ = thread.join();
                }
                *flow = ControlFlow::Exit;
            }
            _ => {}
        }
    })
}

fn main() {
    if let Err(error) = run() {
        let message: Vec<_> = error.encode_utf16().chain([0]).collect();
        let title: Vec<_> = "AutoDev 执行器".encode_utf16().chain([0]).collect();
        // Both UTF-16 buffers are terminated and live for the modal dialog.
        unsafe {
            MessageBoxW(
                std::ptr::null_mut(),
                message.as_ptr(),
                title.as_ptr(),
                MB_ICONERROR,
            );
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_typed_controls_are_accepted() {
        for payload in [
            r#"{"id":1,"action":"control","operation":"stop -Force"}"#,
            r#"{"id":1,"action":"control","operation":"stop","path":"other.ps1"}"#,
            r#"{"id":1,"action":"shell","command":"echo"}"#,
        ] {
            assert!(serde_json::from_str::<Request>(payload).is_err());
        }
    }

    #[test]
    fn rejects_arbitrary_monitor_routes() {
        let monitor = Monitor::new(1);
        for id in ["..", "x?limit=1", "/", "x#fragment", ""] {
            assert_eq!(monitor.detail(id).unwrap_err(), "无效任务编号");
        }
    }
}
