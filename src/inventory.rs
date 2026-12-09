//! Windows Task Manager compatible switches for Run values and startup folders.
use std::ffi::OsString;
use std::io;
use std::os::windows::ffi::OsStringExt;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};
use windows_sys::Win32::System::Com::CoTaskMemFree;
use windows_sys::Win32::System::Environment::ExpandEnvironmentStringsW;
use windows_sys::Win32::UI::Shell::{
    FOLDERID_CommonStartup, FOLDERID_Startup, IsUserAnAdmin, KF_FLAG_DONT_VERIFY,
    SHGetKnownFolderPath,
};
use winreg::enums::{
    HKEY_CURRENT_USER, HKEY_LOCAL_MACHINE, KEY_READ, KEY_SET_VALUE, KEY_WOW64_64KEY, REG_BINARY,
    REG_EXPAND_SZ, REG_SZ,
};
use winreg::types::FromRegValue;
use winreg::{RegKey, RegValue};

const APPROVED: &str = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved";
const CURRENT: &str = r"Software\Microsoft\Windows\CurrentVersion";
const WOW: &str = r"Software\Wow6432Node\Microsoft\Windows\CurrentVersion";
const EXTENSIONS: &[&str] = &[".exe", ".bat", ".cmd", ".lnk"];

#[derive(Clone, Copy, Debug)]
struct Source {
    label: &'static str,
    machine: bool,
    run: Option<(&'static str, &'static str)>,
    approved: Option<&'static str>,
}

const fn run(
    label: &'static str,
    machine: bool,
    base: &'static str,
    key: &'static str,
    approved: Option<&'static str>,
) -> Source {
    Source {
        label,
        machine,
        run: Some((base, key)),
        approved,
    }
}

const SOURCES: &[Source] = &[
    run(r"HKCU\Run", false, CURRENT, "Run", Some("Run")),
    run(r"HKCU\RunOnce", false, CURRENT, "RunOnce", None),
    run(r"HKLM\Run", true, CURRENT, "Run", Some("Run")),
    run(r"HKLM\RunOnce", true, CURRENT, "RunOnce", None),
    run(r"HKLM\Wow6432Node\Run", true, WOW, "Run", Some("Run32")),
    run(r"HKLM\Wow6432Node\RunOnce", true, WOW, "RunOnce", None),
    Source {
        label: "Startup (用户)",
        machine: false,
        run: None,
        approved: Some("StartupFolder"),
    },
    Source {
        label: "Startup (公共)",
        machine: true,
        run: None,
        approved: Some("StartupFolder"),
    },
];

impl Source {
    fn hive(self) -> RegKey {
        RegKey::predef(if self.machine {
            HKEY_LOCAL_MACHINE
        } else {
            HKEY_CURRENT_USER
        })
    }

    fn reason(self, elevated: bool) -> &'static str {
        if self.approved.is_none() {
            "RunOnce 条目只在下次登录时运行一次，不受启用或禁用控制"
        } else if self.machine && !elevated {
            "需要管理员权限才能修改此启动项"
        } else {
            ""
        }
    }
}

#[derive(Clone, Debug)]
pub struct Entry {
    pub name: String,
    pub source: String,
    pub command: String,
    pub location: String,
    pub enabled: bool,
    pub service: bool,
    pub editable: bool,
    pub readonly_reason: String,
    origin: Source,
    value: String,
}

impl Entry {
    pub(crate) fn is_shutstart_run(&self) -> bool {
        !self.origin.machine
            && self.origin.run == Some((CURRENT, "Run"))
            && self.value.eq_ignore_ascii_case(crate::startup::VALUE)
    }
}

fn expand(path: &str) -> String {
    if !path.contains('%') {
        return path.to_owned();
    }
    let input: Vec<u16> = path.encode_utf16().chain(Some(0)).collect();
    let len = unsafe { ExpandEnvironmentStringsW(input.as_ptr(), std::ptr::null_mut(), 0) };
    if len == 0 {
        return path.to_owned();
    }
    let mut out = vec![0u16; len as usize];
    let written = unsafe { ExpandEnvironmentStringsW(input.as_ptr(), out.as_mut_ptr(), len) };
    if written == 0 || written > len {
        return path.to_owned();
    }
    String::from_utf16_lossy(&out[..(written - 1) as usize])
}

