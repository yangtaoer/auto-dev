//! Opt-in per-Windows-user registration. Only the two commands we own can be changed.
//! The integration client never reads or writes the Windows logon key.
use crate::shell::wide;
use std::ptr::null_mut;
use windows_sys::{
    Win32::{
        Foundation::{ERROR_FILE_NOT_FOUND, ERROR_PATH_NOT_FOUND, ERROR_SUCCESS},
        System::Registry::*,
    },
    w,
};

#[cfg(not(any(test, feature = "local-fixture")))]
const KEY: &str = r"Software\Microsoft\Windows\CurrentVersion\Run";
#[cfg(any(test, feature = "local-fixture"))]
const KEY: &str = r"Software\AutoDev\TestStartup";
const NAME: *const u16 = w!("AutoDevWorkspace");

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum Mode {
    #[default]
    Off,
    Window,
    Tray,
}

fn command(path: &str, mode: Mode) -> Result<String, &'static str> {
    let option = match mode {
        Mode::Off => return Ok(String::new()),
        Mode::Window => "--startup",
        Mode::Tray => "--startup-tray",
    };
    let line = format!("\"{path}\" {option}");
    if path.is_empty() || path.contains(['"', '\0']) || line.encode_utf16().count() >= 260 {
        return Err("安装路径无法用于自启动，请选择较短的安装目录。");
    }
    Ok(line)
}

fn exe() -> Result<String, &'static str> {
    std::env::current_exe()
        .ok()
        .and_then(|p| p.into_os_string().into_string().ok())
        .ok_or("无法识别程序路径。")
}

pub fn read() -> Result<Mode, &'static str> {
    let mut value = [0u16; 261];
    let mut bytes = size_of_val(&value) as u32;
    let result = unsafe {
        RegGetValueW(
            HKEY_CURRENT_USER,
            wide(KEY).as_ptr(),
            NAME,
            RRF_RT_REG_SZ,
            null_mut(),
            value.as_mut_ptr().cast(),
            &mut bytes,
        )
    };
    match result {
        ERROR_FILE_NOT_FOUND | ERROR_PATH_NOT_FOUND => return Ok(Mode::Off),
        ERROR_SUCCESS => (),
        _ => return Err("无法读取 Windows 自启动项，请检查系统权限。"),
    }
    let path = exe()?;
    for mode in [Mode::Window, Mode::Tray] {
        if wide(&command(&path, mode)?) == value[..bytes as usize / 2] {
            return Ok(mode);
        }
    }
    Err("同名自启动项指向其他程序或目录，已保留原设置。")
}

pub fn set(mode: Mode) -> Result<(), &'static str> {
    if read()? == mode {
        return Ok(());
    }
    let key = wide(KEY);
    let result = if mode == Mode::Off {
        unsafe { RegDeleteKeyValueW(HKEY_CURRENT_USER, key.as_ptr(), NAME) }
    } else {
        let data = wide(&command(&exe()?, mode)?);
        unsafe {
            RegSetKeyValueW(
                HKEY_CURRENT_USER,
                key.as_ptr(),
                NAME,
                REG_SZ,
                data.as_ptr().cast(),
                (data.len() * 2) as u32,
            )
        }
    };
    if result == ERROR_SUCCESS && read()? == mode {
        Ok(())
    } else {
        Err("未能保存自启动设置，请检查 Windows 启动应用权限。")
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_quoted_program_path_and_fixed_launch_modes() {
        let path = r"D:\项目 文件\AutoDev.exe";
        assert_eq!(
            command(path, Mode::Window).unwrap(),
            format!("\"{path}\" --startup")
        );
        assert_eq!(
            command(path, Mode::Tray).unwrap(),
            format!("\"{path}\" --startup-tray")
        );
        assert!(command(&"a".repeat(255), Mode::Window).is_err());
        assert!(command("x\" y", Mode::Window).is_err());
        assert!(!KEY.ends_with(r"\Run"));
    }
}
