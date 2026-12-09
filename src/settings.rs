use crate::{
    ProcessRow, SettingsItemRow, SettingsWindow, StartupRow, config, inventory, launch, process,
    startup,
};
use serde_json::{Value, json};
use slint::{ComponentHandle, Model, ModelRc, VecModel};
use std::cell::RefCell;
use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::rc::Rc;

const GENERAL: i32 = 0;
const CLOSE: i32 = 1;
const START: i32 = 2;
const INVENTORY: i32 = 3;
const SIZE_KEY: &str = "settings_dialog";

struct OpenWindow {
    _ui: SettingsWindow,
    editor: Rc<RefCell<Editor>>,
}

thread_local! {
    static OPEN: RefCell<Option<OpenWindow>> = const { RefCell::new(None) };
}

struct ProcessGroup {
    name: String,
    count: usize,
    system: bool,
}

struct Editor {
    lists: [Vec<Value>; 2],
    selected: [usize; 2],
    initial_auto: (bool, bool),
    first_run: bool,
    entries: Vec<inventory::Entry>,
    inventory_loaded: bool,
    processes: Vec<ProcessGroup>,
    picked: Vec<String>,
    picker_request: u64,
}

fn model<T: Clone + 'static>(rows: impl Iterator<Item = T>) -> ModelRc<T> {
    Rc::new(VecModel::from(rows.collect::<Vec<_>>())).into()
}

fn field<'a>(item: &'a Value, key: &str) -> &'a str {
    item[key].as_str().unwrap_or_default()
}