fn target(command: &str) -> String {
    let cmd = command.trim();
    if let Some(quoted) = cmd.strip_prefix('"').and_then(|s| s.split_once('"')) {
        return expand(quoted.0);
    }
    let first = cmd.split_whitespace().next().unwrap_or("");
    // Some Run entries have unquoted spaces in the executable path. Only accept an
    // extension at an argument boundary (a directory may also contain ".exe").
    let lower = cmd.to_ascii_lowercase();
    let end = EXTENSIONS
        .iter()
        .flat_map(|ext| lower.match_indices(ext).map(|(start, _)| start + ext.len()))
        .filter(|&end| lower[end..].chars().next().is_none_or(char::is_whitespace))
        .min();
    // A bare launcher such as "rundll32" can be followed by an argument
    // ending in .exe. Only join unquoted words for an absolute program path.
    let program = if Path::new(&expand(first)).is_absolute() || first.contains(['\\', '/']) {
        end.map_or(first, |i| &cmd[..i])
    } else {
        first
    };
    expand(program)
}

fn service_like(name: &str, target: &str) -> bool {
    let name = name.to_ascii_lowercase();
    if ["service", "svc", "daemon"]
        .iter()
        .any(|v| name.contains(v))
    {
        return true;
    }
    let path = target.to_ascii_lowercase().replace('/', "\\");
    if path.contains(r"\windows\system32\") || path.contains(r"\windows\syswow64\") {
        return true;
    }
    let base = path.rsplit('\\').next().unwrap_or_default();
    let Some(stem) = base.strip_suffix(".exe") else {
        return false;
    };
    ["service", "svc", "daemon", "agent", "update", "helper"]
        .iter()
        .any(|word| {
            stem.rmatch_indices(word).any(|(i, _)| {
                stem[i + word.len()..]
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b == b'_')
            })
        })
}

fn payload(enabled: bool, now: SystemTime) -> [u8; 12] {
    let mut data = [0u8; 12];
    data[0] = if enabled { 2 } else { 3 };
    if !enabled {
        let elapsed = now.duration_since(UNIX_EPOCH).unwrap_or_default();
        let stamp = (elapsed.as_secs() + 11_644_473_600) * 10_000_000
            + u64::from(elapsed.subsec_nanos() / 100);
        data[4..].copy_from_slice(&stamp.to_le_bytes());
    }
    data
}

fn is_enabled(blob: &[u8]) -> bool {
    blob.first().is_none_or(|b| b & 1 == 0)
}

fn read_approval(key: Option<&RegKey>, name: &str) -> io::Result<bool> {
    match key.map(|key| key.get_raw_value(name)) {
        Some(Ok(raw)) if raw.vtype == REG_BINARY => Ok(is_enabled(&raw.bytes)),
        Some(Err(e)) if e.kind() != io::ErrorKind::NotFound => Err(e),
        _ => Ok(true),
    }
}

pub(crate) fn user_run_approved(name: &str) -> io::Result<bool> {
    let hive = RegKey::predef(HKEY_CURRENT_USER);
    let key = optional_key(&hive, &format!(r"{APPROVED}\Run"))?;
    read_approval(key.as_ref(), name)
}

pub(crate) fn set_user_run_approval(name: &str, on: bool) -> io::Result<()> {
    if user_run_approved(name)? != on {
        write_approval(&RegKey::predef(HKEY_CURRENT_USER), "Run", name, on)?;
    }
    Ok(())
}

