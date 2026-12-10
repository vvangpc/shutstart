use std::ffi::OsStr;
use std::io;
use std::mem::{size_of, zeroed};
use std::os::windows::{
    ffi::OsStrExt,
    io::{FromRawHandle, OwnedHandle},
    process::CommandExt,
};
use std::path::{Path, PathBuf};
use std::process::Command;
use std::ptr::{null, null_mut};
use windows::Win32::{
    System::{
        Com::{CLSCTX_LOCAL_SERVER, CoCreateInstance, IDispatch, IServiceProvider},
        Variant::VARIANT,
    },
    UI::Shell::{
        IShellBrowser, IShellDispatch2, IShellFolderViewDual, IShellWindows, SID_STopLevelBrowser,
        SVGIO_BACKGROUND, SWC_DESKTOP, SWFO_NEEDDISPATCH, ShellWindows,
    },
};
use windows::core::{BSTR, HRESULT, Interface};
use windows_sys::Win32::{
    Foundation::{ERROR_CANCELLED, HWND},
    Security::{GetTokenInformation, TOKEN_ELEVATION, TOKEN_QUERY, TokenElevation},
    System::{
        Com::{COINIT_APARTMENTTHREADED, CoInitializeEx, CoUninitialize},
        Environment::ExpandEnvironmentStringsW,
        Threading::{
            CREATE_NEW_PROCESS_GROUP, CREATE_NO_WINDOW, OpenProcess, OpenProcessToken,
            PROCESS_QUERY_LIMITED_INFORMATION,
        },
    },
    UI::{
        Shell::{
            IsUserAnAdmin, SEE_MASK_FLAG_NO_UI, SEE_MASK_NOASYNC, SHELLEXECUTEINFOW, SHGFI_EXETYPE,
            SHGetFileInfoW, ShellExecuteExW,
        },
        WindowsAndMessaging::{
            GetForegroundWindow, GetWindowThreadProcessId, SW_HIDE, SW_SHOWNORMAL,
        },
    },
};

fn wide(s: impl AsRef<OsStr>) -> Result<Vec<u16>, String> {
    let mut encoded: Vec<_> = s.as_ref().encode_wide().collect();
    if encoded.contains(&0) {
        return Err("路径或参数中含有空字符".into());
    }
    encoded.push(0);
    Ok(encoded)
}

fn resolve(s: &str) -> Result<PathBuf, String> {
    let s = s.trim().trim_matches('"');
    let input = wide(s)?;
    if !s.contains('%') {
        return Ok(PathBuf::from(s));
    }
    let mut buffer = Vec::<u16>::new();
    loop {
        let needed = unsafe {
            ExpandEnvironmentStringsW(input.as_ptr(), buffer.as_mut_ptr(), buffer.len() as u32)
        };
        if needed == 0 {
            return Err(io::Error::last_os_error().to_string());
        }
        if needed as usize <= buffer.len() {
            return Ok(PathBuf::from(String::from_utf16_lossy(
                &buffer[..needed as usize - 1],
            )));
        }
        buffer.resize(needed as usize, 0);
    }
}

pub fn exists(path: &str) -> bool {
    resolve(path).is_ok_and(|p| p.is_file())
}

fn direct(path: &Path) -> bool {
    path.extension()
        .and_then(OsStr::to_str)
        .is_some_and(|ext| ext.eq_ignore_ascii_case("exe") || ext.eq_ignore_ascii_case("com"))
}

fn shell(path: &Path, args: &str, cwd: &Path, elevated: bool) -> Result<(), String> {
    let verb = wide(if elevated { "runas" } else { "open" })?;
    let target = wide(path)?;
    let arguments = wide(args)?;
    let directory = wide(cwd)?;
    unsafe {
        let apartment = CoInitializeEx(null(), COINIT_APARTMENTTHREADED as u32);
        let mut info: SHELLEXECUTEINFOW = zeroed();
        info.cbSize = size_of::<SHELLEXECUTEINFOW>() as u32;
        info.fMask = SEE_MASK_NOASYNC | SEE_MASK_FLAG_NO_UI;
        // Only use our own foreground window as the owner of a consent prompt.
        let foreground = GetForegroundWindow();
        let mut pid = 0;
        GetWindowThreadProcessId(foreground, &mut pid);
        if pid == std::process::id() {
            info.hwnd = foreground;
        }
        info.lpVerb = verb.as_ptr();
        info.lpFile = target.as_ptr();
        info.lpParameters = arguments.as_ptr();
        info.lpDirectory = directory.as_ptr();
        info.nShow = SW_SHOWNORMAL;
        let ok = ShellExecuteExW(&mut info);
        let error = io::Error::last_os_error();
        if apartment >= 0 {
            CoUninitialize();
        }
        if ok != 0 {
            Ok(())
        } else if elevated && error.raw_os_error() == Some(ERROR_CANCELLED as i32) {
            Err("已取消管理员授权".into())
        } else {
            Err(error.to_string())
        }
    }
}

