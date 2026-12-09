use crate::{
    ProcessRow, SettingsItemRow, SettingsWindow, StartupRow, config, inventory, launch, process,
    startup,
};
use serde_json::{Value, json};
use slint::{ComponentHandle, Model, ModelRc, VecModel};
use std::cell::{Cell, RefCell};
use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::rc::Rc;
use std::sync::{Arc, Mutex, OnceLock, mpsc};
use std::time::Duration;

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
    static PATH_REVISION: Cell<u64> = const { Cell::new(0) };
}

struct ProcessGroup {
    name: String,
    count: usize,
    system: bool,
}

struct Editor {
    lists: [Vec<Value>; 2],
    selected: [usize; 2],
    auto: AutoForm,
    entries: Vec<inventory::Entry>,
    inventory_loaded: bool,
    processes: Vec<ProcessGroup>,
    picked: Vec<String>,
    picker_request: u64,
    path_timer: slint::Timer,
}

// One worker for the entire application, including repeated opens of Settings.
// A slow network path may still be in flight; only the newest pending edit matters.
struct LatestWorker<T> {
    pending: Arc<Mutex<Option<T>>>,
    wake: mpsc::SyncSender<()>,
}

impl<T: Send + 'static> LatestWorker<T> {
    fn new(name: &str, mut run: impl FnMut(T) + Send + 'static) -> std::io::Result<Self> {
        let pending = Arc::new(Mutex::new(None));
        let work = Arc::clone(&pending);
        let (wake, receiver) = mpsc::sync_channel(1);
        std::thread::Builder::new()
            .name(name.into())
            .spawn(move || {
                while receiver.recv().is_ok() {
                    let job = work.lock().unwrap_or_else(|e| e.into_inner()).take();
                    if let Some(job) = job {
                        run(job);
                    }
                }
            })?;
        Ok(Self { pending, wake })
    }

    fn submit(&self, job: T) {
        *self.pending.lock().unwrap_or_else(|e| e.into_inner()) = Some(job);
        let _ = self.wake.try_send(());
    }
}

struct PathCheck {
    window: slint::Weak<SettingsWindow>,
    path: String,
    revision: u64,
}

fn validate_path(ui: &SettingsWindow, timer: &slint::Timer) {
    ui.set_path_missing(false);
    timer.stop();
    let revision = PATH_REVISION.with(|id| {
        let next = id.get().wrapping_add(1);
        id.set(next);
        next
    });
    let path = ui.get_path().to_string();
    if path.trim().is_empty() {
        return;
    }
    let window = ui.as_weak();
    timer.start(
        slint::TimerMode::SingleShot,
        Duration::from_millis(250),
        move || {
            static WORKER: OnceLock<std::io::Result<LatestWorker<PathCheck>>> = OnceLock::new();
            let worker = WORKER.get_or_init(|| {
                LatestWorker::new("settings-path-check", |job: PathCheck| {
                    let missing = !launch::exists(&job.path);
                    let _ = job.window.upgrade_in_event_loop(move |ui| {
                        if PATH_REVISION.get() == job.revision
                            && ui.get_page() == START
                            && ui.get_selection() >= 0
                            && ui.get_path().as_str() == job.path
                        {
                            ui.set_path_missing(missing);
                        }
                    });
                })
            });
            match worker {
                Ok(worker) => worker.submit(PathCheck {
                    window: window.clone(),
                    path: path.clone(),
                    revision,
                }),
                Err(error) => {
                    if let Some(ui) = window.upgrade() {
                        ui.set_message(format!("无法检查程序路径：{error}").into());
                    }
                }
            }
        },
    );
}

