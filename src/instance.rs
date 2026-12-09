use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};
use std::ptr::{null, null_mut};
use std::sync::Arc;
use std::sync::atomic::{AtomicU32, Ordering};
use std::time::{Duration, Instant};
use windows_sys::Win32::{
    Foundation::{
        ERROR_ACCESS_DENIED, ERROR_ALREADY_EXISTS, GetLastError, HWND, INVALID_HANDLE_VALUE,
        LocalFree, WAIT_OBJECT_0,
    },
    Security::{
        Authorization::{ConvertStringSecurityDescriptorToSecurityDescriptorW, SDDL_REVISION_1},
        SECURITY_ATTRIBUTES,
    },
    System::{
        Memory::{
            CreateFileMappingW, FILE_MAP_READ, FILE_MAP_WRITE, MapViewOfFile, OpenFileMappingW,
            PAGE_READWRITE, UnmapViewOfFile,
        },
        RemoteDesktop::ProcessIdToSessionId,
        Threading::{
            CreateEventW, CreateMutexW, EVENT_MODIFY_STATE, GetCurrentThreadId, INFINITE,
            OpenEventW, SetEvent, WaitForMultipleObjects, WaitForSingleObject,
        },
    },
    UI::WindowsAndMessaging::{
        AllowSetForegroundWindow, EnumThreadWindows, GWL_STYLE, GetLastActivePopup,
        GetWindowLongPtrW, GetWindowTextLengthW, IsIconic, IsWindowVisible, SW_RESTORE,
        SetForegroundWindow, ShowWindowAsync, WS_CAPTION,
    },
};

pub struct Guard {
    _mutex: OwnedHandle,
    _pid_map: OwnedHandle,
    stop: Arc<OwnedHandle>,
    worker: Option<std::thread::JoinHandle<()>>,
}

impl Drop for Guard {
    fn drop(&mut self) {
        unsafe {
            SetEvent(self.stop.as_raw_handle());
        }
        if let Some(worker) = self.worker.take() {
            let _ = worker.join();
        }
    }
}

struct Descriptor(SECURITY_ATTRIBUTES);

impl Descriptor {
    fn for_interactive_user(access: &str) -> Result<Self, String> {
        let sddl = wide(&format!(
            "D:P(A;;GA;;;SY)(A;;GA;;;BA)(A;;GA;;;OW)(A;;{access};;;IU)S:(ML;;NW;;;ME)"
        ));
        let mut descriptor = null_mut();
        if unsafe {
            ConvertStringSecurityDescriptorToSecurityDescriptorW(
                sddl.as_ptr(),
                SDDL_REVISION_1,
                &mut descriptor,
                null_mut(),
            )
        } == 0
        {
            return Err(std::io::Error::last_os_error().to_string());
        }
        Ok(Self(SECURITY_ATTRIBUTES {
            nLength: std::mem::size_of::<SECURITY_ATTRIBUTES>() as u32,
            lpSecurityDescriptor: descriptor,
            bInheritHandle: 0,
        }))
    }
}

impl Drop for Descriptor {
    fn drop(&mut self) {
        unsafe {
            LocalFree(self.0.lpSecurityDescriptor);
        }
    }
}

fn wide(s: &str) -> Vec<u16> {
    s.encode_utf16().chain(Some(0)).collect()
}

fn owner_pid(map_name: &[u16]) -> Option<u32> {
    unsafe {
        let map = OpenFileMappingW(FILE_MAP_READ, 0, map_name.as_ptr());
        if map.is_null() {
            return None;
        }
        let _map = OwnedHandle::from_raw_handle(map);
        let view = MapViewOfFile(map, FILE_MAP_READ, 0, 0, 4);
        if view.Value.is_null() {
            return None;
        }
        let pid = (*view.Value.cast::<AtomicU32>()).load(Ordering::Acquire);
        UnmapViewOfFile(view);
        (pid != 0).then_some(pid)
    }
}

unsafe extern "system" fn find_window(hwnd: HWND, data: isize) -> i32 {
    unsafe {
        // UI runtimes and input methods own additional windows on this thread.
        // Select a visible, captioned application window, including minimized ones.
        if IsWindowVisible(hwnd) != 0
            && GetWindowTextLengthW(hwnd) > 0
            && GetWindowLongPtrW(hwnd, GWL_STYLE) as u32 & WS_CAPTION == WS_CAPTION
        {
            *(data as *mut HWND) = hwnd;
            return 0;
        }
    }
    1
}

fn activate(ui_thread: u32) -> bool {
    let mut root: HWND = null_mut();
    unsafe {
        EnumThreadWindows(
            ui_thread,
            Some(find_window),
            &mut root as *mut HWND as isize,
        );
        if root.is_null() {
            return false;
        }
        if IsIconic(root) != 0 {
            ShowWindowAsync(root, SW_RESTORE);
        }
        let popup = GetLastActivePopup(root);
        let window = if !popup.is_null() && IsWindowVisible(popup) != 0 {
            popup
        } else {
            root
        };
        if window != root && IsIconic(window) != 0 {
            ShowWindowAsync(window, SW_RESTORE);
        }
        SetForegroundWindow(window);
    }
    true
}

