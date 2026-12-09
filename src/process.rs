use std::collections::{HashMap, HashSet, VecDeque};
use std::io;
use std::mem::{size_of, zeroed};
use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};
use std::path::Path;
use std::ptr::null_mut;
use std::time::{Duration, Instant};
use windows_sys::Win32::{
    Foundation::{
        ERROR_NO_MORE_FILES, FILETIME, GetLastError, HANDLE, INVALID_HANDLE_VALUE, WAIT_OBJECT_0,
    },
    Security::{
        EqualSid, GetTokenInformation, IsWellKnownSid, TOKEN_ELEVATION, TOKEN_QUERY, TOKEN_USER,
        TokenElevation, TokenUser, WinLocalServiceSid, WinLocalSystemSid, WinNetworkServiceSid,
    },
    System::{
        Diagnostics::ToolHelp::{
            CreateToolhelp32Snapshot, PROCESSENTRY32W, Process32FirstW, Process32NextW,
            TH32CS_SNAPPROCESS, TH32CS_SNAPTHREAD, THREADENTRY32, Thread32First, Thread32Next,
        },
        RemoteDesktop::ProcessIdToSessionId,
        Threading::{
            GetCurrentProcess, GetProcessIdOfThread, GetProcessInformation, GetProcessTimes,
            IsProcessCritical, OpenProcess, OpenProcessToken, OpenThread,
            PROCESS_PROTECTION_LEVEL_INFORMATION, PROCESS_QUERY_LIMITED_INFORMATION,
            PROCESS_SYNCHRONIZE, PROCESS_TERMINATE, PROTECTION_LEVEL_NONE,
            ProcessProtectionLevelInfo, QueryFullProcessImageNameW, ResumeThread, SuspendThread,
            THREAD_QUERY_LIMITED_INFORMATION, THREAD_SUSPEND_RESUME, TerminateProcess,
            WaitForSingleObject,
        },
    },
};

#[derive(Debug)]
struct Entry {
    pid: u32,
    parent: u32,
    name: String,
}

pub fn norm(name: &str) -> String {
    let lower = name.trim().to_lowercase();
    lower.strip_suffix(".exe").unwrap_or(&lower).to_owned()
}

fn snapshot() -> Result<Vec<Entry>, String> {
    unsafe {
        let raw = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
        if raw == INVALID_HANDLE_VALUE {
            return Err(io::Error::last_os_error().to_string());
        }
        let _snapshot = OwnedHandle::from_raw_handle(raw);
        let mut entry: PROCESSENTRY32W = zeroed();
        entry.dwSize = size_of::<PROCESSENTRY32W>() as u32;
        let mut result = Vec::new();
        let mut ok = Process32FirstW(raw, &mut entry);
        while ok != 0 {
            let len = entry
                .szExeFile
                .iter()
                .position(|&c| c == 0)
                .unwrap_or(entry.szExeFile.len());
            result.push(Entry {
                pid: entry.th32ProcessID,
                parent: entry.th32ParentProcessID,
                name: String::from_utf16_lossy(&entry.szExeFile[..len]),
            });
            ok = Process32NextW(raw, &mut entry);
        }
        if GetLastError() != ERROR_NO_MORE_FILES {
            return Err(io::Error::last_os_error().to_string());
        }
        Ok(result)
    }
}

pub fn list() -> Result<Vec<(u32, String)>, String> {
    Ok(snapshot()?.into_iter().map(|p| (p.pid, p.name)).collect())
}

fn open(pid: u32, access: u32) -> Option<OwnedHandle> {
    let raw = unsafe { OpenProcess(access, 0, pid) };
    (!raw.is_null()).then(|| unsafe { OwnedHandle::from_raw_handle(raw) })
}

fn query_token(proc: HANDLE) -> Option<OwnedHandle> {
    let mut raw = null_mut();
    if unsafe { OpenProcessToken(proc, TOKEN_QUERY, &mut raw) } == 0 {
        return None;
    }
    Some(unsafe { OwnedHandle::from_raw_handle(raw) })
}

struct UserSid(Vec<usize>);

