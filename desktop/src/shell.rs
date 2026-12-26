use crate::Action;
use std::{cell::OnceCell, mem::size_of, ptr::null};
use tao::event_loop::EventLoopProxy;
use windows_sys::{
    Win32::{
        Foundation::{HWND, LPARAM, LRESULT, POINT, WPARAM},
        System::LibraryLoader::GetModuleHandleW,
        UI::{Shell::*, WindowsAndMessaging::*},
    },
    w,
};

pub const CLASS: &str = "AutoDev.Workspace.Windows";
const TRAY: u32 = WM_APP + 414;
const RAISE: u32 = WM_APP + 415;

thread_local! {
    static EVENTS: OnceCell<EventLoopProxy<Action>> = const { OnceCell::new() };
}

pub fn wide(text: &str) -> Vec<u16> {
    text.encode_utf16().chain([0]).collect()
}

pub fn activate_existing() -> bool {
    unsafe {
        let hwnd = FindWindowW(wide(CLASS).as_ptr(), null());
        if hwnd.is_null() {
            return false;
        }
        PostMessageW(hwnd, RAISE, 0, 0);
        SetForegroundWindow(hwnd);
        true
    }
}

pub fn browser(url: &url::Url) {
    if matches!(url.scheme(), "https" | "http")
        && url.host().is_some()
        && url.username().is_empty()
        && url.password().is_none()
    {
        unsafe {
            ShellExecuteW(
                std::ptr::null_mut(),
                w!("open"),
                wide(url.as_str()).as_ptr(),
                null(),
                null(),
                SW_SHOWNORMAL,
            );
        }
    }
}

fn menu(hwnd: HWND) -> Option<Action> {
    unsafe {
        let menu = CreatePopupMenu();
        if menu.is_null() {
            return None;
        }
        AppendMenuW(menu, MF_STRING, 1, w!("打开 AutoDev"));
        AppendMenuW(menu, MF_STRING, 2, w!("桌面偏好设置"));
        AppendMenuW(menu, MF_SEPARATOR, 0, null());
        AppendMenuW(menu, MF_STRING, 3, w!("退出工作台"));
        let mut at = POINT::default();
        GetCursorPos(&mut at);
        SetForegroundWindow(hwnd);
        let command = TrackPopupMenu(
            menu,
            TPM_RETURNCMD | TPM_RIGHTBUTTON,
            at.x,
            at.y,
            0,
            hwnd,
            null(),
        );
        DestroyMenu(menu);
        PostMessageW(hwnd, WM_NULL, 0, 0);
        match command {
            1 => Some(Action::Show),
            2 => Some(Action::Settings),
            3 => Some(Action::Exit),
            _ => None,
        }
    }
}

// Subclass and proxy live on the UI thread. No native handles or pointers cross into JS.
unsafe extern "system" fn callback(
    hwnd: HWND,
    msg: u32,
    wp: WPARAM,
    lp: LPARAM,
    _: usize,
    restart: usize,
) -> LRESULT {
    let event = match msg {
        TRAY => match lp as u32 {
            WM_LBUTTONUP => Some(Action::Show),
            WM_RBUTTONUP => menu(hwnd),
            NIN_BALLOONUSERCLICK => Some(Action::OpenNotice),
            _ => None,
        },
        RAISE => Some(Action::Show),
        _ if restart != 0 && msg as usize == restart => Some(Action::TaskbarCreated),
        _ => return unsafe { DefSubclassProc(hwnd, msg, wp, lp) },
    };
    if let Some(event) = event {
        EVENTS.with(|p| {
            if let Some(proxy) = p.get() {
                let _ = proxy.send_event(event);
            }
        });
    }
    0
}

fn buffer<const N: usize>(s: &str) -> [u16; N] {
    let mut value = [0; N];
    for (entry, c) in value[..N - 1].iter_mut().zip(s.encode_utf16()) {
        *entry = c;
    }
    value
}

pub struct Tray(HWND);

impl Tray {
    pub fn new(hwnd: HWND, proxy: EventLoopProxy<Action>) -> Option<Self> {
        EVENTS.with(|p| {
            let _ = p.set(proxy);
        });
        unsafe {
            let restart = RegisterWindowMessageW(w!("TaskbarCreated"));
            if SetWindowSubclass(hwnd, Some(callback), 1, restart as usize) == 0 {
                return None;
            }
        }
        let tray = Self(hwnd);
        tray.add().then_some(tray)
    }

    fn data(&self) -> NOTIFYICONDATAW {
        NOTIFYICONDATAW {
            cbSize: size_of::<NOTIFYICONDATAW>() as u32,
            hWnd: self.0,
            uID: 1,
            ..Default::default()
        }
    }

    pub fn add(&self) -> bool {
        unsafe {
            let data = NOTIFYICONDATAW {
                uFlags: NIF_MESSAGE | NIF_ICON | NIF_TIP,
                uCallbackMessage: TRAY,
                hIcon: LoadIconW(GetModuleHandleW(null()), std::ptr::without_provenance(1)),
                szTip: buffer("AutoDev · 研发工作台"),
                ..self.data()
            };
            Shell_NotifyIconW(NIM_ADD, &data) != 0
        }
    }

    pub fn notify(&self, text: &str) {
        let data = NOTIFYICONDATAW {
            uFlags: NIF_INFO,
            szInfoTitle: buffer("AutoDev · 任务提醒"),
            szInfo: buffer(text),
            dwInfoFlags: NIIF_INFO | NIIF_NOSOUND | NIIF_RESPECT_QUIET_TIME,
            ..self.data()
        };
        unsafe {
            Shell_NotifyIconW(NIM_MODIFY, &data);
        }
    }
}

impl Drop for Tray {
    fn drop(&mut self) {
        unsafe {
            Shell_NotifyIconW(NIM_DELETE, &self.data());
            RemoveWindowSubclass(self.0, Some(callback), 1);
        }
    }
}
