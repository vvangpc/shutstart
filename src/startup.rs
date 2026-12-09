//! ShutStart's two mutually exclusive logon mechanisms.
use std::ffi::OsStr;
use std::fs::OpenOptions;
use std::io::{self, Read, Write};
use std::os::windows::ffi::OsStrExt;
use std::os::windows::fs::OpenOptionsExt;
use std::os::windows::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::ptr;
use windows_sys::Win32::Foundation::{CloseHandle, WAIT_OBJECT_0};
use windows_sys::Win32::Security::Authentication::Identity::{GetUserNameExW, NameSamCompatible};
use windows_sys::Win32::System::SystemInformation::GetSystemDirectoryW;
use windows_sys::Win32::System::Threading::{
    CREATE_NO_WINDOW, GetExitCodeProcess, INFINITE, WaitForSingleObject,
};
use windows_sys::Win32::UI::Shell::{SEE_MASK_NOCLOSEPROCESS, SHELLEXECUTEINFOW, ShellExecuteExW};
use winreg::RegKey;
use winreg::enums::{HKEY_CURRENT_USER, KEY_QUERY_VALUE, KEY_SET_VALUE, KEY_WOW64_64KEY};

const RUN: &str = r"Software\Microsoft\Windows\CurrentVersion\Run";
const VALUE: &str = "ShutStart";
const TASK: &str = r"\ShutStart\ShutStart Logon";
type Result<T> = std::result::Result<T, String>;

fn run_value() -> io::Result<Option<String>> {
    let key = RegKey::predef(HKEY_CURRENT_USER);
    match key
        .open_subkey_with_flags(RUN, KEY_QUERY_VALUE | KEY_WOW64_64KEY)
        .and_then(|k| k.get_value::<String, _>(VALUE))
    {
        Ok(value) => Ok(Some(value)),
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(e) => Err(e),
    }
}

fn quoted_exe() -> io::Result<String> {
    Ok(format!("\x22{}\x22", std::env::current_exe()?.display()))
}

fn set_run(enabled: bool) -> Result<()> {
    let root = RegKey::predef(HKEY_CURRENT_USER);
    let flags = KEY_SET_VALUE | KEY_WOW64_64KEY;
    let result = if enabled {
        let command = quoted_exe().map_err(|e| e.to_string())?;
        root.create_subkey_with_flags(RUN, flags)
            .and_then(|(key, _)| key.set_value(VALUE, &command))
    } else {
        root.open_subkey_with_flags(RUN, flags)
            .and_then(|key| key.delete_value(VALUE))
    };
    match result {
        Err(e) if !enabled && e.kind() == io::ErrorKind::NotFound => Ok(()),
        other => other.map_err(|e| format!("更新普通自启失败：{e}")),
    }
}

/// A development build must not take over the installed executable's Run entry.
pub fn sync_if_moved() -> Result<()> {
    let exe = std::env::current_exe().map_err(|e| e.to_string())?;
    if cfg!(debug_assertions)
        || exe
            .parent()
            .is_some_and(|dir| dir.ends_with("target/release"))
    {
        return Ok(());
    }
    let registered = run_value().map_err(|e| e.to_string())?;
    let expected = quoted_exe().map_err(|e| e.to_string())?;
    if registered.is_some_and(|v| !v.is_empty() && !v.trim().eq_ignore_ascii_case(&expected)) {
        set_run(true)?;
    }
    Ok(())
}

fn scheduler() -> Result<PathBuf> {
    let mut buf = vec![0u16; 32768];
    let len = unsafe { GetSystemDirectoryW(buf.as_mut_ptr(), buf.len() as u32) } as usize;
    if len == 0 || len >= buf.len() {
        return Err(format!(
            "无法定位任务计划程序：{}",
            io::Error::last_os_error()
        ));
    }
    use std::ffi::OsString;
    use std::os::windows::ffi::OsStringExt;
    Ok(PathBuf::from(OsString::from_wide(&buf[..len])).join("schtasks.exe"))
}

fn task_exists() -> Result<bool> {
    let out = Command::new(scheduler()?)
        .args(["/query", "/tn", TASK, "/hresult"])
        .creation_flags(CREATE_NO_WINDOW)
        .output()
        .map_err(|e| e.to_string())?;
    task_query_result(out.status.code())
}

