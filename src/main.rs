#![cfg_attr(not(test), windows_subsystem = "windows")]

mod boot;
mod config;
mod instance;
mod inventory;
mod launch;
mod process;
mod settings;
mod startup;

slint::include_modules!();

pub(crate) fn center_window(window: &slint::Window) {
    use windows_sys::Win32::{
        Foundation::POINT,
        Graphics::Gdi::{GetMonitorInfoW, MONITOR_DEFAULTTOPRIMARY, MONITORINFO, MonitorFromPoint},
        UI::WindowsAndMessaging::GetCursorPos,
    };
    let mut cursor = POINT { x: 0, y: 0 };
    let mut info: MONITORINFO = unsafe { std::mem::zeroed() };
    info.cbSize = std::mem::size_of::<MONITORINFO>() as u32;
    unsafe {
        GetCursorPos(&mut cursor);
        let monitor = MonitorFromPoint(cursor, MONITOR_DEFAULTTOPRIMARY);
        if GetMonitorInfoW(monitor, &mut info) == 0 {
            return;
        }
    }
    let area = info.rcWork;
    let size = window.size();
    let x = area.left + (area.right - area.left - size.width as i32).max(0) / 2;
    let y = area.top + (area.bottom - area.top - size.height as i32).max(0) / 2;
    window.set_position(slint::PhysicalPosition::new(x, y));
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if let Some(code) = launch::helper(&args) {
        std::process::exit(code);
    }
    if let Err(error) = run(&args) {
        config::log(&error);
        rfd::MessageDialog::new()
            .set_title("ShutStart")
            .set_level(rfd::MessageLevel::Error)
            .set_description(error)
            .show();
        std::process::exit(1);
    }
}

fn run(args: &[String]) -> Result<(), String> {
    if args.iter().any(|arg| arg != "--settings") {
        return Err("支持的启动选项为 --settings。".into());
    }
    let Some(_instance) = instance::acquire()? else {
        return Ok(());
    };
    let cfg = config::load()?;
    config::log("启动 ShutStart");
    if let Err(error) = startup::sync_if_moved() {
        config::log(&error);
    }
    let first = ["a_list", "b_list"]
        .iter()
        .all(|key| cfg[key].as_array().is_none_or(Vec::is_empty));
    if first || args.iter().any(|arg| arg == "--settings") {
        settings::open(|_| {
            let _ = slint::quit_event_loop();
        })?;
        return slint::run_event_loop().map_err(|e| e.to_string());
    }
    boot::run(cfg)
}