fn launch_plain(path: &Path, args: &str, cwd: &Path) -> Result<(), String> {
    if !direct(path) {
        return shell(path, args, cwd, false);
    }
    let mut command = Command::new(path);
    command
        .current_dir(cwd)
        .creation_flags(CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW);
    if !args.is_empty() {
        command.raw_arg(args);
    }
    command.spawn().map(|_| ()).map_err(|err| err.to_string())
}

fn ensure_ordinary_desktop(hwnd: HWND) -> Result<(), String> {
    unsafe {
        let mut pid = 0;
        if hwnd.is_null() || GetWindowThreadProcessId(hwnd, &mut pid) == 0 {
            return Err("找不到当前用户的桌面窗口".into());
        }
        let process = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid);
        if process.is_null() {
            return Err(format!("无法查询桌面进程：{}", io::Error::last_os_error()));
        }
        let _process = OwnedHandle::from_raw_handle(process);
        let mut token = null_mut();
        if OpenProcessToken(process, TOKEN_QUERY, &mut token) == 0 {
            return Err(format!("无法查询桌面令牌：{}", io::Error::last_os_error()));
        }
        let _token = OwnedHandle::from_raw_handle(token);
        let mut elevation: TOKEN_ELEVATION = zeroed();
        let mut count = 0;
        if GetTokenInformation(
            token,
            TokenElevation,
            (&mut elevation as *mut TOKEN_ELEVATION).cast(),
            size_of::<TOKEN_ELEVATION>() as u32,
            &mut count,
        ) == 0
        {
            return Err(format!("无法读取桌面权限：{}", io::Error::last_os_error()));
        }
        if elevation.TokenIsElevated != 0 {
            return Err("当前桌面以管理员权限运行，无法按普通权限启动".into());
        }
    }
    Ok(())
}

// Bind to the interactive desktop's automation object, not a Shell.Application
// created inside this (elevated) process. The HWND belongs to the same COM view.
fn desktop_shell() -> Result<IShellDispatch2, String> {
    unsafe {
        let windows: IShellWindows = CoCreateInstance(&ShellWindows, None, CLSCTX_LOCAL_SERVER)
            .map_err(|e| format!("无法连接桌面资源管理器：{e}"))?;
        let empty = VARIANT::default();
        let mut hwnd = 0;
        let desktop = windows
            .FindWindowSW(&empty, &empty, SWC_DESKTOP, &mut hwnd, SWFO_NEEDDISPATCH)
            .map_err(|e| format!("找不到当前用户的桌面：{e}"))?;
        ensure_ordinary_desktop(hwnd as isize as HWND)?;

        let dispatch = || -> windows::core::Result<IShellDispatch2> {
            let services: IServiceProvider = desktop.cast()?;
            let browser: IShellBrowser = services.QueryService(&SID_STopLevelBrowser)?;
            let view = browser.QueryActiveShellView()?;
            let background: IDispatch = view.GetItemObject(SVGIO_BACKGROUND)?;
            background
                .cast::<IShellFolderViewDual>()?
                .Application()?
                .cast()
        };
        dispatch().map_err(|e| format!("无法取得桌面启动接口：{e}"))
    }
}

fn desktop_launch(path: &Path, args: &str, cwd: &Path) -> Result<(), String> {
    let target = wide(path)?;
    let directory = wide(cwd)?;
    let apartment = HRESULT(unsafe { CoInitializeEx(null(), COINIT_APARTMENTTHREADED as u32) });
    apartment
        .ok()
        .map_err(|e| format!("无法初始化桌面启动接口：{e}"))?;
    let result = desktop_shell().and_then(|desktop| unsafe {
        // With SHGFI_EXETYPE a console PE has signature PE and a zero high word.
        let console = direct(path)
            && SHGetFileInfoW(target.as_ptr(), 0, null_mut(), 0, SHGFI_EXETYPE) == 0x4550;
        let file = BSTR::from_wide(&target[..target.len() - 1]);
        let arguments = VARIANT::from(args);
        let cwd = VARIANT::from(BSTR::from_wide(&directory[..directory.len() - 1]));
        let verb = VARIANT::from("open");
        let show = VARIANT::from(if console { SW_HIDE } else { SW_SHOWNORMAL });
        // The projected method converts S_FALSE into Ok(()). Preserve the HRESULT.
        // COM borrows these [in] values by value; the Rust owners free them after the call.
        let hr = (desktop.vtable().ShellExecute)(
            desktop.as_raw(),
            file.as_ptr().cast_mut().cast(),
            std::ptr::read(&arguments),
            std::ptr::read(&cwd),
            std::ptr::read(&verb),
            std::ptr::read(&show),
        );
        hr.ok()
            .map_err(|e| format!("桌面无法打开 {}：{e}", path.display()))?;
        if hr != HRESULT(0) {
            return Err(format!("桌面未确认启动 {}（{hr}）", path.display()));
        }
        Ok(())
    });
    // All apartment-bound interfaces have been released by this point.
    unsafe { CoUninitialize() };
    result
}