fn task_query_result(exit_code: Option<i32>) -> Result<bool> {
    match exit_code.map(|code| code as u32) {
        Some(0) => Ok(true),
        // HRESULT_FROM_WIN32(ERROR_FILE_NOT_FOUND / ERROR_PATH_NOT_FOUND).
        Some(0x80070002 | 0x80070003) => Ok(false),
        Some(code) => Err(format!("查询管理员自启任务失败（0x{code:08X}）")),
        None => Err("查询管理员自启任务意外中止".into()),
    }
}

pub fn state() -> Result<(bool, bool)> {
    let task = task_exists()?;
    Ok((
        task || run_value()
            .map_err(|e| e.to_string())?
            .is_some_and(|s| !s.is_empty()),
        task,
    ))
}

fn user_name() -> Result<String> {
    let mut len = 0;
    unsafe { GetUserNameExW(NameSamCompatible, ptr::null_mut(), &mut len) };
    let mut buffer = vec![0u16; len as usize];
    if len == 0 || unsafe { GetUserNameExW(NameSamCompatible, buffer.as_mut_ptr(), &mut len) } == 0
    {
        return Err(format!("读取当前用户失败：{}", io::Error::last_os_error()));
    }
    Ok(String::from_utf16_lossy(&buffer[..len as usize]))
}

fn escape(text: &str) -> String {
    text.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
}

fn task_xml(program: &Path, user: &str) -> String {
    let exe = escape(&program.to_string_lossy());
    let dir = escape(
        &program
            .parent()
            .unwrap_or_else(|| Path::new(""))
            .to_string_lossy(),
    );
    let user = escape(user);
    format!(
        r#"<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>ShutStart 登录时启动</Description></RegistrationInfo>
  <Triggers><LogonTrigger><Enabled>true</Enabled><UserId>{user}</UserId></LogonTrigger></Triggers>
  <Principals><Principal id="Author"><UserId>{user}</UserId><LogonType>InteractiveToken</LogonType><RunLevel>HighestAvailable</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries><StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit><Priority>4</Priority>
  </Settings>
  <Actions Context="Author"><Exec><Command>{exe}</Command><WorkingDirectory>{dir}</WorkingDirectory></Exec></Actions>
</Task>"#
    )
}

fn wide(s: &OsStr) -> Vec<u16> {
    s.encode_wide().chain(Some(0)).collect()
}

fn run_elevated(parameters: &str) -> Result<()> {
    let exe = wide(scheduler()?.as_os_str());
    let verb = wide(OsStr::new("runas"));
    let params = wide(OsStr::new(parameters));
    let mut info: SHELLEXECUTEINFOW = unsafe { std::mem::zeroed() };
    info.cbSize = std::mem::size_of_val(&info) as u32;
    info.fMask = SEE_MASK_NOCLOSEPROCESS;
    info.lpVerb = verb.as_ptr();
    info.lpFile = exe.as_ptr();
    info.lpParameters = params.as_ptr();
    if unsafe { ShellExecuteExW(&mut info) } == 0 {
        return Err(format!(
            "任务计划程序未获授权或无法启动：{}",
            io::Error::last_os_error()
        ));
    }
    let handle = info.hProcess;
    let mut code = 0;
    let result = unsafe {
        if WaitForSingleObject(handle, INFINITE) != WAIT_OBJECT_0
            || GetExitCodeProcess(handle, &mut code) == 0
        {
            Err(io::Error::last_os_error().to_string())
        } else if code != 0 {
            Err(format!("任务计划程序返回 0x{code:08X}"))
        } else {
            Ok(())
        }
    };
    unsafe { CloseHandle(handle) };
    result
}

