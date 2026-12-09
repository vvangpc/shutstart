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
use windows_sys::Win32::{
    Foundation::{ERROR_CANCELLED, HANDLE, WAIT_OBJECT_0, WAIT_TIMEOUT},
    Security::{
        GetTokenInformation, TOKEN_ASSIGN_PRIMARY, TOKEN_DUPLICATE, TOKEN_ELEVATION, TOKEN_QUERY,
        TokenElevation,
    },
    System::{
        Com::{COINIT_APARTMENTTHREADED, CoInitializeEx, CoUninitialize},
        Environment::ExpandEnvironmentStringsW,
        Threading::{
            CREATE_NEW_PROCESS_GROUP, CREATE_NO_WINDOW, CreateProcessWithTokenW,
            GetExitCodeProcess, OpenProcess, OpenProcessToken, PROCESS_INFORMATION,
            PROCESS_QUERY_LIMITED_INFORMATION, STARTUPINFOW, WaitForSingleObject,
        },
    },
    UI::{
        Shell::{
            IsUserAnAdmin, SEE_MASK_FLAG_NO_UI, SEE_MASK_NOASYNC, SHELLEXECUTEINFOW,
            ShellExecuteExW,
        },
        WindowsAndMessaging::{
            GetForegroundWindow, GetShellWindow, GetWindowThreadProcessId, SW_SHOWNORMAL,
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

// Quote one helper argument according to Windows argv rules, including
// backslashes before a quote and trailing backslashes before the closing quote.
fn quote(s: &str) -> String {
    let mut output = String::from("\"");
    let mut slashes = 0;
    for ch in s.chars() {
        if ch == '\\' {
            slashes += 1;
        } else {
            let count = if ch == '"' { 2 * slashes + 1 } else { slashes };
            output.extend(std::iter::repeat_n('\\', count));
            output.push(ch);
            slashes = 0;
        }
    }
    output.extend(std::iter::repeat_n('\\', 2 * slashes));
    output.push('"');
    output
}

fn desktop_launch(path: &Path, args: &str, cwd: &Path) -> Result<(), String> {
    let helper = std::env::current_exe().map_err(|e| e.to_string())?;
    let command = [
        helper.to_string_lossy().into_owned(),
        "--shell-launch".into(),
        path.to_string_lossy().into_owned(),
        format!("--shell-args={args}"),
        format!("--shell-cwd={}", cwd.display()),
    ]
    .iter()
    .map(|s| quote(s))
    .collect::<Vec<_>>()
    .join(" ");
    let filename = wide(&helper)?;
    let mut command = wide(command)?;
    let working_dir = wide(cwd)?;
    unsafe {
        let hwnd = GetShellWindow();
        let mut pid = 0;
        if hwnd.is_null() || GetWindowThreadProcessId(hwnd, &mut pid) == 0 {
            return Err("找不到当前用户的桌面".into());
        }
        let raw = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid);
        if raw.is_null() {
            return Err(io::Error::last_os_error().to_string());
        }
        let _shell_process = OwnedHandle::from_raw_handle(raw);
        let mut token: HANDLE = null_mut();
        if OpenProcessToken(raw, TOKEN_DUPLICATE | TOKEN_QUERY, &mut token) == 0 {
            return Err(io::Error::last_os_error().to_string());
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
            return Err(io::Error::last_os_error().to_string());
        }
        if elevation.TokenIsElevated != 0 {
            return Err("桌面进程没有普通用户权限令牌".into());
        }
        use windows_sys::Win32::Security::{DuplicateTokenEx, SecurityImpersonation, TokenPrimary};
        let mut primary = null_mut();
        if DuplicateTokenEx(
            token,
            TOKEN_ASSIGN_PRIMARY | TOKEN_QUERY | TOKEN_DUPLICATE,
            null(),
            SecurityImpersonation,
            TokenPrimary,
            &mut primary,
        ) == 0
        {
            return Err(io::Error::last_os_error().to_string());
        }
        let _primary = OwnedHandle::from_raw_handle(primary);
        let mut si: STARTUPINFOW = zeroed();
        si.cb = size_of::<STARTUPINFOW>() as u32;
        let mut pi: PROCESS_INFORMATION = zeroed();
        if CreateProcessWithTokenW(
            primary,
            0,
            filename.as_ptr(),
            command.as_mut_ptr(),
            0,
            null(),
            working_dir.as_ptr(),
            &si,
            &mut pi,
        ) == 0
        {
            return Err(io::Error::last_os_error().to_string());
        }
        let _thread = OwnedHandle::from_raw_handle(pi.hThread);
        let _process = OwnedHandle::from_raw_handle(pi.hProcess);
        match WaitForSingleObject(pi.hProcess, 30_000) {
            WAIT_OBJECT_0 => {}
            WAIT_TIMEOUT => return Err("等待普通权限启动结果超时，程序可能仍会启动".into()),
            _ => return Err(io::Error::last_os_error().to_string()),
        }
        let mut code = 1;
        if GetExitCodeProcess(pi.hProcess, &mut code) == 0 {
            return Err(io::Error::last_os_error().to_string());
        }
        if code != 0 {
            return Err("普通权限启动失败".into());
        }
    }
    Ok(())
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

pub fn helper(args: &[String]) -> Option<i32> {
    helper_with(args, unsafe { IsUserAnAdmin() } != 0, launch_plain)
}

fn helper_with(
    args: &[String],
    elevated: bool,
    launch: impl FnOnce(&Path, &str, &Path) -> Result<(), String>,
) -> Option<i32> {
    if args.first().is_none_or(|flag| flag != "--shell-launch") {
        return None;
    }
    let Some(path) = args.get(1) else {
        return Some(1);
    };
    if elevated || path.is_empty() || path.starts_with("--") || path.contains('\0') {
        return Some(1);
    }
    let mut args_value = None;
    let mut cwd = None;
    let mut options = args[2..].iter().map(String::as_str);
    while let Some(flag) = options.next() {
        let (name, inline) = flag
            .split_once('=')
            .map_or((flag, None), |(k, v)| (k, Some(v)));
        let dest = match name {
            "--shell-args" => &mut args_value,
            "--shell-cwd" => &mut cwd,
            _ => return Some(1),
        };
        let Some(value) = inline.or_else(|| options.next().filter(|v| !v.starts_with("--"))) else {
            return Some(1);
        };
        if value.contains('\0') || dest.replace(value).is_some() {
            return Some(1);
        }
    }
    let cwd = cwd
        .filter(|s| !s.is_empty())
        .map(Path::new)
        .or_else(|| Path::new(path).parent())
        .unwrap_or(Path::new("."));
    Some(
        if launch(Path::new(path), args_value.unwrap_or(""), cwd).is_ok() {
            0
        } else {
            1
        },
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn helper_arguments_roundtrip_through_windows_parser() {
        use windows_sys::Win32::{Foundation::LocalFree, UI::Shell::CommandLineToArgvW};
        let values = [
            "ShutStart.exe",
            "--shell-launch",
            r"C:\A B\test.lnk",
            r#"--shell-args=--name "two words" --output "C:\examples\\""#,
            r"--shell-cwd=C:\",
        ];
        let line = wide(
            values
                .iter()
                .map(|s| quote(s))
                .collect::<Vec<_>>()
                .join(" "),
        )
        .unwrap();
        unsafe {
            let mut len = 0;
            let parsed = CommandLineToArgvW(line.as_ptr(), &mut len);
            assert!(!parsed.is_null());
            let actual: Vec<_> = std::slice::from_raw_parts(parsed, len as usize)
                .iter()
                .map(|s| {
                    let mut n = 0;
                    while *s.add(n) != 0 {
                        n += 1
                    }
                    String::from_utf16_lossy(std::slice::from_raw_parts(*s, n))
                })
                .collect();
            LocalFree(parsed.cast());
            assert_eq!(actual, values);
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
        assert_eq!(helper(&["--settings".into()]), None);
        assert_eq!(helper(&["--shell-launch".into()]), Some(1));
    }

    #[test]
    fn helper_refuses_elevated_callers_and_invalid_arguments_before_launch() {
        for (elevated, argv) in [
            (true, vec!["--shell-launch", "test.exe"]),
            (false, vec!["--shell-launch"]),
            (false, vec!["--shell-launch", "--shell-cwd"]),
            (false, vec!["--shell-launch", "test.exe", "--shell-args"]),
            (false, vec!["--shell-launch", "test.exe", "--other"]),
            (
                false,
                vec![
                    "--shell-launch",
                    "test.exe",
                    "--shell-args=a",
                    "--shell-args=b",
                ],
            ),
        ] {
            let args = argv.into_iter().map(String::from).collect::<Vec<_>>();
            assert_eq!(
                helper_with(&args, elevated, |_, _, _| panic!("unexpected launch")),
                Some(1)
            );
        }
        let args = [
            "--shell-launch",
            r"C:\A B\x.lnk",
            r#"--shell-args=--name "a b""#,
            "--shell-cwd",
            r"C:\A B",
        ]
        .map(String::from);
        assert_eq!(
            helper_with(&args, false, |p, args, dir| {
                assert_eq!(p, Path::new(r"C:\A B\x.lnk"));
                assert_eq!(args, r#"--name "a b""#);
                assert_eq!(dir, Path::new(r"C:\A B"));
                Ok(())
            }),
            Some(0)
        );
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