fn entry(
    src: Source,
    name: String,
    command: String,
    location: String,
    value: String,
    elevated: bool,
    approved: Option<&RegKey>,
) -> io::Result<Entry> {
    let enabled = read_approval(approved, &value)?;
    let reason = src.reason(elevated);
    Ok(Entry {
        service: service_like(&name, &location),
        name,
        command,
        location,
        source: src.label.into(),
        enabled,
        editable: reason.is_empty(),
        readonly_reason: reason.into(),
        origin: src,
        value,
    })
}

fn optional_key(hive: &RegKey, path: &str) -> io::Result<Option<RegKey>> {
    match hive.open_subkey_with_flags(path, KEY_READ | KEY_WOW64_64KEY) {
        Ok(key) => Ok(Some(key)),
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(e) => Err(e),
    }
}

fn startup_folder(machine: bool) -> io::Result<PathBuf> {
    let id = if machine {
        FOLDERID_CommonStartup
    } else {
        FOLDERID_Startup
    };
    let mut raw = std::ptr::null_mut();
    // The shell resolves redirected startup folders. DONT_VERIFY avoids an
    // extra network lookup before the caller enumerates the directory.
    let hr = unsafe {
        SHGetKnownFolderPath(
            &id,
            KF_FLAG_DONT_VERIFY as u32,
            std::ptr::null_mut(),
            &mut raw,
        )
    };
    let path = if hr >= 0 && !raw.is_null() {
        let mut len = 0;
        unsafe {
            while *raw.add(len) != 0 {
                len += 1;
            }
            Ok(PathBuf::from(OsString::from_wide(
                std::slice::from_raw_parts(raw, len),
            )))
        }
    } else if (hr as u32) >> 16 == 0x8007 {
        Err(io::Error::from_raw_os_error(hr & 0xffff))
    } else {
        Err(io::Error::other(format!(
            "无法定位启动文件夹（0x{hr:08X}）"
        )))
    };
    unsafe { CoTaskMemFree(raw.cast()) };
    path
}

fn collect(src: Source, elevated: bool, out: &mut Vec<Entry>) -> io::Result<()> {
    let hive = src.hive();
    let approved = match src.approved {
        Some(key) => optional_key(&hive, &format!(r"{APPROVED}\{key}"))?,
        None => None,
    };
    if let Some((base, subkey)) = src.run {
        let Some(key) = optional_key(&hive, &format!(r"{base}\{subkey}"))? else {
            return Ok(());
        };
        for pair in key.enum_values() {
            let (name, raw) = pair?;
            if name.is_empty() || !matches!(raw.vtype, REG_SZ | REG_EXPAND_SZ) {
                continue;
            }
            let Ok(command) = String::from_reg_value(&raw) else {
                continue;
            };
            let location = target(&command);
            out.push(entry(
                src,
                name.clone(),
                command,
                location,
                name,
                elevated,
                approved.as_ref(),
            )?);
        }
    } else {
        let files = match startup_folder(src.machine).and_then(std::fs::read_dir) {
            Ok(files) => files,
            Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(()),
            Err(e) => return Err(e),
        };
        for file in files {
            let file = file?;
            let value = file.file_name().to_string_lossy().into_owned();
            if !EXTENSIONS
                .iter()
                .any(|ext| value.to_ascii_lowercase().ends_with(ext))
                || file.file_type()?.is_dir()
            {
                continue;
            }
            let path = file.path();
            let name = path
                .file_stem()
                .unwrap_or_default()
                .to_string_lossy()
                .into_owned();
            let location = path.to_string_lossy().into_owned();
            out.push(entry(
                src,
                name,
                location.clone(),
                location,
                value,
                elevated,
                approved.as_ref(),
            )?);
        }
    }
    Ok(())
}

pub fn list() -> Result<Vec<Entry>, String> {
    let elevated = unsafe { IsUserAnAdmin() } != 0;
    let mut entries = Vec::new();
    for &src in SOURCES {
        match collect(src, elevated, &mut entries) {
            // Group Policy can forbid access to a machine-wide source. Still show
            // other accessible startup locations.
            Err(e) if e.kind() == io::ErrorKind::PermissionDenied => continue,
            Err(e) => return Err(format!("读取 {} 失败：{e}", src.label)),
            Ok(()) => {}
        }
    }
    entries.sort_by_cached_key(|e| (e.service, e.name.to_lowercase()));
    Ok(entries)
}