fn set_task(enabled: bool) -> Result<()> {
    if !enabled {
        return run_elevated(&format!(r#"/delete /tn "{TASK}" /f /hresult"#));
    }
    let xml = task_xml(
        &std::env::current_exe().map_err(|e| e.to_string())?,
        &user_name()?,
    );
    let bytes: Vec<u8> = std::iter::once(0xfeff)
        .chain(xml.encode_utf16())
        .flat_map(u16::to_le_bytes)
        .collect();
    let mut file = tempfile::Builder::new()
        .prefix("ShutStart-")
        .suffix(".xml")
        .tempfile()
        .map_err(|e| e.to_string())?;
    file.write_all(&bytes).map_err(|e| e.to_string())?;
    // Keep the verified definition read-only until schtasks finishes consuming it.
    let path = file.into_temp_path();
    let mut lock = OpenOptions::new()
        .read(true)
        .share_mode(1)
        .open(&path)
        .map_err(|e| e.to_string())?;
    let mut written = Vec::new();
    lock.read_to_end(&mut written).map_err(|e| e.to_string())?;
    if written != bytes {
        return Err("任务定义校验失败".into());
    }
    run_elevated(&format!(
        r#"/create /tn "{TASK}" /xml "{}" /f /hresult"#,
        path.display()
    ))
}

/// On a partial transition callers show the error and re-read state() for the UI.
pub fn apply(enabled: bool, admin: bool) -> Result<(bool, bool)> {
    let old_task = task_exists()?;
    let had_run = run_value()
        .map_err(|e| e.to_string())?
        .is_some_and(|v| !v.is_empty());
    change_mode(enabled, admin, old_task, had_run, set_task, set_run)?;
    state()
}

fn change_mode(
    enabled: bool,
    admin: bool,
    old_task: bool,
    had_run: bool,
    change_task: impl FnOnce(bool) -> Result<()>,
    mut change_run: impl FnMut(bool) -> Result<()>,
) -> Result<()> {
    if enabled && admin {
        if !old_task && let Err(reason) = change_task(true) {
            change_run(true)?;
            return Err(format!("已改用普通权限自启。{reason}"));
        }
        change_run(false)?;
    } else {
        change_run(enabled)?;
        if old_task && let Err(reason) = change_task(false) {
            if enabled && !had_run {
                change_run(false)?;
            }
            return Err(format!("管理员自启任务仍有效。{reason}"));
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn task_targets_calling_user_and_runs_on_battery() {
        let xml = task_xml(Path::new(r"C:\Apps & Tests\ShutStart.exe"), r"PC\用户");
        assert_eq!(xml.matches(r"<UserId>PC\用户</UserId>").count(), 2);
        for field in [
            "InteractiveToken",
            "HighestAvailable",
            "<Priority>4</Priority>",
            "<DisallowStartIfOnBatteries>false",
            "<StopIfGoingOnBatteries>false",
            r"<Command>C:\Apps &amp; Tests\ShutStart.exe</Command>",
        ] {
            assert!(xml.contains(field), "{field}");
        }
    }

    #[test]
    fn task_query_uses_exit_code_independent_of_display_language() {
        assert_eq!(task_query_result(Some(0)), Ok(true));
        for missing in [0x80070002u32, 0x80070003] {
            assert_eq!(task_query_result(Some(missing as i32)), Ok(false));
        }
        assert!(
            task_query_result(Some(0x80070005u32 as i32))
                .unwrap_err()
                .contains("80070005")
        );
        assert!(task_query_result(None).is_err());
    }

    #[test]
    fn existing_v15_task_uses_same_identity_and_needs_no_new_consent() {
        assert_eq!(TASK, r"\ShutStart\ShutStart Logon");
        assert_eq!(VALUE, "ShutStart");
        let mut registry_changes = Vec::new();
        change_mode(
            true,
            true,
            true,
            false,
            |_| panic!("existing task must be reused"),
            |on| {
                registry_changes.push(on);
                Ok(())
            },
        )
        .unwrap();
        assert_eq!(registry_changes, [false]);
    }

    #[test]
    fn refused_admin_create_falls_back_and_refused_delete_rolls_back() {
        let mut registry_changes = Vec::new();
        let message = change_mode(
            true,
            true,
            false,
            false,
            |_| Err("取消".into()),
            |on| {
                registry_changes.push(on);
                Ok(())
            },
        )
        .unwrap_err();
        assert!(message.contains("普通权限"));
        assert_eq!(registry_changes, [true]);
        registry_changes.clear();
        let message = change_mode(
            true,
            false,
            true,
            false,
            |_| Err("取消".into()),
            |on| {
                registry_changes.push(on);
                Ok(())
            },
        )
        .unwrap_err();
        assert!(message.contains("仍有效"));
        assert_eq!(registry_changes, [true, false]);
    }
}