fn names(item: &Value) -> Vec<String> {
    item["process_names"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
        .map(str::to_owned)
        .collect()
}

fn normalized(name: &str) -> String {
    let name = name.trim().to_lowercase();
    name.strip_suffix(".exe").unwrap_or(&name).to_owned()
}

fn stem(path: &str) -> String {
    let path = path.trim_matches('"').replace('\\', "/");
    Path::new(&path)
        .file_stem()
        .unwrap_or_default()
        .to_string_lossy()
        .into_owned()
}

fn list_index(page: i32) -> Option<usize> {
    match page {
        CLOSE => Some(0),
        START => Some(1),
        _ => None,
    }
}

impl Editor {
    fn current_mut(&mut self, page: i32) -> Option<&mut Value> {
        let list = list_index(page)?;
        self.lists[list].get_mut(self.selected[list])
    }

    fn rows(&self, ui: &SettingsWindow) {
        ui.set_close_count(self.lists[0].len() as i32);
        ui.set_start_count(self.lists[1].len() as i32);
        let Some(list) = list_index(ui.get_page()) else {
            return;
        };
        ui.set_items(model(self.lists[list].iter().map(|item| {
            let name = field(item, "display_name");
            let detail = if list == 0 {
                names(item).join("、")
            } else {
                field(item, "exe_path").to_owned()
            };
            SettingsItemRow {
                name: if name.is_empty() {
                    "（未命名）"
                } else {
                    name
                }
                .into(),
                detail: detail.into(),
            }
        })));
    }

    fn load_form(&mut self, ui: &SettingsWindow) {
        self.rows(ui);
        ui.set_pending_name("".into());
        let page = ui.get_page();
        let Some(list) = list_index(page) else { return };
        let index = self.selected[list];
        let Some(item) = self.lists[list].get(index) else {
            ui.set_selection(-1);
            return;
        };
        ui.set_selection(index as i32);
        ui.set_item_name(field(item, "display_name").into());
        ui.set_checked(item["default_checked"].as_bool().unwrap_or(true));
        if page == CLOSE {
            ui.set_names(model(names(item).into_iter().map(Into::into)));
        } else {
            let path = field(item, "exe_path");
            ui.set_path(path.into());
            ui.set_arguments(field(item, "args").into());
            ui.set_directory(field(item, "working_dir").into());
            ui.set_path_missing(!path.is_empty() && !launch::exists(path));
            ui.set_admin(item["default_admin"].as_bool().unwrap_or(false));
        }
    }

    fn edit(&mut self, ui: &SettingsWindow) {
        let page = ui.get_page();
        if let Some(item) = self.current_mut(page) {
            item["display_name"] = json!(ui.get_item_name().as_str());
            item["default_checked"] = json!(ui.get_checked());
            if page == START {
                let path = ui.get_path();
                item["exe_path"] = json!(path.as_str());
                item["args"] = json!(ui.get_arguments().as_str());
                item["working_dir"] = json!(ui.get_directory().as_str());
                item["default_admin"] = json!(ui.get_admin());
                ui.set_path_missing(!path.is_empty() && !launch::exists(&path));
            }
            self.rows(ui);
        }
    }

    fn add_name(&mut self, ui: &SettingsWindow) {
        if ui.get_page() != CLOSE {
            return;
        }
        let input = ui.get_pending_name();
        let name = input.trim();
        if name.is_empty() {
            return;
        }
        if let Some(item) = self.current_mut(CLOSE) {
            let mut current = names(item);
            if !current.iter().any(|n| normalized(n) == normalized(name)) {
                current.push(name.to_owned());
                item["process_names"] = json!(current);
            }
            self.load_form(ui);
        }
    }

    fn navigate(&mut self, ui: &SettingsWindow, page: i32) {
        self.add_name(ui);
        ui.set_page(page);
        ui.set_message("".into());
        if page == INVENTORY && !self.inventory_loaded {
            self.refresh_entries(ui);
        } else {
            self.load_form(ui);
        }
    }

    fn refresh_entries(&mut self, ui: &SettingsWindow) {
        match inventory::list() {
            Ok(entries) => {
                self.entries = entries;
                self.inventory_loaded = true;
                ui.set_active_startup(-1);
                ui.set_message("".into());
            }
            Err(e) => ui.set_message(format!("读取启动项失败：{e}").into()),
        }
        self.filter_entries(ui);
    }

    fn filter_entries(&self, ui: &SettingsWindow) {
        let query = ui.get_startup_search().trim().to_lowercase();
        let show_services = ui.get_show_services();
        ui.set_startups(model(self.entries.iter().enumerate().filter_map(
            |(index, entry)| {
                if (!show_services && entry.service)
                    || ![&entry.name, &entry.command, &entry.source]
                        .iter()
                        .any(|s| s.to_lowercase().contains(&query))
                {
                    return None;
                }
                Some(StartupRow {
                    index: index as i32,
                    name: if entry.service {
                        format!("{}（服务类）", entry.name).into()
                    } else {
                        entry.name.as_str().into()
                    },
                    detail: entry.command.as_str().into(),
                    source: entry.source.as_str().into(),
                    editable: entry.editable,
                    on: entry.enabled,
                    reason: entry.readonly_reason.as_str().into(),
                })
            },
        )));
    }

    fn filter_processes(&self, ui: &SettingsWindow) {
        let query = ui.get_process_search().trim().to_lowercase();
        let show_system = ui.get_show_system();
        ui.set_processes(model(
            self.processes
                .iter()
                .filter(|p| (show_system || !p.system) && p.name.to_lowercase().contains(&query))
                .map(|p| ProcessRow {
                    name: p.name.as_str().into(),
                    selected: self
                        .picked
                        .iter()
                        .any(|n| normalized(n) == normalized(&p.name)),
                    detail: format!("{}{} 个", if p.system { "系统 · " } else { "" }, p.count)
                        .into(),
                }),
        ));
        ui.set_picked_count(self.picked.len() as i32);
    }

    fn pick(&mut self, ui: &SettingsWindow) {
        self.add_name(ui);
        let Some(item) = self.current_mut(CLOSE) else {
            return;
        };
        self.picked = names(item);
        self.processes.clear();
        self.picker_request += 1;
        let request = self.picker_request;
        ui.set_process_search("".into());
        ui.set_show_system(true);
        ui.set_picking(true);
        ui.set_message("正在读取进程列表…".into());
        self.filter_processes(ui);
        let weak = ui.as_weak();
        std::thread::spawn(move || {
            let result = process::list().map(|processes| {
                group_processes(
                    processes
                        .into_iter()
                        .map(|(pid, name)| (name, process::is_system(pid))),
                )
            });
            let _ = weak.upgrade_in_event_loop(move |ui| {
                OPEN.with(|open| {
                    let open = open.borrow();
                    let Some(open) = open.as_ref() else { return };
                    let mut editor = open.editor.borrow_mut();
                    if !ui.get_picking() || editor.picker_request != request {
                        return;
                    }
                    match result {
                        Ok(processes) => {
                            editor.processes = processes;
                            ui.set_message("".into());
                        }
                        Err(e) => ui.set_message(format!("读取进程失败：{e}").into()),
                    }
                    editor.filter_processes(&ui);
                })
            });
        });
    }

    fn save(&mut self, ui: &SettingsWindow) -> bool {
        self.add_name(ui);
        let lists = match clean(&self.lists) {
            Ok(lists) => lists,
            Err((list, row, message)) => {
                self.selected[list] = row;
                ui.set_page(if list == 0 { CLOSE } else { START });
                self.load_form(ui);
                ui.set_message(message.into());
                return false;
            }
        };
        let wanted = (ui.get_auto_on(), ui.get_auto_on() && ui.get_admin_on());
        let mut warning = None;
        let actual = if wanted != self.initial_auto || self.first_run {
            match startup::apply(wanted.0, wanted.1) {
                Ok(actual) => actual,
                Err(e) => match startup::state() {
                    Ok(actual) => {
                        warning = Some(e);
                        actual
                    }
                    Err(read) => {
                        ui.set_message(
                            format!("修改自启失败：{e}。读取当前状态失败：{read}").into(),
                        );
                        return false;
                    }
                },
            }
        } else {
            wanted
        };
        self.initial_auto = actual;
        self.first_run = false;
        ui.set_auto_on(actual.0);
        ui.set_admin_on(actual.1);
        let changes = json!({
            "a_list": lists[0], "b_list": lists[1], "autostart_enabled": actual.0,
            "autostart_admin": actual.1, "countdown_enabled": ui.get_timer_on(),
            "countdown_seconds": ui.get_seconds(), "countdown_action": if ui.get_action_index() == 1 { "execute" } else { "cancel" }
        });
        if let Err(e) = config::update(&changes) {
            ui.set_message(format!("保存配置失败：{e}").into());
            return false;
        }
        if let Some(warning) = warning {
            rfd::MessageDialog::new()
                .set_level(rfd::MessageLevel::Warning)
                .set_title("开机自启")
                .set_description(warning)
                .show();
        }
        true
    }
}

fn group_processes(processes: impl Iterator<Item = (String, bool)>) -> Vec<ProcessGroup> {
    let mut groups = BTreeMap::new();
    for (name, system) in processes.filter(|(name, _)| !name.is_empty()) {
        let group = groups.entry(normalized(&name)).or_insert(ProcessGroup {
            name,
            count: 0,
            system: true,
        });
        group.count += 1;
        group.system &= system;
    }
    groups.into_values().collect()
}

fn clean(lists: &[Vec<Value>; 2]) -> Result<[Vec<Value>; 2], (usize, usize, String)> {
    let mut result = [Vec::new(), Vec::new()];
    for (list, items) in lists.iter().enumerate() {
        for (row, item) in items.iter().enumerate() {
            let name = field(item, "display_name").trim();
            let mut item = item.clone();
            let source = if list == 0 {
                let names: Vec<_> = names(&item)
                    .into_iter()
                    .map(|n| n.trim().to_owned())
                    .filter(|n| !n.is_empty())
                    .collect();
                let first = names.first().cloned().unwrap_or_default();
                item["process_names"] = json!(names);
                first
            } else {
                for key in ["exe_path", "args", "working_dir"] {
                    item[key] = json!(field(&item, key).trim());
                }
                field(&item, "exe_path").to_owned()
            };
            if source.is_empty() {
                if name.is_empty() {
                    continue;
                }
                let missing = if list == 0 {
                    "填进程名"
                } else {
                    "选择程序"
                };
                return Err((list, row, format!("{name} 还没有{missing}")));
            }
            item["display_name"] = json!(if name.is_empty() {
                stem(&source)
            } else {
                name.to_owned()
            });
            result[list].push(item);
        }
    }
    Ok(result)
}

fn browse_file() -> Result<Option<PathBuf>, String> {
    use std::ffi::OsString;
    use std::os::windows::ffi::OsStringExt;
    use windows_sys::Win32::UI::Controls::Dialogs::*;
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        GetForegroundWindow, GetWindowThreadProcessId,
    };

    let filter: Vec<u16> = "程序、快捷方式及脚本\0*.exe;*.lnk;*.bat;*.cmd;*.com\0所有文件\0*.*\0\0"
        .encode_utf16()
        .collect();
    let mut path = vec![0u16; 32_768];
    // The common dialog writes into our buffer synchronously. Keep .lnk paths
    // intact so the launch honors the shortcut's own arguments and directory.
    unsafe {
        let mut dialog: OPENFILENAMEW = std::mem::zeroed();
        let foreground = GetForegroundWindow();
        let mut pid = 0;
        GetWindowThreadProcessId(foreground, &mut pid);
        if pid == std::process::id() {
            dialog.hwndOwner = foreground;
        }
        dialog.lStructSize = std::mem::size_of::<OPENFILENAMEW>() as u32;
        dialog.lpstrFilter = filter.as_ptr();
        dialog.lpstrFile = path.as_mut_ptr();
        dialog.nMaxFile = path.len() as u32;
        dialog.Flags = OFN_EXPLORER | OFN_NOCHANGEDIR | OFN_NODEREFERENCELINKS | OFN_FILEMUSTEXIST;
        if GetOpenFileNameW(&mut dialog) == 0 {
            let code = CommDlgExtendedError();
            return if code == 0 {
                Ok(None)
            } else {
                Err(format!("无法打开文件选择器（{code:#x}）"))
            };
        }
    }
    let end = path.iter().position(|c| *c == 0).unwrap_or(path.len());
    Ok(Some(OsString::from_wide(&path[..end]).into()))
}