pub fn set_enabled(entry: &Entry, on: bool) -> Result<(), String> {
    let src = entry.origin;
    let reason = src.reason(unsafe { IsUserAnAdmin() } != 0);
    if !reason.is_empty() {
        return Err(reason.into());
    }
    let subkey = src.approved.ok_or_else(|| "此条目只读".to_owned())?;
    write_approval(&src.hive(), subkey, &entry.value, on).map_err(|e| e.to_string())
}

fn write_approval(hive: &RegKey, subkey: &str, name: &str, on: bool) -> io::Result<()> {
    let (key, _) = hive.create_subkey_with_flags(
        format!(r"{APPROVED}\{subkey}"),
        KEY_SET_VALUE | KEY_WOW64_64KEY,
    )?;
    key.set_raw_value(
        name,
        &RegValue {
            vtype: REG_BINARY,
            bytes: payload(on, SystemTime::now()).to_vec(),
        },
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn task_manager_flag_and_filetime() {
        assert_eq!(
            payload(true, UNIX_EPOCH),
            [2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0]
        );
        assert_eq!(
            &payload(false, UNIX_EPOCH)[4..],
            &116_444_736_000_000_000u64.to_le_bytes()
        );
        for byte in [1, 3, 7] {
            assert!(!is_enabled(&[byte]));
        }
        for byte in [2, 6] {
            assert!(is_enabled(&[byte]));
        }
        assert!(is_enabled(&[]));
    }
    #[test]
    fn parses_registry_commands_and_service_filters() {
        assert_eq!(
            target(r#""C:\工具 甲\程序.exe" --min"#),
            r"C:\工具 甲\程序.exe"
        );
        assert_eq!(target(r"C:\工具 甲\app.exe /s"), r"C:\工具 甲\app.exe");
        assert_eq!(
            target(r"\\unreachable\share name\app.exe /s"),
            r"\\unreachable\share name\app.exe"
        );
        assert_eq!(
            target(r"rundll32 shell32.dll,Something C:\Apps\another.exe"),
            "rundll32"
        );
        assert_eq!(target(r"bin\My App.exe /s"), r"bin\My App.exe");
        assert!(service_like("x", r"C:\Windows\System32\foo.exe"));
        assert!(service_like("x", r"C:\Apps\MyUpdater.exe"));
        assert!(!service_like("x", r"C:\Apps\MyHelper-UI.exe"));
        assert!(!service_like("普通程序", r"C:\Apps\Example.exe"));
        assert_ne!(target(r#""%SystemRoot%\a.exe""#), r"%SystemRoot%\a.exe");
    }
    #[test]
    fn source_permissions_and_identity() {
        assert_eq!(SOURCES[4].approved, Some("Run32"));
        assert!(SOURCES[0].reason(false).is_empty());
        assert!(SOURCES[2].reason(false).contains("管理员"));
        assert!(SOURCES[2].reason(true).is_empty());
        assert!(SOURCES[1].reason(true).contains("RunOnce"));
        let once = entry(
            SOURCES[1],
            "test".into(),
            "x.exe".into(),
            "x.exe".into(),
            "test".into(),
            true,
            None,
        )
        .unwrap();
        assert!(set_enabled(&once, false).unwrap_err().contains("RunOnce"));
        let own_run = |source, name: &str| {
            entry(
                source,
                name.into(),
                "x.exe".into(),
                "x.exe".into(),
                name.into(),
                true,
                None,
            )
            .unwrap()
        };
        assert!(own_run(SOURCES[0], "shutSTART").is_shutstart_run());
        assert!(!own_run(SOURCES[2], "ShutStart").is_shutstart_run());
        assert!(!own_run(SOURCES[1], "ShutStart").is_shutstart_run());
        assert!(!own_run(SOURCES[0], "App").is_shutstart_run());
    }
}
