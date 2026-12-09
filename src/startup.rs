//! ShutStart's two mutually exclusive logon mechanisms.
use std::ffi::OsStr;
use std::fs::OpenOptions;
use std::io::{self, Read, Write};
use std::os::windows::ffi::OsStrExt;
use std::os::windows::fs::OpenOptionsExt;
use std::os::windows::io::AsRawHandle;
use std::os::windows::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::ptr;
use windows_sys::Win32::Foundation::{CloseHandle, WAIT_OBJECT_0, WAIT_TIMEOUT};
use windows_sys::Win32::Security::Authentication::Identity::{GetUserNameExW, NameSamCompatible};
use windows_sys::Win32::System::SystemInformation::GetSystemDirectoryW;
use windows_sys::Win32::System::Threading::{
    CREATE_NO_WINDOW, GetExitCodeProcess, INFINITE, WaitForSingleObject,
};
use windows_sys::Win32::UI::Shell::{
    PathIsNetworkPathW, SEE_MASK_NOCLOSEPROCESS, SHELLEXECUTEINFOW, ShellExecuteExW,
};
use winreg::RegKey;
use winreg::enums::{HKEY_CURRENT_USER, KEY_QUERY_VALUE, KEY_SET_VALUE, KEY_WOW64_64KEY};

const RUN: &str = r"Software\Microsoft\Windows\CurrentVersion\Run";
pub(crate) const VALUE: &str = "ShutStart";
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

fn set_run_command(command: Option<&str>) -> Result<()> {
    let root = RegKey::predef(HKEY_CURRENT_USER);
    let flags = KEY_SET_VALUE | KEY_WOW64_64KEY;
    let result = if let Some(command) = command {
        root.create_subkey_with_flags(RUN, flags)
            .and_then(|(key, _)| key.set_value(VALUE, &command))
    } else {
        root.open_subkey_with_flags(RUN, flags)
            .and_then(|key| key.delete_value(VALUE))
    };
    match result {
        Err(e) if command.is_none() && e.kind() == io::ErrorKind::NotFound => Ok(()),
        other => other.map_err(|e| format!("更新普通自启失败：{e}")),
    }
}

fn should_repair_run(exe: &Path, registered: &str, cargo_out_dir: &Path) -> bool {
    let command = registered.trim();
    let stored = command
        .strip_prefix('"')
        .and_then(|s| s.strip_suffix('"'))
        .unwrap_or(command);
    let previous = Path::new(stored);
    // Own Run entries contain one absolute executable path. Preserve custom
    // commands, and never replace a working registration when a copy is run.
    if stored.contains('"')
        || !previous.is_absolute()
        || !previous
            .extension()
            .is_some_and(|s| s.eq_ignore_ascii_case("exe"))
        || previous.as_os_str().eq_ignore_ascii_case(exe.as_os_str())
    {
        return false;
    }
    let Some(dir) = exe.parent() else {
        return false;
    };
    // Cargo's OUT_DIR is <profile>/build/<package-hash>/out regardless of
    // the target triple, profile name, or CARGO_TARGET_DIR.
    if cargo_out_dir.ancestors().nth(3).is_some_and(|profile| {
        dir.ancestors()
            .any(|p| p.as_os_str().eq_ignore_ascii_case(profile.as_os_str()))
    }) {
        return false;
    }
    // A disconnected share or mapped drive is not evidence that an executable
    // was moved. Avoid blocking logon on filesystem probes to either share.
    if [exe, previous]
        .iter()
        .any(|p| unsafe { PathIsNetworkPathW(wide(p.as_os_str()).as_ptr()) != 0 })
    {
        return false;
    }
    // Recognize a Cargo tree that was moved after compiling as well.
    let profile = if dir
        .file_name()
        .is_some_and(|n| n == "deps" || n == "examples")
    {
        dir.parent().unwrap_or(dir)
    } else {
        dir
    };
    !profile.join(".cargo-lock").is_file() && matches!(previous.try_exists(), Ok(false))
}