pub fn acquire() -> Result<Option<Guard>, String> {
    let pid = std::process::id();
    let mut session = 0;
    if unsafe { ProcessIdToSessionId(pid, &mut session) } == 0 {
        return Err(std::io::Error::last_os_error().to_string());
    }
    let user = std::env::var("USERNAME").unwrap_or_else(|_| "user".into());
    let key = format!("ShutStart-{user}-{session}");
    acquire_named(&key)
}

fn acquire_named(key: &str) -> Result<Option<Guard>, String> {
    use std::io::Write;
    let pid = std::process::id();
    let mutex_name = wide(&format!("Local\\{key}"));
    let map_name = wide(&format!("Local\\{key}-Owner"));
    let event_name = wide(&format!("Local\\{key}-Activate"));
    let raw = unsafe { CreateMutexW(null(), 0, mutex_name.as_ptr()) };
    let error = unsafe { GetLastError() };
    let mutex = (!raw.is_null()).then(|| unsafe { OwnedHandle::from_raw_handle(raw) });
    if error == ERROR_ALREADY_EXISTS || (raw.is_null() && error == ERROR_ACCESS_DENIED) {
        let deadline = Instant::now() + Duration::from_secs(3);
        loop {
            if let Some(owner) = owner_pid(&map_name) {
                unsafe {
                    AllowSetForegroundWindow(owner);
                    let event = OpenEventW(EVENT_MODIFY_STATE, 0, event_name.as_ptr());
                    if !event.is_null() {
                        let _event = OwnedHandle::from_raw_handle(event);
                        if SetEvent(event) != 0 {
                            return Ok(None);
                        }
                    }
                }
            } else if let Ok(mut pipe) = std::fs::OpenOptions::new()
                .write(true)
                .open(format!(r"\\.\pipe\{key}"))
            {
                // A v1.5.0 instance can still own the mutex during an upgrade.
                unsafe {
                    AllowSetForegroundWindow(u32::MAX);
                }
                let _ = pipe.write_all(b"activate");
                return Ok(None);
            }
            if Instant::now() >= deadline {
                return Ok(None);
            }
            std::thread::sleep(Duration::from_millis(75));
        }
    }
    let mutex = mutex.ok_or_else(|| std::io::Error::from_raw_os_error(error as i32).to_string())?;
    // Elevated and ordinary instances share only a read-only PID and a
    // one-bit activation request within this desktop session.
    let map_security = Descriptor::for_interactive_user("GR")?;
    let map = unsafe {
        CreateFileMappingW(
            INVALID_HANDLE_VALUE,
            &map_security.0,
            PAGE_READWRITE,
            0,
            4,
            map_name.as_ptr(),
        )
    };
    if map.is_null() {
        return Err(std::io::Error::last_os_error().to_string());
    }
    let pid_map = unsafe { OwnedHandle::from_raw_handle(map) };
    unsafe {
        let view = MapViewOfFile(map, FILE_MAP_WRITE, 0, 0, 4);
        if view.Value.is_null() {
            return Err(std::io::Error::last_os_error().to_string());
        }
        (*view.Value.cast::<AtomicU32>()).store(pid, Ordering::Release);
        UnmapViewOfFile(view);
    }
    let event_security = Descriptor::for_interactive_user("0x0002")?;
    let event = unsafe { CreateEventW(&event_security.0, 0, 0, event_name.as_ptr()) };
    if event.is_null() {
        return Err(std::io::Error::last_os_error().to_string());
    }
    let event = unsafe { OwnedHandle::from_raw_handle(event) };
    let stop = unsafe { CreateEventW(null(), 1, 0, null()) };
    if stop.is_null() {
        return Err(std::io::Error::last_os_error().to_string());
    }
    let stop = Arc::new(unsafe { OwnedHandle::from_raw_handle(stop) });
    let shutdown = stop.clone();
    let ui_thread = unsafe { GetCurrentThreadId() };
    let worker = std::thread::Builder::new()
        .name("window-activation".into())
        .spawn(move || {
            let handles = [shutdown.as_raw_handle(), event.as_raw_handle()];
            while unsafe { WaitForMultipleObjects(2, handles.as_ptr(), 0, INFINITE) }
                == WAIT_OBJECT_0 + 1
            {
                // The first window may still be loading when a second launch arrives.
                for _ in 0..40 {
                    if activate(ui_thread)
                        || unsafe { WaitForSingleObject(shutdown.as_raw_handle(), 75) }
                            == WAIT_OBJECT_0
                    {
                        break;
                    }
                }
            }
        })
        .map_err(|err| err.to_string())?;
    Ok(Some(Guard {
        _mutex: mutex,
        _pid_map: pid_map,
        stop,
        worker: Some(worker),
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn second_instance_signals_owner_and_releases_objects_on_exit() {
        let key = format!("ShutStart-Test-{}", std::process::id());
        let primary = acquire_named(&key).unwrap().unwrap();
        assert_eq!(
            owner_pid(&wide(&format!("Local\\{key}-Owner"))),
            Some(std::process::id())
        );
        assert!(acquire_named(&key).unwrap().is_none());
        drop(primary);
        assert!(acquire_named(&key).unwrap().is_some());
    }
}