pub fn start(path: &str, args: &str, cwd: &str, admin: bool) -> Result<String, String> {
    let path = resolve(path)?;
    match std::fs::metadata(&path) {
        Ok(metadata) if metadata.is_file() => {}
        Ok(_) => return Err(format!("启动目标不是文件：{}", path.display())),
        Err(err) if err.kind() == io::ErrorKind::NotFound => {
            return Err(format!("文件不存在：{}", path.display()));
        }
        Err(err) => return Err(format!("无法访问启动目标 {}：{err}", path.display())),
    }
    if args.contains('\0') {
        return Err("参数中含有空字符".into());
    }
    let path = std::path::absolute(path).map_err(|e| e.to_string())?;
    let requested = resolve(cwd)?;
    let cwd = if requested.is_dir() {
        std::path::absolute(requested).map_err(|e| e.to_string())?
    } else {
        path.parent().ok_or("找不到程序目录")?.to_owned()
    };
    let args = args.trim();
    if admin {
        shell(&path, args, &cwd, true)?;
    } else if unsafe { IsUserAnAdmin() } != 0 {
        desktop_launch(&path, args, &cwd)?;
    } else {
        launch_plain(&path, args, &cwd)?;
    }
    Ok("已启动".into())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn missing_desktop_cannot_launch_an_ordinary_item() {
        assert!(ensure_ordinary_desktop(null_mut()).is_err());
    }

    #[test]
    #[ignore = "requires an interactive Windows Explorer desktop"]
    fn explorer_launch_runs_the_target_with_ordinary_permissions() {
        use std::time::{Duration, Instant};

        let directory = tempfile::Builder::new()
            .prefix("ShutStart desktop ")
            .tempdir()
            .unwrap();
        let output = directory.path().join("child result.txt");
        let target =
            resolve(r"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe").unwrap();
        // A relative output file verifies that Explorer also honored the working directory.
        let args = r#"-NoLogo -NoProfile -NonInteractive -Command "$p = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent()); [IO.File]::WriteAllText('child result.txt', $p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator).ToString())""#;
        desktop_launch(&target, args, directory.path()).unwrap();
        let deadline = Instant::now() + Duration::from_secs(15);
        loop {
            if let Ok(value) = std::fs::read_to_string(&output)
                && !value.is_empty()
            {
                assert_eq!(value, "False");
                break;
            }
            assert!(
                Instant::now() < deadline,
                "desktop child did not write its result"
            );
            std::thread::sleep(Duration::from_millis(25));
        }
    }

    #[test]
    fn ordinary_files_and_programs_use_their_expected_route() {
        assert!(direct(Path::new("DEMO.ExE")));
        assert!(!direct(Path::new("DEMO.lnk")));
        assert!(!direct(Path::new("example.bat")));
        assert!(exists(r#""%SystemRoot%\System32\cmd.exe""#));
        assert!(!exists(r"C:\nonexistent-shutstart-regression-file.exe"));
        let missing = start("missing-shutstart-regression-file", "", "", false).unwrap_err();
        assert!(missing.contains("文件不存在"));
        let directory = start(r"%SystemRoot%\System32", "", "", false).unwrap_err();
        assert!(directory.contains("启动目标不是文件"));
    }

    #[test]
    fn console_launch_keeps_the_selected_working_directory_and_quoted_filename() {
        use std::time::{Duration, Instant};
        let nonce = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let directory =
            std::env::temp_dir().join(format!("ShutStart launch {} {nonce}", std::process::id()));
        std::fs::create_dir(&directory).unwrap();
        let output = directory.join("test result.txt");
        let exe = resolve(r"%SystemRoot%\System32\cmd.exe").unwrap();
        launch_plain(&exe, r#"/D /C echo passed>"test result.txt""#, &directory).unwrap();
        let deadline = Instant::now() + Duration::from_secs(5);
        let passed = loop {
            if std::fs::read_to_string(&output).is_ok_and(|value| value.trim() == "passed") {
                break true;
            }
            if Instant::now() >= deadline {
                break false;
            }
            std::thread::sleep(Duration::from_millis(20));
        };
        if output.exists() {
            std::fs::remove_file(&output).unwrap();
        }
        loop {
            match std::fs::remove_dir(&directory) {
                Ok(()) => break,
                Err(e) if e.raw_os_error() == Some(32) && Instant::now() < deadline => {
                    std::thread::sleep(Duration::from_millis(20));
                }
                Err(e) => panic!("清理测试目录失败：{e}"),
            }
        }
        assert!(passed);
    }
}
