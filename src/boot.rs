use crate::{AppRow, MainWindow, config, launch, process, settings};
use serde_json::Value;
use slint::{CloseRequestResponse, ComponentHandle, ModelRc, Timer, TimerMode, VecModel};
use std::{
    cell::RefCell,
    collections::HashMap,
    rc::Rc,
    sync::mpsc::{self, Receiver},
    thread,
    time::{Duration, Instant},
};

struct Item {
    data: Value,
    chosen: bool,
    admin: bool,
    touched: bool,
    count: usize,
    fresh_until: Option<Instant>,
}

impl Item {
    fn new(data: Value, start: bool) -> Self {
        Self {
            chosen: data["default_checked"] == true,
            admin: data["default_admin"] == true,
            count: usize::from(start && launch::exists(text(&data, "exe_path"))),
            data,
            touched: false,
            fresh_until: None,
        }
    }
    fn selected(&self) -> bool {
        self.chosen && self.count > 0
    }
    fn row(&self, start: bool) -> AppRow {
        let detail = if start {
            text(&self.data, "exe_path").into()
        } else {
            names(&self.data).join("、")
        };
        let note = match (start, self.count) {
            (true, 0) => "找不到程序".into(),
            (false, 0) => "未运行".into(),
            (false, n) if self.fresh_until.is_some() => format!("刚检测到 · {n} 个进程"),
            (false, n) => format!("{n} 个进程"),
            _ => String::new(),
        };
        AppRow {
            name: text(&self.data, "display_name").into(),
            detail: detail.into(),
            note: note.into(),
            active: self.count > 0,
            chosen: self.chosen,
            admin: self.admin,
            problem: false,
        }
    }
}