impl UserSid {
    fn from_token(token: &OwnedHandle) -> Option<Self> {
        unsafe {
            let raw = token.as_raw_handle();
            let mut needed = 0;
            GetTokenInformation(raw, TokenUser, null_mut(), 0, &mut needed);
            if needed < size_of::<TOKEN_USER>() as u32 {
                return None;
            }
            // A word buffer keeps the TOKEN_USER structure pointer-aligned.
            let mut buffer = vec![0usize; (needed as usize).div_ceil(size_of::<usize>())];
            if GetTokenInformation(
                raw,
                TokenUser,
                buffer.as_mut_ptr().cast(),
                needed,
                &mut needed,
            ) == 0
            {
                return None;
            }
            Some(Self(buffer))
        }
    }

    fn ptr(&self) -> windows_sys::Win32::Security::PSID {
        unsafe { (*self.0.as_ptr().cast::<TOKEN_USER>()).User.Sid }
    }

    fn system_account(&self) -> bool {
        [WinLocalSystemSid, WinLocalServiceSid, WinNetworkServiceSid]
            .into_iter()
            .any(|kind| unsafe { IsWellKnownSid(self.ptr(), kind) != 0 })
    }
}

pub fn is_system(pid: u32) -> bool {
    open(pid, PROCESS_QUERY_LIMITED_INFORMATION)
        .and_then(|proc| query_token(proc.as_raw_handle()))
        .and_then(|token| UserSid::from_token(&token))
        .is_none_or(|user| user.system_account())
}

fn session(pid: u32) -> Option<u32> {
    let mut id = 0;
    (unsafe { ProcessIdToSessionId(pid, &mut id) } != 0).then_some(id)
}

fn ordinary_desktop_application(
    pid: u32,
    target: &Target,
    user: &UserSid,
    session_id: u32,
) -> bool {
    let Some(handle) = &target.handle else {
        return false;
    };
    if pid == std::process::id()
        || session_id == 0
        || session(pid) != Some(session_id)
        || !target.matches(handle)
        || !unprotected(handle)
    {
        return false;
    }
    let Some(token) = query_token(handle.as_raw_handle()) else {
        return false;
    };
    let Some(owner) = UserSid::from_token(&token) else {
        return false;
    };
    unsafe {
        let mut elevation: TOKEN_ELEVATION = zeroed();
        let mut size = 0;
        EqualSid(user.ptr(), owner.ptr()) != 0
            && !owner.system_account()
            && GetTokenInformation(
                token.as_raw_handle(),
                TokenElevation,
                (&mut elevation as *mut TOKEN_ELEVATION).cast(),
                size_of::<TOKEN_ELEVATION>() as u32,
                &mut size,
            ) != 0
            && elevation.TokenIsElevated == 0
    }
}

struct PausedThreads(Vec<OwnedHandle>);

impl PausedThreads {
    fn for_targets(targets: &HashMap<u32, Target>) -> Self {
        let mut paused = Self(Vec::new());
        let Some(user) =
            query_token(unsafe { GetCurrentProcess() }).and_then(|t| UserSid::from_token(&t))
        else {
            return paused;
        };
        let Some(session) = session(std::process::id()) else {
            return paused;
        };
        let eligible: HashSet<_> = targets
            .iter()
            .filter_map(|(&pid, target)| {
                ordinary_desktop_application(pid, target, &user, session).then_some(pid)
            })
            .collect();
        if eligible.is_empty() {
            return paused;
        }
        unsafe {
            let raw = CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0);
            if raw == INVALID_HANDLE_VALUE {
                return paused;
            }
            let _snapshot = OwnedHandle::from_raw_handle(raw);
            let mut entry: THREADENTRY32 = zeroed();
            entry.dwSize = size_of::<THREADENTRY32>() as u32;
            let mut ok = Thread32First(raw, &mut entry);
            while ok != 0 {
                if eligible.contains(&entry.th32OwnerProcessID) {
                    let thread = OpenThread(
                        THREAD_SUSPEND_RESUME | THREAD_QUERY_LIMITED_INFORMATION,
                        0,
                        entry.th32ThreadID,
                    );
                    if !thread.is_null() {
                        let owned = OwnedHandle::from_raw_handle(thread);
                        if GetProcessIdOfThread(thread) == entry.th32OwnerProcessID
                            && SuspendThread(thread) != u32::MAX
                        {
                            paused.0.push(owned);
                        }
                    }
                }
                ok = Thread32Next(raw, &mut entry);
            }
        }
        paused
    }
}