fn open_location(path: &Path, select: bool) -> Result<(), String> {
    use std::os::windows::process::CommandExt;
    if !path.exists() {
        return Err(format!("找不到文件：{}", path.display()));
    }
    let explorer = std::env::var_os("WINDIR")
        .map(PathBuf::from)
        .ok_or_else(|| String::from("找不到 Windows 目录"))?
        .join("explorer.exe");
    let mut command = std::process::Command::new(explorer);
    if select {
        command.raw_arg(format!("/select,\"{}\"", path.display()));
    } else {
        command.arg(path);
    }
    command.spawn().map(|_| ()).map_err(|e| e.to_string())
}

pub fn open(on_closed: impl Fn(bool) + 'static) -> Result<(), String> {
    if OPEN.with(|open| open.borrow().is_some()) {
        return Ok(());
    }
    let cfg = config::load()?;
    let lists = ["a_list", "b_list"].map(|key| cfg[key].as_array().cloned().unwrap_or_default());
    let first_run = lists.iter().all(Vec::is_empty);
    let (initial_auto, startup_error) = match startup::state() {
        Ok((enabled, admin)) => (
            (
                enabled || (first_run && cfg["autostart_enabled"] == true),
                admin,
            ),
            None,
        ),
        Err(err) => (
            (
                cfg["autostart_enabled"] == true,
                cfg["autostart_admin"] == true,
            ),
            Some(err),
        ),
    };
    let mut editor = Editor {
        lists,
        selected: [0, 0],
        initial_auto,
        first_run,
        entries: Vec::new(),
        inventory_loaded: false,
        processes: Vec::new(),
        picked: Vec::new(),
        picker_request: 0,
    };
    let ui = SettingsWindow::new().map_err(|e| e.to_string())?;
    ui.set_first_run(first_run);
    ui.set_version_text(concat!("ShutStart  ", env!("CARGO_PKG_VERSION")).into());
    ui.set_timer_on(cfg["countdown_enabled"] == true);
    ui.set_seconds(cfg["countdown_seconds"].as_i64().unwrap_or(60) as i32);
    ui.set_action_index(i32::from(field(&cfg, "countdown_action") == "execute"));
    ui.set_show_services(cfg["show_service_startups"] == true);
    ui.set_auto_on(initial_auto.0);
    ui.set_admin_on(initial_auto.1);
    ui.set_page(if first_run { CLOSE } else { GENERAL });
    editor.load_form(&ui);
    if let Some(e) = startup_error {
        ui.set_message(format!("读取自启状态失败：{e}").into());
    }
    if let Some((w, h)) = config::size(&cfg, SIZE_KEY) {
        ui.window()
            .set_size(slint::LogicalSize::new(w as f32, h as f32));
    }

    let editor = Rc::new(RefCell::new(editor));
    // All handlers use weak window references. OPEN owns the window only while
    // visible, including when opened directly from the installer or start menu.
    macro_rules! handle {
        ($callback:ident, |$u:ident, $e:ident $(, $arg:ident)*| $body:block) => {{
            let weak = ui.as_weak();
            let state = Rc::clone(&editor);
            ui.$callback(move |$($arg),*| {
                if let Some(window) = weak.upgrade() {
                    let $u = &window;
                    let $e = &mut *state.borrow_mut();
                    $body
                }
            });
        }};
    }
    handle!(on_navigate, |u, e, page| {
        e.navigate(u, page);
    });
    handle!(on_edit, |u, e| {
        e.edit(u);
    });
    handle!(on_add_name, |u, e| {
        e.add_name(u);
    });
    handle!(on_select_item, |u, e, row| {
        let Some(list) = list_index(u.get_page()) else {
            return;
        };
        if (row as usize) < e.lists[list].len() {
            e.add_name(u);
            e.selected[list] = row as usize;
            e.load_form(u);
        }
    });
    handle!(on_add_item, |u, e| {
        let Some(list) = list_index(u.get_page()) else {
            return;
        };
        e.add_name(u);
        let item = if list == 0 {
            json!({"id":config::new_id("a"), "display_name":"", "process_names":[], "default_checked":true})
        } else {
            json!({"id":config::new_id("b"), "display_name":"", "exe_path":"", "args":"",
                "working_dir":"", "default_checked":true, "default_admin":false})
        };
        e.selected[list] = e.lists[list].len();
        e.lists[list].push(item);
        e.load_form(u);
    });
    handle!(on_move_item, |u, e, delta| {
        let Some(list) = list_index(u.get_page()) else {
            return;
        };
        let row = e.selected[list];
        if let Some(next) = row.checked_add_signed(delta as isize)
            && next < e.lists[list].len()
            && row < e.lists[list].len()
        {
            e.add_name(u);
            e.lists[list].swap(row, next);
            e.selected[list] = next;
            e.load_form(u);
        }
    });
    handle!(on_delete_item, |u, e| {
        let Some(list) = list_index(u.get_page()) else {
            return;
        };
        let row = e.selected[list];
        if row < e.lists[list].len() {
            e.lists[list].remove(row);
            e.selected[list] = row.min(e.lists[list].len().saturating_sub(1));
            e.load_form(u);
        }
    });
    handle!(on_remove_name, |u, e, index| {
        if let Some(item) = e.current_mut(CLOSE) {
            let mut current = names(item);
            if (index as usize) < current.len() {
                current.remove(index as usize);
                item["process_names"] = json!(current);
                e.load_form(u);
            }
        }
    });
    handle!(on_browse, |u, e| {
        match browse_file() {
            Ok(Some(path)) => {
                let path = path.to_string_lossy();
                u.set_path(path.as_ref().into());
                if u.get_item_name().is_empty() {
                    u.set_item_name(stem(&path).into());
                }
                e.edit(u);
            }
            Ok(None) => {}
            Err(err) => u.set_message(err.into()),
        }
    });
    handle!(on_pick, |u, e| {
        e.pick(u);
    });
    handle!(on_filter_processes, |u, e| {
        e.filter_processes(u);
    });
    handle!(on_toggle_process, |u, e, name, on| {
        let key = normalized(&name);
        if on {
            if !e.picked.iter().any(|n| normalized(n) == key) {
                e.picked.push(name.to_string());
            }
        } else {
            e.picked.retain(|n| normalized(n) != key);
        }
        let rows = u.get_processes();
        if let Some((i, mut row)) = rows.iter().enumerate().find(|(_, row)| row.name == name) {
            row.selected = on;
            rows.set_row_data(i, row);
        }
        u.set_picked_count(e.picked.len() as i32);
    });
    handle!(on_end_pick, |u, e, apply| {
        if apply && !e.picked.is_empty() {
            let picked = std::mem::take(&mut e.picked);
            if let Some(item) = e.current_mut(CLOSE) {
                if field(item, "display_name").is_empty() {
                    item["display_name"] = json!(stem(&picked[0]));
                }
                item["process_names"] = json!(picked);
            }
        }
        u.set_picking(false);
        u.set_message("".into());
        e.load_form(u);
    });
    handle!(on_refresh_startups, |u, e| {
        e.refresh_entries(u);
    });
    handle!(on_filter_startups, |u, e| {
        e.filter_entries(u);
    });
    handle!(on_service_filter, |u, e| {
        let show = u.get_show_services();
        if let Err(err) = config::update(&json!({"show_service_startups": show})) {
            u.set_show_services(!show);
            u.set_message(format!("保存筛选条件失败：{err}").into());
        }
        e.filter_entries(u);
    });
    handle!(on_toggle_startup, |u, e, index, on| {
        if let Some(entry) = e.entries.get_mut(index as usize) {
            match inventory::set_enabled(entry, on) {
                Ok(()) => {
                    entry.enabled = on;
                    u.set_message("".into());
                }
                Err(err) => u.set_message(format!("{}：{err}", entry.name).into()),
            }
            e.filter_entries(u);
        }
    });
    handle!(on_startup_action, |u, e, index, copy| {
        if let Some(entry) = e.entries.get(index as usize) {
            let result = if copy {
                arboard::Clipboard::new()
                    .and_then(|mut c| c.set_text(entry.command.clone()))
                    .map_err(|e| e.to_string())
            } else {
                open_location(Path::new(&entry.location), true)
            };
            u.set_message(result.err().unwrap_or_default().into());
        }
    });
    let weak = ui.as_weak();
    ui.on_open_folder(move || {
        if let Err(err) = config::dir().and_then(|dir| open_location(&dir, false))
            && let Some(ui) = weak.upgrade()
        {
            ui.set_message(err.into());
        }
    });

    let closed: Rc<dyn Fn(bool)> = Rc::new(on_closed);
    let finish = Rc::new(move |ui: &SettingsWindow, saved: bool| {
        let size = ui.window().size().to_logical(ui.window().scale_factor());
        if let Err(e) = config::set_size(
            SIZE_KEY,
            size.width.round() as u32,
            size.height.round() as u32,
        ) {
            config::log(&format!("保存设置窗口大小失败：{e}"));
        }
        let _ = ui.hide();
        OPEN.with(|open| open.borrow_mut().take());
        closed(saved);
    });
    let accept = Rc::clone(&finish);
    handle!(on_save, |u, e| {
        if e.save(u) {
            accept(u, true);
        }
    });
    let cancel = Rc::clone(&finish);
    let weak = ui.as_weak();
    ui.on_cancel(move || {
        if let Some(ui) = weak.upgrade() {
            cancel(&ui, false);
        }
    });
    let weak = ui.as_weak();
    ui.window().on_close_requested(move || {
        if let Some(ui) = weak.upgrade() {
            if ui.get_picking() {
                ui.invoke_end_pick(false);
            } else {
                finish(&ui, false);
            }
        }
        slint::CloseRequestResponse::KeepWindowShown
    });
    ui.show().map_err(|e| e.to_string())?;
    crate::center_window(ui.window());
    OPEN.with(|open| *open.borrow_mut() = Some(OpenWindow { _ui: ui, editor }));
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn editing_lists_preserves_extra_fields_and_fills_names() {
        let data = [
            vec![
                json!({"display_name":"", "process_names":["", " App.exe "], "extension":12}),
                json!({}),
            ],
            vec![
                json!({"display_name":"", "exe_path":" C:\\My Tools\\Start.lnk ", "args":"  --log \"a b\"  "}),
            ],
        ];
        let [a, b] = clean(&data).unwrap();
        assert_eq!(a.len(), 1);
        assert_eq!(a[0]["extension"], 12);
        assert_eq!(a[0]["display_name"], "App");
        assert_eq!(a[0]["process_names"], json!(["App.exe"]));
        assert_eq!(b[0]["display_name"], "Start");
        assert_eq!(b[0]["args"], "--log \"a b\"");
    }

    #[test]
    fn incomplete_named_item_selects_its_editor() {
        let data = [vec![], vec![json!({}), json!({"display_name":"Browser"})]];
        let (page, index, error) = clean(&data).unwrap_err();
        assert_eq!((page, index), (1, 1));
        assert!(error.contains("Browser"));
    }

    #[test]
    fn picker_groups_case_and_suffix_and_keeps_mixed_owners_visible() {
        let groups = group_processes(
            [
                ("App.EXE".into(), true),
                ("app".into(), false),
                ("Svc".into(), true),
            ]
            .into_iter(),
        );
        assert_eq!(groups.len(), 2);
        assert_eq!(groups[0].name, "App.EXE");
        assert_eq!(groups[0].count, 2);
        assert!(!groups[0].system);
        assert!(groups[1].system);
    }
}
