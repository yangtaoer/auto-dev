use crate::Action;
use std::{cell::OnceCell, mem::size_of, ptr::null};
use std::{
    os::windows::ffi::{OsStrExt, OsStringExt},
    path::{Path, PathBuf},
    sync::mpsc::Sender,
};
use windows_sys::Win32::UI::{Controls::Dialogs::*, Input::KeyboardAndMouse::*};
use windows_sys::{
    Win32::{
        Foundation::{HWND, LPARAM, LRESULT, POINT, WPARAM},
        System::LibraryLoader::GetModuleHandleW,
        UI::{Shell::*, WindowsAndMessaging::*},
    },
    w,
};

#[cfg(not(feature = "local-fixture"))]
pub const TITLE: &str = "AutoDev · 研发工作台";
#[cfg(feature = "local-fixture")]
pub const TITLE: &str = "AutoDev QA · 研发工作台";
const TRAY: u32 = WM_APP + 414;
const RAISE: u32 = WM_APP + 415;

thread_local! {
    static UPDATE: std::cell::RefCell<String> = const {std::cell::RefCell::new(String::new())};
    static EVENTS: OnceCell<Sender<Action>> = const { OnceCell::new() };
}

pub fn wide(text: &str) -> Vec<u16> {
    text.encode_utf16().chain([0]).collect()
}

pub fn activate_existing(raise: bool) -> bool {
    unsafe {
        let hwnd = FindWindowW(null(), wide(TITLE).as_ptr());
        if hwnd.is_null() {
            return false;
        }
        if raise {
            PostMessageW(hwnd, RAISE, 0, 0);
            SetForegroundWindow(hwnd);
        }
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
        let update = UPDATE.with_borrow(|version| {
            if version.is_empty() {
                "在线升级".to_owned()
            } else {
                format!("可升级至 {version}")
            }
        });
        AppendMenuW(menu, MF_STRING, 4, wide(&update).as_ptr());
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
            4 => Some(Action::Updates),
            _ => None,
        }
    }
}