impl Drop for PausedThreads {
    fn drop(&mut self) {
        for thread in &self.0 {
            // Balance exactly one successful increment, including error returns.
            unsafe {
                ResumeThread(thread.as_raw_handle());
            }
        }
    }
}

fn unprotected(process: &OwnedHandle) -> bool {
    let mut critical = 0;
    unsafe {
        let mut info: PROCESS_PROTECTION_LEVEL_INFORMATION = zeroed();
        IsProcessCritical(process.as_raw_handle(), &mut critical) != 0
            && critical == 0
            && GetProcessInformation(
                process.as_raw_handle(),
                ProcessProtectionLevelInfo,
                (&mut info as *mut PROCESS_PROTECTION_LEVEL_INFORMATION).cast(),
                size_of::<PROCESS_PROTECTION_LEVEL_INFORMATION>() as u32,
            ) != 0
            && info.ProtectionLevel == PROTECTION_LEVEL_NONE
    }
}

fn protected(entries: &[Entry], me: u32) -> HashSet<u32> {
    let mut keep = HashSet::from([me]);
    let mut todo = VecDeque::from([me]);
    while let Some(parent) = todo.pop_front() {
        for child in entries.iter().filter(|entry| entry.parent == parent) {
            if keep.insert(child.pid) {
                todo.push_back(child.pid);
            }
        }
    }
    if let Some(entry) = entries.iter().find(|e| e.pid == me) {
        keep.insert(entry.parent);
    }
    keep.insert(0);
    keep.insert(4);
    keep
}

fn birth(handle: &OwnedHandle) -> Option<u64> {
    unsafe {
        let mut start: FILETIME = zeroed();
        let mut end = zeroed();
        let mut kernel = zeroed();
        let mut user = zeroed();
        if GetProcessTimes(
            handle.as_raw_handle(),
            &mut start,
            &mut end,
            &mut kernel,
            &mut user,
        ) == 0
        {
            return None;
        }
        Some((u64::from(start.dwHighDateTime) << 32) | u64::from(start.dwLowDateTime))
    }
}

fn same_image(handle: &OwnedHandle, name: &str) -> bool {
    let mut buffer = vec![0u16; 32_768];
    let mut count = buffer.len() as u32;
    if unsafe {
        QueryFullProcessImageNameW(handle.as_raw_handle(), 0, buffer.as_mut_ptr(), &mut count)
    } == 0
    {
        return false;
    }
    let full = String::from_utf16_lossy(&buffer[..count as usize]);
    Path::new(&full)
        .file_name()
        .is_some_and(|s| norm(&s.to_string_lossy()) == norm(name))
}

struct Target {
    name: String,
    handle: Option<OwnedHandle>,
    created: Option<u64>,
}

impl Target {
    fn inspect(entry: &Entry) -> Self {
        let handle = open(
            entry.pid,
            PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_SYNCHRONIZE,
        );
        let created = handle.as_ref().and_then(birth);
        Self {
            name: entry.name.clone(),
            handle,
            created,
        }
    }

    fn exited(&self) -> bool {
        self.handle
            .as_ref()
            .is_some_and(|h| unsafe { WaitForSingleObject(h.as_raw_handle(), 0) == WAIT_OBJECT_0 })
    }

    fn terminate(&self, pid: u32) -> bool {
        let Some(handle) = open(pid, PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_TERMINATE) else {
            return false;
        };
        self.matches(&handle)
            && unprotected(&handle)
            && unsafe { TerminateProcess(handle.as_raw_handle(), 1) != 0 }
    }

    fn matches(&self, handle: &OwnedHandle) -> bool {
        self.created.is_some() && birth(handle) == self.created && same_image(handle, &self.name)
    }

    fn verified_parent_birth(&self) -> Option<u64> {
        let handle = self.handle.as_ref()?;
        // A PID from the snapshot may already refer to a different executable.
        // Its children must never be included in the selected application's tree.
        if self.exited() || !same_image(handle, &self.name) {
            return None;
        }
        self.created
    }
}