fn text<'a>(v: &'a Value, k: &str) -> &'a str {
    v[k].as_str().unwrap_or("")
}
fn names(v: &Value) -> Vec<String> {
    v["process_names"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
        .map(String::from)
        .collect()
}
fn model(rows: Vec<AppRow>) -> ModelRc<AppRow> {
    Rc::new(VecModel::from(rows)).into()
}

struct Report {
    name: String,
    start: bool,
    result: Result<String, String>,
}
type Counts = HashMap<String, usize>;
type Job = (bool, Value, bool);
#[derive(PartialEq)]
enum Phase {
    Idle,
    Running,
    Results,
}

#[derive(Debug, PartialEq)]
enum Timeout {
    Wait,
    Execute,
    Exit,
}

struct State {
    cfg: Value,
    close: Vec<Item>,
    start: Vec<Item>,
    phase: Phase,
    paused: bool,
    seconds: u64,
    next_tick: Instant,
    next_scan: Instant,
    initial: bool,
    scan: Option<Receiver<Result<Counts, String>>>,
    work: Option<Receiver<Vec<Report>>>,
    notice: String,
    elevated: bool,
}

impl State {
    fn new(cfg: Value) -> Self {
        let items = |key: &str, start| {
            cfg[key]
                .as_array()
                .into_iter()
                .flatten()
                .cloned()
                .map(|v| Item::new(v, start))
                .collect()
        };
        let now = Instant::now();
        let mut s = Self {
            close: items("a_list", false),
            start: items("b_list", true),
            cfg,
            phase: Phase::Idle,
            paused: false,
            seconds: 0,
            next_tick: now,
            next_scan: now,
            initial: true,
            scan: None,
            work: None,
            notice: String::new(),
            elevated: unsafe { windows_sys::Win32::UI::Shell::IsUserAnAdmin() != 0 },
        };
        s.reset();
        s
    }
    fn reset(&mut self) {
        self.seconds = self.cfg["countdown_seconds"].as_u64().unwrap_or(60);
        self.next_tick = Instant::now() + Duration::from_secs(1);
    }
    fn begin_scan(&mut self) {
        if self.scan.is_some() || self.close.is_empty() {
            return;
        }
        self.next_scan = Instant::now() + Duration::from_secs(2);
        let (tx, rx) = mpsc::channel();
        self.scan = Some(rx);
        thread::spawn(move || {
            let result = process::list().map(|rows| {
                let mut counts = Counts::new();
                for (pid, name) in rows {
                    if pid != std::process::id() && pid > 4 {
                        *counts.entry(process::norm(&name)).or_default() += 1;
                    }
                }
                counts
            });
            let _ = tx.send(result);
        });
    }
    fn update_counts(&mut self, counts: &Counts, now: Instant) -> bool {
        let mut changed = false;
        for item in &mut self.close {
            let mut matches = names(&item.data)
                .iter()
                .map(|name| process::norm(name))
                .collect::<Vec<_>>();
            matches.sort();
            matches.dedup();
            let count = matches.iter().filter_map(|name| counts.get(name)).sum();
            if count != item.count {
                if count == 0 {
                    item.fresh_until = None;
                } else if item.count == 0 && !self.initial && item.chosen && !item.touched {
                    item.fresh_until = Some(now + Duration::from_secs(4));
                }
                item.count = count;
                changed = true;
            }
        }
        self.initial = false;
        changed
    }
    fn render(&self, win: &MainWindow) {
        let n = self.close.iter().filter(|i| i.selected()).count();
        let m = self.start.iter().filter(|i| i.selected()).count();
        win.set_access(
            if self.elevated {
                "管理员权限"
            } else {
                "普通权限"
            }
            .into(),
        );
        win.set_close_rows(model(self.close.iter().map(|i| i.row(false)).collect()));
        win.set_start_rows(model(self.start.iter().map(|i| i.row(true)).collect()));
        win.set_close_sub(
            format!(
                "{} 个在运行",
                self.close.iter().filter(|i| i.count > 0).count()
            )
            .into(),
        );
        win.set_start_sub("按顺序依次启动".into());
        win.set_action(
            match (n, m) {
                (0, 0) => "未选择项目".into(),
                (0, _) => format!("启动 {m} 项"),
                (_, 0) => format!("关闭 {n} 项"),
                _ => format!("关闭 {n} 项，启动 {m} 项"),
            }
            .into(),
        );
        win.set_interactive(self.phase == Phase::Idle && !self.paused);
        win.set_can_run(n + m > 0);
        win.set_finished(false);
        let admins = self
            .start
            .iter()
            .filter(|i| i.admin && i.selected())
            .count();
        win.set_notice(
            if !self.notice.is_empty() {
                self.notice.clone()
            } else if !self.elevated && admins > 0 {
                format!("{admins} 个管理员程序会各弹一次 UAC 确认")
            } else {
                String::new()
            }
            .into(),
        );
        self.clock(win);
    }
    fn clock(&self, win: &MainWindow) {
        if self.phase == Phase::Results {
            win.set_status(format!("{} 秒后退出", self.seconds).into());
            win.set_fraction(0.);
            return;
        }
        if self.cfg["countdown_enabled"] != true {
            win.set_status("倒计时已关闭".into());
            win.set_fraction(0.);
            return;
        }
        let action = if self.cfg["countdown_action"] == "execute" {
            "自动执行"
        } else {
            "自动取消"
        };
        win.set_status(format!("{} 秒后{action}", self.seconds).into());
        win.set_fraction(
            self.seconds as f32 / self.cfg["countdown_seconds"].as_u64().unwrap_or(60) as f32,
        );
    }
    fn jobs(&self) -> Vec<Job> {
        self.close
            .iter()
            .filter(|i| i.selected())
            .map(|i| (false, i.data.clone(), false))
            .chain(
                self.start
                    .iter()
                    .filter(|i| i.selected())
                    .map(|i| (true, i.data.clone(), i.admin)),
            )
            .collect()
    }
    fn execute(&mut self, win: &MainWindow) {
        if self.phase != Phase::Idle || self.paused {
            return;
        }
        let jobs = self.jobs();
        if jobs.is_empty() {
            return;
        }
        self.phase = Phase::Running;
        self.scan = None;
        win.set_interactive(false);
        win.set_action("正在执行…".into());
        win.set_status("".into());
        win.set_notice("".into());
        win.set_fraction(0.);
        let (tx, rx) = mpsc::channel();
        self.work = Some(rx);
        thread::spawn(move || {
            let mut reports = Vec::with_capacity(jobs.len());
            for (start, item, admin) in jobs {
                let result = if start {
                    launch::start(
                        text(&item, "exe_path"),
                        text(&item, "args"),
                        text(&item, "working_dir"),
                        admin,
                    )
                } else {
                    process::close(&names(&item))
                };
                let name = text(&item, "display_name").to_owned();
                config::log(&format!(
                    "{name}：{}",
                    result.as_ref().unwrap_or_else(|s| s)
                ));
                reports.push(Report {
                    name,
                    start,
                    result,
                });
            }
            let _ = tx.send(reports);
        });
    }
    fn results(&mut self, win: &MainWindow, reports: Vec<Report>) {
        let issues = reports.iter().filter(|r| r.result.is_err()).count();
        let mut close = Vec::new();
        let mut start = Vec::new();
        let stuck = reports.iter().any(|r| !r.start && r.result.is_err());
        for report in reports {
            let problem = report.result.is_err();
            let row = AppRow {
                name: report.name.into(),
                detail: report.result.unwrap_or_else(|e| e).into(),
                active: true,
                problem,
                ..Default::default()
            };
            if report.start {
                start.push(row)
            } else {
                close.push(row)
            }
        }
        win.set_close_sub(format!("{} 项", close.len()).into());
        win.set_start_sub(format!("{} 项", start.len()).into());
        win.set_close_rows(model(close));
        win.set_start_rows(model(start));
        win.set_outcome(if issues == 0 {
            "全部完成".into()
        } else {
            format!("完成，有 {issues} 项需要留意").into()
        });
        win.set_notice(
            if stuck && !self.elevated {
                "有关闭项执行失败，可在设置中查看管理员模式自启选项。"
            } else {
                ""
            }
            .into(),
        );
        win.set_finished(true);
        win.set_interactive(false);
        self.phase = Phase::Results;
        self.seconds = if issues == 0 { 3 } else { 8 };
        self.next_tick = Instant::now() + Duration::from_secs(1);
        self.clock(win);
    }
    fn poll(&mut self, win: &MainWindow) {
        if self.paused {
            return;
        }
        let now = Instant::now();
        if self.phase == Phase::Running {
            if let Some(rx) = &self.work {
                match rx.try_recv() {
                    Ok(rows) => {
                        self.work = None;
                        self.results(win, rows);
                    }
                    Err(mpsc::TryRecvError::Disconnected) => {
                        self.work = None;
                        self.results(
                            win,
                            vec![Report {
                                name: "执行任务".into(),
                                start: false,
                                result: Err("后台任务意外退出".into()),
                            }],
                        );
                    }
                    _ => (),
                }
            }
            return;
        }
        if self.phase == Phase::Idle {
            let mut changed = false;
            for item in &mut self.close {
                if item.fresh_until.is_some_and(|t| t <= now) {
                    item.fresh_until = None;
                    changed = true;
                }
            }
            if let Some(result) = self.scan.as_ref().and_then(|rx| match rx.try_recv() {
                Ok(r) => Some(r),
                Err(mpsc::TryRecvError::Disconnected) => Some(Err("扫描任务意外退出".into())),
                _ => None,
            }) {
                self.scan = None;
                match result {
                    Ok(counts) => {
                        changed |= self.update_counts(&counts, now);
                        changed |= !self.notice.is_empty();
                        self.notice.clear();
                    }
                    Err(e) => {
                        self.notice = format!("进程扫描失败：{e}");
                        changed = true;
                    }
                }
            }
            if changed {
                self.render(win);
            }
            if now >= self.next_scan {
                self.begin_scan();
            }
        }
        if now >= self.next_tick {
            let timeout = self.tick(now);
            self.clock(win);
            match timeout {
                Timeout::Wait => (),
                Timeout::Execute => self.execute(win),
                Timeout::Exit => exit_window(win),
            }
        }
    }

    fn tick(&mut self, now: Instant) -> Timeout {
        self.next_tick = now + Duration::from_secs(1);
        if self.paused
            || self.phase == Phase::Running
            || (self.phase == Phase::Idle && self.cfg["countdown_enabled"] != true)
        {
            return Timeout::Wait;
        }
        self.seconds = self.seconds.saturating_sub(1);
        if self.seconds > 0 {
            Timeout::Wait
        } else if self.phase == Phase::Idle
            && self.cfg["countdown_action"] == "execute"
            && (self.close.iter().any(Item::selected) || self.start.iter().any(Item::selected))
        {
            Timeout::Execute
        } else {
            Timeout::Exit
        }
    }
}

fn exit_window(win: &MainWindow) {
    let size = win.window().size().to_logical(win.window().scale_factor());
    if let Err(error) = config::set_size(
        "main_dialog",
        size.width.round() as u32,
        size.height.round() as u32,
    ) {
        config::log(&error);
    }
    let _ = slint::quit_event_loop();
}

pub fn run(cfg: Value) -> Result<(), String> {
    let win = MainWindow::new().map_err(|e| e.to_string())?;
    if let Some((w, h)) = config::size(&cfg, "main_dialog") {
        win.window()
            .set_size(slint::LogicalSize::new(w as f32, h as f32));
    }
    let state = Rc::new(RefCell::new(State::new(cfg)));
    state.borrow().render(&win);
    macro_rules! bind {
        ($callback:ident, |$s:ident,$w:ident $(,$arg:ident)*| $body:block) => {{
            let s=state.clone(); let weak=win.as_weak();
            win.$callback(move |$($arg),*| { if let Some($w)=weak.upgrade() {let mut $s=s.borrow_mut(); $body} });
        }};
    }
    bind!(on_select_close, |s, w, i, on| {
        if let Some(item) = s.close.get_mut(i as usize) {
            item.chosen = on;
            item.touched = true;
            item.fresh_until = None;
        }
        s.reset();
        s.render(&w);
    });
    bind!(on_select_start, |s, w, i, on| {
        if let Some(item) = s.start.get_mut(i as usize) {
            item.chosen = on;
        }
        s.reset();
        s.render(&w);
    });
    bind!(on_toggle_admin, |s, w, i, on| {
        if let Some(item) = s.start.get_mut(i as usize) {
            item.admin = on;
        }
        s.reset();
        s.render(&w);
    });
    bind!(on_refresh, |s, _w| {
        s.begin_scan();
    });
    bind!(on_execute, |s, w| {
        s.execute(&w);
    });
    {
        let weak = win.as_weak();
        win.on_cancel(move || {
            if let Some(w) = weak.upgrade() {
                exit_window(&w);
            }
        });
    }
    {
        let weak = win.as_weak();
        let s = state.clone();
        win.window().on_close_requested(move || {
            if s.borrow().phase != Phase::Running
                && !s.borrow().paused
                && let Some(w) = weak.upgrade()
            {
                exit_window(&w);
            }
            CloseRequestResponse::KeepWindowShown
        });
    }
    {
        let weak = win.as_weak();
        let s = state.clone();
        win.on_settings(move || {
            if s.borrow().paused || s.borrow().phase == Phase::Running {
                return;
            }
            s.borrow_mut().paused = true;
            let weak2 = weak.clone();
            let s2 = s.clone();
            let result = settings::open(move |saved| {
                if let Some(w) = weak2.upgrade() {
                    let mut st = s2.borrow_mut();
                    if st.phase == Phase::Idle {
                        if saved {
                            match config::load() {
                                Ok(cfg) => *st = State::new(cfg),
                                Err(e) => {
                                    st.notice = e;
                                }
                            }
                        }
                        st.reset();
                    } else {
                        st.seconds = 8;
                        st.next_tick = Instant::now() + Duration::from_secs(1);
                    }
                    st.paused = false;
                    if st.phase == Phase::Idle {
                        st.render(&w);
                    } else {
                        st.clock(&w);
                    }
                    let _ = w.show();
                }
            });
            if let Some(w) = weak.upgrade() {
                match result {
                    Ok(()) => {
                        let _ = w.hide();
                    }
                    Err(e) => {
                        s.borrow_mut().paused = false;
                        config::log(&e);
                        rfd::MessageDialog::new()
                            .set_title("设置")
                            .set_description(e)
                            .show();
                    }
                }
            }
        });
    }
    let timer = Timer::default();
    let weak = win.as_weak();
    timer.start(TimerMode::Repeated, Duration::from_millis(125), move || {
        if let Some(w) = weak.upgrade() {
            state.borrow_mut().poll(&w);
        }
    });
    win.show().map_err(|e| e.to_string())?;
    crate::center_window(win.window());
    // Settings temporarily takes the place of the main window. Only explicit
    // cancel, timeout or close actions should end the application event loop.
    slint::run_event_loop_until_quit().map_err(|e| e.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    use slint::Model;

    #[test]
    fn countdown_requires_a_selection_and_pauses_during_settings_and_execution() {
        let mut state = State::new(
            json!({"countdown_enabled":true,"countdown_action":"execute",
            "countdown_seconds":71,"a_list":[{"process_names":["fixture"],"default_checked":true}]}),
        );
        let now = Instant::now();
        state.seconds = 1;
        state.paused = true;
        assert_eq!(state.tick(now), Timeout::Wait);
        assert_eq!(state.seconds, 1);
        state.paused = false;
        assert_eq!(state.tick(now), Timeout::Exit);
        state.close[0].count = 1;
        assert_eq!(state.tick(now), Timeout::Execute);
        state.phase = Phase::Running;
        assert_eq!(state.tick(now), Timeout::Wait);
        state.phase = Phase::Idle;
        state.cfg["countdown_action"] = json!("cancel");
        assert_eq!(state.tick(now), Timeout::Exit);
        state.reset();
        assert_eq!(state.seconds, 71);
        state.cfg["countdown_enabled"] = json!(false);
        assert_eq!(state.tick(now), Timeout::Wait);
        assert_eq!(state.seconds, 71);
        state.phase = Phase::Results;
        state.seconds = 1;
        assert_eq!(state.tick(now), Timeout::Exit);
    }

    #[test]
    fn window_shows_actual_selection_and_per_item_execution_results() {
        use slint::platform::{
            Platform, WindowAdapter,
            software_renderer::{MinimalSoftwareWindow, RepaintBufferType},
        };
        struct TestPlatform;
        impl Platform for TestPlatform {
            fn create_window_adapter(&self) -> Result<Rc<dyn WindowAdapter>, slint::PlatformError> {
                Ok(MinimalSoftwareWindow::new(RepaintBufferType::NewBuffer))
            }
        }
        slint::platform::set_platform(Box::new(TestPlatform)).unwrap();
        let win = MainWindow::new().unwrap();
        let mut state = State::new(json!({"countdown_enabled":false,"a_list":[
            {"display_name":"示例","process_names":["fixture"],"default_checked":true}],
            "b_list":[{"exe_path":"missing-shutstart-test.exe","default_checked":true}]}));
        state.render(&win);
        assert!(!win.get_can_run());
        assert!(!win.get_start_rows().row_data(0).unwrap().active);
        state.update_counts(&Counts::from([("fixture".into(), 1)]), Instant::now());
        state.render(&win);
        assert!(win.get_can_run());
        assert_eq!(win.get_action().as_str(), "关闭 1 项");
        state.results(
            &win,
            vec![Report {
                name: "示例".into(),
                start: false,
                result: Ok("已退出".into()),
            }],
        );
        assert!(win.get_finished());
        assert_eq!(state.seconds, 3);
        assert!(!win.get_close_rows().row_data(0).unwrap().problem);
        state.results(
            &win,
            vec![Report {
                name: "另一个程序".into(),
                start: true,
                result: Err("文件不存在".into()),
            }],
        );
        assert_eq!(state.seconds, 8);
        assert_eq!(
            win.get_start_rows().row_data(0).unwrap().detail.as_str(),
            "文件不存在"
        );
        assert!(win.get_start_rows().row_data(0).unwrap().problem);
    }
    #[test]
    fn refresh_preserves_user_selection_and_duplicate_name_aliases() {
        let cfg = json!({"a_list":[{"display_name":"示例","process_names":["Demo","DEMO.EXE"],"default_checked":true},
            {"display_name":"另一个配置","process_names":["demo"],"default_checked":false}]});
        let mut state = State::new(cfg);
        state.update_counts(&Counts::from([("demo".into(), 2)]), Instant::now());
        assert_eq!(state.close[0].count, 2);
        assert_eq!(state.jobs().len(), 1);
        state.close[0].chosen = false;
        state.close[0].touched = true;
        state.update_counts(&Counts::new(), Instant::now());
        state.update_counts(&Counts::from([("demo".into(), 1)]), Instant::now());
        assert!(state.jobs().is_empty());
    }
}