pub fn sync_if_moved() -> Result<()> {
    if cfg!(debug_assertions) {
        return Ok(());
    }
    let Some(registered) = run_value().map_err(|e| e.to_string())? else {
        return Ok(());
    };
    let exe = std::env::current_exe().map_err(|e| e.to_string())?;
    if should_repair_run(&exe, &registered, Path::new(env!("OUT_DIR"))) {
        // Repairing a path must preserve a soft disable from Task Manager.
        set_run_command(Some(&quoted_exe().map_err(|e| e.to_string())?))?;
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
    let mut query = Command::new(scheduler()?)
        .args(["/query", "/tn", TASK, "/hresult"])
        .creation_flags(CREATE_NO_WINDOW)
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .map_err(|e| e.to_string())?;
    // A stalled scheduler RPC should not keep a settings operation waiting
    // indefinitely. Only this read-only query may be terminated on timeout.
    match unsafe { WaitForSingleObject(query.as_raw_handle(), 3_000) } {
        WAIT_OBJECT_0 => task_query_result(query.wait().map_err(|e| e.to_string())?.code()),
        wait => {
            let error = if wait == WAIT_TIMEOUT {
                "查询管理员自启任务超时".to_string()
            } else {
                io::Error::last_os_error().to_string()
            };
            if query.kill().is_ok() {
                let _ = query.wait();
            }
            Err(error)
        }
    }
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
    if task {
        return Ok((true, true));
    }
    let command = run_value().map_err(|e| e.to_string())?;
    let enabled = command.as_deref().is_some_and(|s| !s.is_empty())
        && crate::inventory::user_run_approved(VALUE).map_err(|e| e.to_string())?;
    Ok((enabled, false))
}

pub(crate) fn run_soft_disabled() -> Result<bool> {
    let command = run_value().map_err(|e| e.to_string())?;
    Ok(command.as_deref().is_some_and(|s| !s.is_empty())
        && !crate::inventory::user_run_approved(VALUE).map_err(|e| e.to_string())?)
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
    let previous = run_value().map_err(|e| e.to_string())?;
    let approved = crate::inventory::user_run_approved(VALUE).map_err(|e| e.to_string())?;
    let active_run = approved && previous.as_deref().is_some_and(|v| !v.is_empty());
    let expected = quoted_exe().map_err(|e| e.to_string())?;
    change_mode(enabled, admin, old_task, active_run, set_task, |change| {
        update_run(
            change,
            previous.as_deref(),
            approved,
            &expected,
            set_run_command,
            |on| crate::inventory::set_user_run_approval(VALUE, on).map_err(|e| e.to_string()),
        )
    })?;
    state()
}

#[derive(Copy, Clone, Debug, PartialEq)]
enum RunChange {
    Enable,
    Remove,
    UndoEnable,
}

fn update_run(
    change: RunChange,
    previous: Option<&str>,
    approved: bool,
    expected: &str,
    mut command: impl FnMut(Option<&str>) -> Result<()>,
    mut approval: impl FnMut(bool) -> Result<()>,
) -> Result<()> {
    match change {
        RunChange::Remove => command(None),
        RunChange::Enable => {
            command(Some(expected))?;
            if let Err(error) = approval(true) {
                command(previous)
                    .map_err(|rollback| format!("{error}。恢复普通自启命令失败：{rollback}"))?;
                return Err(error);
            }
            Ok(())
        }
        RunChange::UndoEnable => {
            // Keep the original command and Task Manager switch if removal
            // of the elevated task failed after enabling normal logon.
            approval(approved)?;
            command(previous)
        }
    }
}

fn change_mode(
    enabled: bool,
    admin: bool,
    old_task: bool,
    had_run: bool,
    mut change_task: impl FnMut(bool) -> Result<()>,
    mut change_run: impl FnMut(RunChange) -> Result<()>,
) -> Result<()> {
    if enabled && admin {
        if !old_task && let Err(reason) = change_task(true) {
            if !had_run {
                change_run(RunChange::Enable)
                    .map_err(|fallback| format!("{reason}。普通自启也未能启用：{fallback}"))?;
            }
            return Err(format!("已改用普通权限自启。{reason}"));
        }
        if had_run && let Err(error) = change_run(RunChange::Remove) {
            // The old Run value is still active. Roll back only a task created
            // by this transition, never a task that pre-dated this request.
            if !old_task && let Err(rollback) = change_task(false) {
                return Err(format!(
                    "{error}。撤销新建任务失败：{rollback}。两种自启可能同时生效。"
                ));
            }
            return Err(error);
        }
    } else {
        if enabled || had_run {
            change_run(if enabled {
                RunChange::Enable
            } else {
                RunChange::Remove
            })?;
        }
        if old_task && let Err(reason) = change_task(false) {
            if enabled && !had_run {
                change_run(RunChange::UndoEnable).map_err(|rollback| {
                    format!("{reason}。撤销新建普通自启失败：{rollback}。两种自启可能同时生效。")
                })?;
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
    fn cargo_outputs_and_live_registrations_are_never_implicitly_rebound() {
        let temp = tempfile::tempdir().unwrap();
        let original = temp.path().join("original").join("ShutStart.exe");
        let stored = format!(r#""{}""#, original.display());
        let standalone = temp.path().join("moved").join("ShutStart.exe");
        for dir in [
            "target/release",
            "target/x86_64-pc-windows-msvc/release",
            "custom cargo directory/release",
            "custom/x86_64-pc-windows-gnu/tested",
        ] {
            let profile = temp.path().join(dir);
            let out = profile.join("build/shutstart-hash/out");
            for binary in ["ShutStart.exe", "deps/ShutStart-hash.exe"] {
                assert!(!should_repair_run(&profile.join(binary), &stored, &out));
            }
            assert!(
                should_repair_run(&standalone, &stored, &out),
                "registered executable was moved"
            );
            assert!(!should_repair_run(&standalone, "", &out));
            assert!(!should_repair_run(
                &standalone,
                &format!("{stored} --settings"),
                &out
            ));
        }
        let other_build = temp.path().join("builder/profile/build/package/out");
        let moved_cargo = temp.path().join("moved build/profile");
        std::fs::create_dir_all(&moved_cargo).unwrap();
        std::fs::write(moved_cargo.join(".cargo-lock"), []).unwrap();
        assert!(!should_repair_run(
            &moved_cargo.join("ShutStart.exe"),
            &stored,
            &other_build
        ));
        std::fs::create_dir_all(original.parent().unwrap()).unwrap();
        std::fs::write(&original, []).unwrap();
        assert!(
            !should_repair_run(&standalone, &stored, &other_build),
            "original installation still exists"
        );
    }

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
        assert!(registry_changes.is_empty());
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
        assert_eq!(registry_changes, [RunChange::Enable]);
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
        assert_eq!(registry_changes, [RunChange::Enable, RunChange::UndoEnable]);
    }

    #[test]
    fn registry_cleanup_failure_rolls_back_only_a_new_task() {
        for existing_task in [false, true] {
            let mut changes = Vec::new();
            let message = change_mode(
                true,
                true,
                existing_task,
                true,
                |on| {
                    changes.push(on);
                    Ok(())
                },
                |on| {
                    assert_eq!(on, RunChange::Remove);
                    Err("Run 值拒绝访问".into())
                },
            )
            .unwrap_err();
            assert!(message.contains("拒绝访问"));
            assert_eq!(
                changes,
                if existing_task {
                    vec![]
                } else {
                    vec![true, false]
                }
            );
        }
        let message = change_mode(
            true,
            true,
            false,
            true,
            |_| Err("取消".into()),
            |_| panic!("the existing normal registration remains active"),
        )
        .unwrap_err();
        assert!(message.contains("取消"));
    }

    #[test]
    fn explicit_normal_startup_reenables_task_manager_switch_and_can_restore_it() {
        let mut command = Some("original".to_string());
        let mut approved = false;
        for (change, expected_cmd, expected_approval) in [
            (RunChange::Enable, "current", true),
            (RunChange::UndoEnable, "original", false),
        ] {
            update_run(
                change,
                Some("original"),
                false,
                "current",
                |value| {
                    command = value.map(str::to_owned);
                    Ok(())
                },
                |value| {
                    approved = value;
                    Ok(())
                },
            )
            .unwrap();
            assert_eq!(command.as_deref(), Some(expected_cmd));
            assert_eq!(approved, expected_approval);
        }
    }

    #[test]
    fn refusal_to_update_approval_restores_the_prior_run_command() {
        let mut commands = Vec::new();
        let error = update_run(
            RunChange::Enable,
            None,
            false,
            "current",
            |value| {
                commands.push(value.map(str::to_owned));
                Ok(())
            },
            |_| Err("注册表拒绝访问".into()),
        )
        .unwrap_err();
        assert_eq!(commands, [Some("current".to_owned()), None]);
        assert!(error.contains("拒绝访问"));
    }
}