fn collect(entries: &[Entry], names: &HashSet<String>, targets: &mut HashMap<u32, Target>) {
    let keep = protected(entries, std::process::id());
    let mut queue: VecDeque<_> = entries
        .iter()
        .filter(|e| !keep.contains(&e.pid) && names.contains(&norm(&e.name)))
        .map(|e| {
            targets.entry(e.pid).or_insert_with(|| Target::inspect(e));
            e.pid
        })
        .collect();
    let mut expanded = HashSet::new();
    while let Some(parent) = queue.pop_front() {
        if !expanded.insert(parent) {
            continue;
        }
        let Some(parent_birth) = targets[&parent].verified_parent_birth() else {
            continue;
        };
        for entry in entries
            .iter()
            .filter(|e| e.parent == parent && !keep.contains(&e.pid))
        {
            if targets.contains_key(&entry.pid) {
                queue.push_back(entry.pid);
                continue;
            }
            let child = Target::inspect(entry);
            // Windows retains a numeric parent PID after its owner exits.
            // A process older than this parent belongs to another process tree.
            if child.created.is_some_and(|time| time < parent_birth) {
                continue;
            }
            targets.insert(entry.pid, child);
            queue.push_back(entry.pid);
        }
    }
}

pub fn close(names: &[String]) -> Result<String, String> {
    close_with(names, Target::terminate)
}