// Relay native messages via the main UI queue to avoid reentrancy in the window procedure.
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
        WM_SYSKEYDOWN if wp as u16 == VK_LEFT && lp & (1 << 29) != 0 && lp & (1 << 30) == 0 => {
            Some(Action::Key(hwnd as isize, "back"))
        }
        WM_KEYDOWN if lp & (1 << 30) == 0 => {
            let ctrl = unsafe { GetKeyState(VK_CONTROL as i32) } < 0;
            let name = match (ctrl, wp as u16) {
                (true, VK_N) => "new",
                (true, VK_OEM_COMMA) => "settings",
                (true, VK_F) => "search",
                (true, VK_1) => "home",
                (true, VK_2) => "records",
                (true, VK_J) => "downloads",
                (_, VK_F5) => "refresh",
                (_, VK_ESCAPE) => "cancel",
                _ => return unsafe { DefSubclassProc(hwnd, msg, wp, lp) },
            };
            Some(Action::Key(hwnd as isize, name))
        }
        RAISE => Some(Action::Show),
        _ if restart != 0 && msg as usize == restart => Some(Action::TaskbarCreated),
        _ => return unsafe { DefSubclassProc(hwnd, msg, wp, lp) },
    };
    if let Some(event) = event {
        EVENTS.with(|p| {
            if let Some(proxy) = p.get() {
                let _ = proxy.send(event);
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
    pub fn new(hwnd: HWND, proxy: Sender<Action>) -> Option<Self> {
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

    fn tip() -> [u16; 128] {
        UPDATE.with_borrow(|version| {
            if version.is_empty() {
                buffer("AutoDev · 研发工作台")
            } else {
                buffer(&format!("AutoDev · 可升级至 {version}"))
            }
        })
    }
    pub fn set_update(&self, target: &str) {
        let changed = UPDATE.with_borrow_mut(|previous| {
            if previous == target {
                return false;
            }
            *previous = target.to_owned();
            true
        });
        if changed {
            let data = NOTIFYICONDATAW {
                uFlags: NIF_TIP,
                szTip: Self::tip(),
                ..self.data()
            };
            unsafe {
                Shell_NotifyIconW(NIM_MODIFY, &data);
            }
        }
    }
    pub fn add(&self) -> bool {
        unsafe {
            let data = NOTIFYICONDATAW {
                uFlags: NIF_MESSAGE | NIF_ICON | NIF_TIP,
                uCallbackMessage: TRAY,
                hIcon: LoadIconW(GetModuleHandleW(null()), std::ptr::without_provenance(1)),
                szTip: Self::tip(),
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
pub fn handle(win: &slint::Window) -> Option<HWND> {
    use raw_window_handle::{HasWindowHandle, RawWindowHandle};
    match win.window_handle().window_handle().ok()?.as_raw() {
        RawWindowHandle::Win32(w) => Some(w.hwnd.get() as HWND),
        _ => None,
    }
}

pub fn hook_child(hwnd: HWND) {
    unsafe {
        SetWindowSubclass(hwnd, Some(callback), 1, 0);
    }
}

pub fn visible(hwnd: HWND, show: bool) {
    unsafe {
        ShowWindow(
            hwnd,
            if show {
                if IsIconic(hwnd) != 0 {
                    SW_RESTORE
                } else {
                    SW_SHOW
                }
            } else {
                SW_HIDE
            },
        );
        if show {
            SetForegroundWindow(hwnd);
        }
    }
}
pub fn foreground(hwnd: HWND) -> bool {
    unsafe { GetForegroundWindow() == hwnd }
}
pub fn folder(file: &Path) {
    let Some(f) = file.parent().filter(|p| p.is_absolute() && p.is_dir()) else {
        return;
    };
    let path: Vec<u16> = f.as_os_str().encode_wide().chain([0]).collect();
    unsafe {
        ShellExecuteW(
            std::ptr::null_mut(),
            w!("open"),
            path.as_ptr(),
            null(),
            null(),
            SW_SHOWNORMAL,
        );
    }
}
fn suggested(filename: &str) -> String {
    let base = filename.rsplit(['\\', '/']).next().unwrap_or("");
    let name: String = base
        .chars()
        .filter(|c| !c.is_control() && !r#"<>:"|?*"#.contains(*c))
        .take(160)
        .collect();
    let name = name.trim_matches(['.', ' ']);
    if name.is_empty() {
        "AutoDev-download".into()
    } else {
        name.into()
    }
}
pub fn choose_file(owner: HWND, save_as: Option<&str>) -> Option<PathBuf> {
    let mut buffer = vec![0u16; 32768];
    if let Some(file) = save_as {
        let default = wide(&suggested(file));
        buffer[..default.len()].copy_from_slice(&default);
    }
    let mut info = OPENFILENAMEW {
        lStructSize: size_of::<OPENFILENAMEW>() as u32,
        hwndOwner: owner,
        lpstrFile: buffer.as_mut_ptr(),
        nMaxFile: buffer.len() as u32,
        lpstrFilter: w!("所有文件\0*.*\0"),
        lpstrTitle: if save_as.is_some() {
            w!("保存文件 · 请选择未占用的文件名")
        } else {
            w!("添加附件")
        },
        Flags: OFN_EXPLORER
            | OFN_NOCHANGEDIR
            | OFN_PATHMUSTEXIST
            | if save_as.is_none() {
                OFN_FILEMUSTEXIST
            } else {
                0
            },
        ..Default::default()
    };
    let result = unsafe {
        if save_as.is_some() {
            GetSaveFileNameW(&mut info)
        } else {
            GetOpenFileNameW(&mut info)
        }
    };
    if result == 0 {
        return None;
    }
    let length = buffer.iter().position(|v| *v == 0)?;
    Some(PathBuf::from(std::ffi::OsString::from_wide(
        &buffer[..length],
    )))
}
#[cfg(test)]
mod tests {
    #[test]
    fn download_names_cannot_choose_a_directory() {
        assert_eq!(
            super::suggested(r"C:\outside\..\folder/release.zip"),
            "release.zip"
        );
        assert_eq!(super::suggested("../.."), "AutoDev-download");
        assert_eq!(super::suggested("log:unsafe"), "logunsafe");
    }
}