fn item_row(item: &Value, list: usize) -> SettingsItemRow {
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
        ui.set_items(model(
            self.lists[list].iter().map(|item| item_row(item, list)),
        ));
    }

    fn load_form(&mut self, ui: &SettingsWindow) {
        self.path_timer.stop();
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
            validate_path(ui, &self.path_timer);
            ui.set_admin(item["default_admin"].as_bool().unwrap_or(false));
        }
    }

    fn edit(&mut self, ui: &SettingsWindow) {
        let Some(list) = list_index(ui.get_page()) else {
            return;
        };
        let row = self.selected[list];
        let Some(item) = self.lists[list].get_mut(row) else {
            return;
        };
        let name = ui.get_item_name();
        let mut row_changed = name.as_str() != field(item, "display_name");
        item["display_name"] = json!(name.as_str());
        item["default_checked"] = json!(ui.get_checked());
        if list == 1 {
            let path = ui.get_path();
            if field(item, "exe_path") != path.as_str() {
                validate_path(ui, &self.path_timer);
                item["exe_path"] = json!(path.as_str());
                row_changed = true;
            }
            item["args"] = json!(ui.get_arguments().as_str());
            item["working_dir"] = json!(ui.get_directory().as_str());
            item["default_admin"] = json!(ui.get_admin());
        }
        if row_changed {
            ui.get_items().set_row_data(row, item_row(item, list));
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
        if ui.get_inventory_loading() {
            return;
        }
        static WORKER: OnceLock<std::io::Result<LatestWorker<slint::Weak<SettingsWindow>>>> =
            OnceLock::new();
        let worker = WORKER.get_or_init(|| {
            LatestWorker::new(
                "startup-inventory",
                |window: slint::Weak<SettingsWindow>| {
                    let entries = inventory::list();
                    let _ = window.upgrade_in_event_loop(move |ui| {
                        OPEN.with_borrow(|open| {
                            let Some(open) = open else { return };
                            if !std::ptr::eq(open._ui.window(), ui.window()) {
                                return;
                            }
                            let mut editor = open.editor.borrow_mut();
                            ui.set_inventory_loading(false);
                            match entries {
                                Ok(rows) => {
                                    editor.entries = rows;
                                    editor.inventory_loaded = true;
                                    editor.filter_entries(&ui);
                                }
                                Err(error) if ui.get_page() == INVENTORY => {
                                    ui.set_message(format!("读取启动项失败：{error}").into())
                                }
                                Err(error) => config::log(&format!("读取启动项失败：{error}")),
                            }
                        })
                    });
                },
            )
        });
        match worker {
            Ok(worker) => {
                self.entries.clear();
                self.inventory_loaded = false;
                self.filter_entries(ui);
                ui.set_active_startup(-1);
                ui.set_inventory_loading(true);
                ui.set_message("".into());
                worker.submit(ui.as_weak());
            }
            Err(error) => ui.set_message(format!("无法读取启动项：{error}").into()),
        }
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

    fn save(&mut self, ui: &SettingsWindow) -> Result<Option<String>, String> {
        self.add_name(ui);
        let lists = match clean(&self.lists) {
            Ok(lists) => lists,
            Err((list, row, message)) => {
                self.selected[list] = row;
                ui.set_page(if list == 0 { CLOSE } else { START });
                self.load_form(ui);
                return Err(message);
            }
        };
        let wanted = (ui.get_auto_on(), ui.get_auto_on() && ui.get_admin_on());
        let changes = json!({
            "a_list": lists[0], "b_list": lists[1], "countdown_enabled": ui.get_timer_on(),
            "countdown_seconds": ui.get_seconds(), "countdown_action": if ui.get_action_index() == 1 { "execute" } else { "cancel" }
        });
        persist_settings(
            changes,
            self.auto.observed,
            self.auto.request(wanted),
            |patch| config::update(patch).map(|_| ()),
            startup::apply,
            startup::state,
        )
    }
}

type AutoMode = (bool, bool);

struct AutoForm {
    initial: AutoMode,
    observed: Option<AutoMode>,
    first_run_default: bool,
}

impl AutoForm {
    fn new(
        observed: Option<AutoMode>,
        configured: AutoMode,
        empty_lists: bool,
        soft_disabled: impl FnOnce() -> Result<bool, String>,
    ) -> Self {
        let mut initial = observed.unwrap_or(configured);
        let mut first_run_default = false;
        if empty_lists && configured.0 && !observed.is_some_and(|mode| mode.0) {
            // Respect a disabled Task Manager switch even for an empty profile.
            match soft_disabled() {
                Ok(false) => {
                    initial.0 = true;
                    first_run_default = true;
                }
                Ok(true) => initial = (false, false),
                Err(error) => config::log(&format!("读取普通自启启用标记失败：{error}")),
            }
        }
        Self {
            initial,
            observed,
            first_run_default,
        }
    }

    fn request(&self, wanted: AutoMode) -> Option<AutoMode> {
        (self.observed != Some(wanted)
            && (wanted != self.initial || (self.first_run_default && wanted.0)))
            .then_some(wanted)
    }

    fn inventory_toggled(&mut self, wanted: AutoMode, run_enabled: bool) -> AutoMode {
        let unchanged = wanted == self.initial;
        let admin = self.observed.unwrap_or(self.initial).1;
        self.initial = (admin || run_enabled, admin);
        if self.observed.is_some() {
            self.observed = Some(self.initial);
        }
        self.first_run_default = false;
        if unchanged { self.initial } else { wanted }
    }
}

fn persist_settings(
    mut changes: Value,
    observed: Option<AutoMode>,
    request: Option<AutoMode>,
    mut write: impl FnMut(&Value) -> Result<(), String>,
    apply: impl FnOnce(bool, bool) -> Result<AutoMode, String>,
    read: impl FnOnce() -> Result<AutoMode, String>,
) -> Result<Option<String>, String> {
    if request.is_none()
        && let Some((enabled, admin)) = observed
    {
        changes["autostart_enabled"] = json!(enabled);
        changes["autostart_admin"] = json!(admin);
    }
    // Commit user edits before touching Windows. A failed config write must not
    // alter the OS; an unavailable scheduler must not discard the saved lists.
    write(&changes).map_err(|e| format!("保存配置失败：{e}"))?;
    let Some((enabled, admin)) = request else {
        return Ok(None);
    };
    let (actual, mut messages) = match apply(enabled, admin) {
        Ok(mode) => (mode, vec![]),
        Err(error) => match read() {
            Ok(mode) => (mode, vec![error]),
            Err(query_error) => {
                return Ok(Some(format!(
                    "修改自启失败：{error}。读取当前状态失败：{query_error}。已保留原自启配置。"
                )));
            }
        },
    };
    let patch = json!({"autostart_enabled":actual.0, "autostart_admin":actual.1});
    if let Err(error) = write(&patch) {
        messages.push(format!(
            "软件清单已保存，记录 Windows 自启状态失败：{error}"
        ));
    }
    Ok((!messages.is_empty()).then(|| messages.join("\n")))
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
    let startup_state = startup::state();
    let enabled = cfg["autostart_enabled"] == true;
    let auto = AutoForm::new(
        startup_state.as_ref().ok().copied(),
        (enabled, enabled && cfg["autostart_admin"] == true),
        first_run,
        startup::run_soft_disabled,
    );
    let initial_auto = auto.initial;
    let mut editor = Editor {
        lists,
        selected: [0, 0],
        auto,
        entries: Vec::new(),
        inventory_loaded: false,
        processes: Vec::new(),
        picked: Vec::new(),
        picker_request: 0,
        path_timer: slint::Timer::default(),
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
    if let Err(e) = startup_state {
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
    let weak = ui.as_weak();
    let edit_after_browse = Rc::clone(&editor);
    ui.on_browse(move || {
        let Some(u) = weak.upgrade() else { return };
        match browse_file() {
            Ok(Some(path)) => {
                let path = path.to_string_lossy();
                u.set_path(path.as_ref().into());
                if u.get_item_name().is_empty() {
                    u.set_item_name(stem(&path).into());
                }
                edit_after_browse.borrow_mut().edit(&u);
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
                    if entry.is_shutstart_run() {
                        let wanted = (u.get_auto_on(), u.get_auto_on() && u.get_admin_on());
                        let (enabled, admin) = e.auto.inventory_toggled(wanted, on);
                        u.set_auto_on(enabled);
                        u.set_admin_on(admin);
                    }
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
    let weak = ui.as_weak();
    let save_editor = Rc::clone(&editor);
    ui.on_save(move || {
        let Some(ui) = weak.upgrade() else { return };
        let result = save_editor.borrow_mut().save(&ui);
        match result {
            Ok(warning) => {
                accept(&ui, true);
                if let Some(warning) = warning {
                    rfd::MessageDialog::new()
                        .set_level(rfd::MessageLevel::Warning)
                        .set_title("开机自启")
                        .set_description(warning)
                        .show();
                }
            }
            Err(e) => ui.set_message(e.into()),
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
    fn empty_profile_respects_soft_disable_and_preserves_the_new_user_default() {
        for observed in [Some((false, false)), None] {
            let form = AutoForm::new(observed, (true, false), true, || Ok(true));
            assert_eq!(form.initial, (false, false));
            assert_eq!(form.request(form.initial), None);
            assert_eq!(form.request((true, false)), Some((true, false)));

            let new_user = AutoForm::new(observed, (true, false), true, || Ok(false));
            assert_eq!(new_user.initial, (true, false));
            assert_eq!(new_user.request(new_user.initial), Some((true, false)));
        }
    }

    #[test]
    fn inventory_switch_updates_general_without_discarding_unsaved_choices() {
        let normal = (true, false);
        let admin = (true, true);
        let off = (false, false);
        let mut form = AutoForm::new(Some(normal), normal, false, || unreachable!());
        assert_eq!(form.inventory_toggled(normal, false), off);
        assert_eq!(form.observed, Some(off));
        assert_eq!(form.request(off), None);
        assert_eq!(form.inventory_toggled(admin, true), admin);
        assert_eq!(form.observed, Some(normal));
        assert_eq!(form.request(admin), Some(admin));

        let mut elevated = AutoForm::new(Some(admin), admin, false, || unreachable!());
        assert_eq!(elevated.inventory_toggled(admin, false), admin);
        assert_eq!(elevated.request(admin), None);

        let mut unknown = AutoForm::new(None, normal, false, || unreachable!());
        assert_eq!(unknown.inventory_toggled(normal, false), off);
        assert_eq!(unknown.observed, None);
        assert_eq!(unknown.request(off), None);
    }

    #[test]
    fn scheduler_outage_keeps_saved_lists_and_omits_unverified_autostart_fields() {
        let changes = json!({"a_list":[{"display_name":"One"}],"countdown_seconds":71});
        let mut writes = Vec::new();
        let warning = persist_settings(
            changes.clone(),
            Some((true, true)),
            Some((false, false)),
            |patch| {
                writes.push(patch.clone());
                Ok(())
            },
            |_, _| Err("不可用".into()),
            || Err("无法查询".into()),
        )
        .unwrap();
        assert!(warning.unwrap().contains("无法查询"));
        assert_eq!(writes, [changes]);
    }

    #[test]
    fn partial_autostart_change_persists_the_observed_state() {
        let mut writes = Vec::new();
        let warning = persist_settings(
            json!({}),
            None,
            Some((true, true)),
            |patch| {
                writes.push(patch.clone());
                Ok(())
            },
            |_, _| Err("授权取消".into()),
            || Ok((true, false)),
        )
        .unwrap();
        assert_eq!(warning.as_deref(), Some("授权取消"));
        assert_eq!(
            writes,
            [
                json!({}),
                json!({"autostart_enabled":true,"autostart_admin":false})
            ]
        );
    }

    #[test]
    fn write_failure_preserves_system_autostart_and_unchanged_unknown_state_is_not_overwritten() {
        let failed = persist_settings(
            json!({}),
            Some((true, false)),
            Some((true, true)),
            |_| Err("文件被锁定".into()),
            |_, _| panic!("不应修改系统"),
            || panic!("不应查询系统"),
        );
        assert!(failed.unwrap_err().contains("文件被锁定"));
        persist_settings(
            json!({}),
            None,
            None,
            |patch| {
                assert_eq!(*patch, json!({}));
                Ok(())
            },
            |_, _| panic!("不应修改系统"),
            || panic!("不应查询系统"),
        )
        .unwrap();
    }

    #[test]
    fn slow_validation_runs_only_one_queued_replacement() {
        let (started, seen) = mpsc::channel();
        let (release, wait) = mpsc::channel();
        let worker = LatestWorker::new("path-test", move |n: u32| {
            started.send(n).unwrap();
            if n == 1 {
                wait.recv_timeout(Duration::from_secs(10)).unwrap();
            }
        })
        .unwrap();
        worker.submit(1);
        assert_eq!(seen.recv_timeout(Duration::from_secs(10)).unwrap(), 1);
        for n in 2..=100 {
            worker.submit(n);
        }
        release.send(()).unwrap();
        assert_eq!(seen.recv_timeout(Duration::from_secs(10)).unwrap(), 100);
        drop(worker);
        assert_eq!(
            seen.recv_timeout(Duration::from_secs(10)),
            Err(mpsc::RecvTimeoutError::Disconnected)
        );
    }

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