fn close_with(
    names: &[String],
    mut terminate: impl FnMut(&Target, u32) -> bool,
) -> Result<String, String> {
    let names: HashSet<_> = names
        .iter()
        .map(|n| norm(n))
        .filter(|n| !n.is_empty())
        .collect();
    if names.is_empty() {
        return Ok("未发现运行中的进程".into());
    }
    let mut targets = HashMap::<u32, Target>::new();
    let mut closed = 0;
    for _ in 0..4 {
        let entries = snapshot()?;
        collect(&entries, &names, &mut targets);
        if targets.is_empty() {
            break;
        }
        let paused = PausedThreads::for_targets(&targets);
        let mut pending = Vec::new();
        for (&pid, target) in &targets {
            if !target.exited() && terminate(target, pid) {
                pending.push(pid);
            }
        }
        drop(paused);
        let deadline = Instant::now() + Duration::from_secs(2);
        for pid in pending {
            if let Some(handle) = &targets[&pid].handle {
                let remaining = deadline.saturating_duration_since(Instant::now());
                unsafe {
                    WaitForSingleObject(handle.as_raw_handle(), remaining.as_millis() as u32);
                }
            }
        }
        let before = targets.len();
        targets.retain(|_, target| !target.exited());
        closed += before - targets.len();
        if before == targets.len() {
            break;
        }
    }
    let entries = snapshot()?;
    targets.retain(|pid, p| {
        !p.exited()
            && (p.handle.is_some()
                || entries
                    .iter()
                    .any(|entry| entry.pid == *pid && norm(&entry.name) == norm(&p.name)))
    });
    collect(&entries, &names, &mut targets);
    if !targets.is_empty() {
        return Err(format!(
            "已关闭 {closed} 个进程，仍有 {} 个运行",
            targets.len()
        ));
    }
    Ok(if closed == 0 {
        "未发现运行中的进程".into()
    } else {
        format!("已关闭 {closed} 个进程")
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn snapshot_entry_cannot_expand_an_unrelated_process_tree() {
        let mut entry = snapshot()
            .unwrap()
            .into_iter()
            .find(|p| p.pid == std::process::id())
            .unwrap();
        assert!(Target::inspect(&entry).verified_parent_birth().is_some());
        entry.name = "name-from-stale-snapshot.exe".into();
        assert_eq!(Target::inspect(&entry).verified_parent_birth(), None);
    }

    #[test]
    fn protects_own_tree_and_parent_but_not_siblings() {
        let tree: Vec<_> = [(10, 5), (11, 10), (12, 11), (13, 5), (5, 1)]
            .into_iter()
            .map(|(pid, parent)| Entry {
                pid,
                parent,
                name: "demo".into(),
            })
            .collect();
        let set = protected(&tree, 10);
        assert!(set.contains(&10) && set.contains(&11) && set.contains(&12) && set.contains(&5));
        assert!(!set.contains(&13));
    }

    #[test]
    fn process_snapshot_contains_this_test_process_and_empty_selection_is_idle() {
        assert!(
            list()
                .unwrap()
                .iter()
                .any(|(pid, _)| *pid == std::process::id())
        );
        assert_eq!(norm("  Foo.ExE "), "foo");
        assert_eq!(close(&["".into()]).unwrap(), "未发现运行中的进程");
    }

    #[test]
    fn close_fixture_from_sibling() {
        let Ok(name) = std::env::var("SHUTSTART_FIXTURE_EXE") else {
            return;
        };
        assert!(name.starts_with("ShutStart-Fixture-") && name.ends_with(".exe"));
        if let Ok(mode) = std::env::var("SHUTSTART_ORPHAN_TEST") {
            let leaf = std::env::var("SHUTSTART_FIXTURE_LEAF").unwrap();
            let mut attempts = 0;
            let report = close_with(&[name], |target, pid| {
                if target.name.eq_ignore_ascii_case(&leaf) {
                    attempts += 1;
                    if attempts == 1 || mode == "denied" {
                        return false;
                    }
                }
                target.terminate(pid)
            });
            // The root exited in the first round, so a new scan by root name
            // alone would never rediscover this child in the second round.
            assert!(attempts >= 2);
            if mode == "denied" {
                assert!(report.unwrap_err().contains("仍有 1 个运行"));
            } else {
                assert!(report.unwrap().starts_with("已关闭 "));
            }
            return;
        }
        // Some Windows versions create a private conhost child for cmd.exe.
        assert!(close(&[name]).unwrap().starts_with("已关闭 "));
    }

    #[test]
    fn closes_exactly_the_disposable_fixture_process() {
        use std::os::windows::process::CommandExt;
        use std::process::{Command, Stdio};
        use windows_sys::Win32::System::Threading::CREATE_NO_WINDOW;
        let nonce = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let filename = format!("ShutStart-Fixture-{}-{nonce}.exe", std::process::id());
        let path = std::env::temp_dir().join(&filename);
        let system = std::env::var_os("SystemRoot").unwrap();
        std::fs::copy(Path::new(&system).join("System32/cmd.exe"), &path).unwrap();
        let mut fixture = Command::new(&path)
            .args(["/D", "/Q", "/K"])
            .creation_flags(CREATE_NO_WINDOW)
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .unwrap();
        // The scanner protects its own children. Run it as the fixture's sibling.
        let result = Command::new(std::env::current_exe().unwrap())
            .args([
                "--exact",
                "process::tests::close_fixture_from_sibling",
                "--nocapture",
            ])
            .env("SHUTSTART_FIXTURE_EXE", &filename)
            .output();
        let closed = fixture.try_wait().unwrap().is_some();
        if !closed {
            let _ = fixture.kill();
        }
        fixture.wait().unwrap();
        std::fs::remove_file(path).unwrap();
        let output = result.unwrap();
        assert!(
            output.status.success(),
            "{}",
            String::from_utf8_lossy(&output.stderr)
        );
        assert!(closed);
    }

    #[test]
    fn orphan_fixture_process() {
        use std::os::windows::process::CommandExt;
        use std::process::Command;
        use windows_sys::Win32::System::Threading::CREATE_NO_WINDOW;
        let Ok(role) = std::env::var("SHUTSTART_FIXTURE_ROLE") else {
            return;
        };
        let ready = std::path::PathBuf::from(std::env::var_os("SHUTSTART_FIXTURE_READY").unwrap());
        if role == "root" {
            let leaf = ready
                .parent()
                .unwrap()
                .join(std::env::var_os("SHUTSTART_FIXTURE_LEAF").unwrap());
            let mut child = Command::new(leaf)
                .args(["--exact", "process::tests::orphan_fixture_process"])
                .env("SHUTSTART_FIXTURE_ROLE", "child")
                .creation_flags(CREATE_NO_WINDOW)
                .spawn()
                .unwrap();
            // A bounded lifetime also cleans up the fixture if the test runner exits unexpectedly.
            let _ = child.wait();
        } else {
            std::fs::write(ready, std::process::id().to_string()).unwrap();
            std::thread::sleep(Duration::from_secs(12));
        }
    }

    #[test]
    fn retries_and_reports_surviving_children_after_root_exits() {
        use std::os::windows::process::CommandExt;
        use std::process::{Command, Stdio};
        use windows_sys::Win32::System::Threading::CREATE_NO_WINDOW;
        for mode in ["retry", "denied"] {
            let nonce = std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos();
            let dir = std::env::temp_dir().join(format!("ShutStart-orphan-{nonce}"));
            std::fs::create_dir(&dir).unwrap();
            let root = format!("ShutStart-Fixture-{nonce}.exe");
            let leaf = format!("ShutStart-Leaf-{nonce}.exe");
            let test = std::env::current_exe().unwrap();
            std::fs::copy(&test, dir.join(&root)).unwrap();
            std::fs::copy(&test, dir.join(&leaf)).unwrap();
            let ready = dir.join("ready.txt");
            let mut parent = Command::new(dir.join(&root))
                .args(["--exact", "process::tests::orphan_fixture_process"])
                .env("SHUTSTART_FIXTURE_ROLE", "root")
                .env("SHUTSTART_FIXTURE_LEAF", &leaf)
                .env("SHUTSTART_FIXTURE_READY", &ready)
                .creation_flags(CREATE_NO_WINDOW)
                .stdin(Stdio::null())
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .spawn()
                .unwrap();
            let deadline = Instant::now() + Duration::from_secs(5);
            let child = loop {
                if let Some(pid) = std::fs::read_to_string(&ready)
                    .ok()
                    .and_then(|s| s.parse::<u32>().ok())
                {
                    break Target::inspect(&Entry {
                        pid,
                        parent: parent.id(),
                        name: leaf.clone(),
                    });
                }
                assert!(Instant::now() < deadline, "fixture did not start");
                std::thread::sleep(Duration::from_millis(25));
            };
            let result = Command::new(&test)
                .args([
                    "--exact",
                    "process::tests::close_fixture_from_sibling",
                    "--nocapture",
                ])
                .env("SHUTSTART_FIXTURE_EXE", &root)
                .env("SHUTSTART_FIXTURE_LEAF", &leaf)
                .env("SHUTSTART_ORPHAN_TEST", mode)
                .output()
                .unwrap();
            let root_gone = parent.try_wait().unwrap().is_some();
            let leaf_gone = child.exited();
            if !leaf_gone {
                let pid = std::fs::read_to_string(&ready).unwrap().parse().unwrap();
                if unsafe { windows_sys::Win32::UI::Shell::IsUserAnAdmin() } == 0
                    && session(pid).is_some_and(|session| session != 0)
                {
                    verify_pause_cleanup(pid, &leaf);
                }
                assert!(child.terminate(pid));
                unsafe {
                    WaitForSingleObject(child.handle.as_ref().unwrap().as_raw_handle(), 3000);
                }
            }
            if !root_gone {
                let _ = parent.kill();
            }
            parent.wait().unwrap();
            drop(child);
            drop(parent);
            std::fs::remove_file(dir.join(root)).unwrap();
            std::fs::remove_file(dir.join(leaf)).unwrap();
            std::fs::remove_file(ready).unwrap();
            std::fs::remove_dir(dir).unwrap();
            assert!(
                result.status.success(),
                "{}",
                String::from_utf8_lossy(&result.stderr)
            );
            assert!(root_gone);
            assert_eq!(leaf_gone, mode == "retry");
        }
    }

    fn verify_pause_cleanup(pid: u32, leaf: &str) {
        let target = Target::inspect(&Entry {
            pid,
            parent: 0,
            name: leaf.to_owned(),
        });
        let targets = HashMap::from([(pid, target)]);
        let handles = PausedThreads::for_targets(&targets);
        let witness = handles
            .0
            .first()
            .expect("fixture must be pausable")
            .try_clone()
            .unwrap();
        drop(handles);
        let raw = witness.as_raw_handle();
        unsafe {
            // Simulate another owner holding one suspension before our batch.
            // The failed close above must already have balanced its own counts.
            assert_eq!(SuspendThread(raw), 0);
            let batch = PausedThreads::for_targets(&targets);
            assert_eq!(SuspendThread(raw), 2);
            ResumeThread(raw);
            fn failed_operation(_batch: PausedThreads) -> Result<(), &'static str> {
                Err("injected error")
            }
            assert!(failed_operation(batch).is_err());
            assert_eq!(
                SuspendThread(raw),
                1,
                "error must balance exactly our suspension"
            );
            ResumeThread(raw);
            ResumeThread(raw);
        }
    }
}
