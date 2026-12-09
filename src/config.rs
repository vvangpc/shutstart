use serde_json::{Value, json};
use std::{
    collections::HashSet,
    fs,
    io::{self, Write},
    path::{Path, PathBuf},
    sync::Mutex,
};
use uuid::Uuid;

static CONFIG_IO: Mutex<()> = Mutex::new(());
static LOG_IO: Mutex<()> = Mutex::new(());
const CONFIG_VERSION: i64 = 5;

pub fn dir() -> Result<PathBuf, String> {
    let root = std::env::var_os("APPDATA")
        .map(PathBuf::from)
        .or_else(|| {
            std::env::var_os("USERPROFILE").map(|p| PathBuf::from(p).join("AppData/Roaming"))
        })
        .ok_or("找不到当前用户的配置目录")?;
    let path = root.join("ShutStart");
    fs::create_dir_all(&path).map_err(|e| e.to_string())?;
    Ok(path)
}

pub fn log(message: &str) {
    let _guard = LOG_IO.lock().unwrap_or_else(|e| e.into_inner());
    let Ok(path) = dir().map(|p| p.join("shutstart.log")) else {
        return;
    };
    if fs::metadata(&path).is_ok_and(|m| m.len() > 1_000_000) {
        let _ = fs::rename(&path, path.with_extension("log.1"));
    }
    if let Ok(mut file) = fs::OpenOptions::new().append(true).create(true).open(path) {
        let now = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap_or_default()
            .as_secs();
        let _ = writeln!(file, "{now} {message}");
    }
}

pub fn new_id(prefix: &str) -> String {
    format!("{prefix}-{}", Uuid::new_v4().simple())
}

fn number(v: &Value) -> Option<i64> {
    v.as_i64()
        .or_else(|| v.as_str()?.trim().parse().ok())
        .or_else(|| v.as_f64().map(|f| f as i64))
}

fn migrate(mut cfg: Value) -> Value {
    let fields = cfg.as_object_mut().expect("configuration root checked");
    for (key, default) in [
        ("autostart_enabled", true),
        ("autostart_admin", false),
        ("countdown_enabled", true),
        ("show_service_startups", false),
    ] {
        let val = fields.entry(key).or_insert(json!(default));
        if !val.is_boolean() {
            *val = json!(false);
        }
    }
    cfg["version"] = json!(CONFIG_VERSION);
    if !matches!(cfg["theme"].as_str(), Some("claude" | "mac")) {
        cfg["theme"] = json!("claude");
    }
    if !cfg["window_state"].is_object() {
        cfg["window_state"] = json!({});
    }
    cfg["countdown_seconds"] = json!(
        number(&cfg["countdown_seconds"])
            .unwrap_or(60)
            .clamp(30, 600)
    );
    if !matches!(cfg["countdown_action"].as_str(), Some("cancel" | "execute")) {
        cfg["countdown_action"] = json!("cancel");
    }
    let mut seen = HashSet::new();
    for (key, prefix) in [("a_list", "a"), ("b_list", "b")] {
        if !cfg[key].is_array() {
            cfg[key] = json!([]);
        }
        let items = cfg[key].as_array_mut().unwrap();
        items.retain(Value::is_object);
        for item in items {
            if !item["id"]
                .as_str()
                .is_some_and(|id| !id.is_empty() && seen.insert(id.to_owned()))
            {
                let id = new_id(prefix);
                seen.insert(id.clone());
                item["id"] = json!(id);
            }
            if !item["display_name"].is_string() {
                item["display_name"] = json!("(未命名)");
            }
            item["default_checked"] =
                json!(item.get("default_checked").is_none() || item["default_checked"] == true);
            if prefix == "a" {
                let names = &item["process_names"];
                item["process_names"] = if let Some(name) = names.as_str() {
                    json!([name])
                } else {
                    json!(
                        names
                            .as_array()
                            .into_iter()
                            .flatten()
                            .filter_map(Value::as_str)
                            .collect::<Vec<_>>()
                    )
                };
            } else {
                item["default_admin"] = json!(item["default_admin"] == true);
                for field in ["exe_path", "working_dir", "args"] {
                    if !item[field].is_string() {
                        item[field] = json!("");
                    }
                }
            }
        }
    }
    cfg
}

fn save_to(path: &Path, cfg: &Value) -> io::Result<()> {
    let mut tmp = tempfile::Builder::new()
        .prefix("config.")
        .suffix(".json.tmp")
        .tempfile_in(path.parent().unwrap())?;
    serde_json::to_writer_pretty(&mut tmp, cfg)?;
    tmp.as_file().sync_all()?;
    tmp.persist(path)?;
    Ok(())
}

fn load_from(path: &Path) -> io::Result<Value> {
    match fs::read(path) {
        Ok(bytes) => {
            // Windows PowerShell and some text editors write UTF-8 with a BOM.
            let json = bytes.strip_prefix(b"\xef\xbb\xbf").unwrap_or(&bytes);
            if let Ok(cfg @ Value::Object(_)) = serde_json::from_slice(json) {
                if let Some(version) = number(&cfg["version"])
                    && version > CONFIG_VERSION
                {
                    return Err(io::Error::new(
                        io::ErrorKind::Unsupported,
                        format!("配置版本为 {version}，请使用支持该版本的 ShutStart 打开"),
                    ));
                }
                return Ok(migrate(cfg));
            }
            fs::rename(
                path,
                path.with_file_name(format!("config.corrupt-{}.json", Uuid::new_v4())),
            )?;
        }
        Err(e) if e.kind() == io::ErrorKind::NotFound => {}
        Err(e) => return Err(e),
    }
    let cfg = migrate(json!({}));
    save_to(path, &cfg)?;
    Ok(cfg)
}

fn access(edit: impl FnOnce(&mut Value) -> bool) -> Result<Value, String> {
    let _guard = CONFIG_IO.lock().unwrap_or_else(|e| e.into_inner());
    let path = dir()?.join("config.json");
    let describe = |e: io::Error| format!("无法访问 {}：{e}", path.display());
    let mut cfg = load_from(&path).map_err(describe)?;
    if edit(&mut cfg) {
        save_to(&path, &cfg).map_err(describe)?;
    }
    Ok(cfg)
}

pub fn load() -> Result<Value, String> {
    access(|_| false)
}

pub fn update(changes: &Value) -> Result<Value, String> {
    let fields = changes.as_object().ok_or("设置内容格式错误")?;
    access(|cfg| {
        cfg.as_object_mut().unwrap().extend(fields.clone());
        true
    })
}

pub fn set_size(name: &str, w: u32, h: u32) -> Result<(), String> {
    access(|cfg| {
        let size = json!([w, h]);
        if cfg["window_state"][name] == size {
            return false;
        }
        cfg["window_state"][name] = size;
        true
    })
    .map(|_| ())
}

pub fn size(cfg: &Value, name: &str) -> Option<(u32, u32)> {
    let values = cfg["window_state"][name].as_array()?;
    if values.len() != 2 {
        return None;
    }
    let (w, h) = (number(&values[0])?, number(&values[1])?);
    ((200..=8000).contains(&w) && (150..=6000).contains(&h)).then_some((w as u32, h as u32))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn windows_utf8_bom_does_not_reset_user_lists() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("config.json");
        let bytes = "\u{feff}{\"version\":4,\"a_list\":[{\"display_name\":\"编辑器\"}]}".as_bytes();
        fs::write(&path, bytes).unwrap();
        assert_eq!(
            load_from(&path).unwrap()["a_list"][0]["display_name"],
            "编辑器"
        );
        assert_eq!(fs::read(&path).unwrap(), bytes);
        assert_eq!(fs::read_dir(dir.path()).unwrap().count(), 1);
    }

    #[test]
    fn newer_configuration_is_neither_downgraded_nor_quarantined() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("config.json");
        let bytes = br#"{"version":6,"a_list":{"items":[1,2]}}"#;
        fs::write(&path, bytes).unwrap();
        assert_eq!(
            load_from(&path).unwrap_err().kind(),
            io::ErrorKind::Unsupported
        );
        assert_eq!(fs::read(&path).unwrap(), bytes);
        assert_eq!(fs::read_dir(dir.path()).unwrap().count(), 1);
    }
    #[test]
    fn all_released_schema_versions_round_trip_without_reordering_user_entries() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("config.json");
        for version in 1..=5 {
            let cfg = json!({"version":version, "autostart_enabled":false,
                "a_list":[{"id":"a-old","display_name":"示例","process_names":"Demo.exe"}],
                "b_list":[{"id":"b-second","display_name":"第二项","exe_path":"B.exe","default_admin":true},
                          {"id":"b-first","display_name":"第一项","exe_path":"A.exe","args":"--flag"}],
                "custom":{"keep":1}});
            save_to(&path, &cfg).unwrap();
            let current = load_from(&path).unwrap();
            assert_eq!(current["version"], 5);
            assert_eq!(current["a_list"][0]["process_names"], json!(["Demo.exe"]));
            assert_eq!(current["b_list"][0]["id"], "b-second");
            assert_eq!(current["b_list"][0]["default_admin"], true);
            assert_eq!(current["b_list"][1]["args"], "--flag");
            assert_eq!(current["autostart_enabled"], false);
            assert_eq!(current["custom"], json!({"keep":1}));
            save_to(&path, &current).unwrap();
            assert_eq!(load_from(&path).unwrap(), current);
        }
    }
    #[test]
    fn upgrades_legacy_lists_without_losing_extra_fields() {
        let cfg = migrate(json!({"a_list":[{"id":"same","process_names":"Foo"}],
            "b_list":[false,{"id":"same","custom":"keep"}], "countdown_seconds":"88","window_state":{"main_dialog":[900,540]}}));
        assert_eq!(cfg["version"], 5);
        assert_eq!(cfg["a_list"][0]["process_names"], json!(["Foo"]));
        assert_ne!(cfg["a_list"][0]["id"], cfg["b_list"][0]["id"]);
        assert_eq!(cfg["b_list"][0]["custom"], "keep");
        assert_eq!(cfg["countdown_seconds"], 88);
        assert_eq!(size(&cfg, "main_dialog"), Some((900, 540)));
    }
    #[test]
    fn corrupt_files_are_saved_before_replacement() {
        let dir = tempfile::tempdir().unwrap();
        let file = dir.path().join("config.json");
        for bad in ["broken", "[]"] {
            fs::write(&file, bad).unwrap();
            assert_eq!(load_from(&file).unwrap()["version"], 5);
        }
        assert_eq!(fs::read_dir(dir.path()).unwrap().count(), 3);
    }
    #[test]
    fn locked_file_is_preserved() {
        use std::os::windows::fs::OpenOptionsExt;
        let dir = tempfile::tempdir().unwrap();
        let file = dir.path().join("config.json");
        fs::write(&file, "original").unwrap();
        let lock = fs::OpenOptions::new()
            .read(true)
            .share_mode(0)
            .open(&file)
            .unwrap();
        assert!(load_from(&file).is_err());
        assert!(save_to(&file, &json!({})).is_err());
        drop(lock);
        assert_eq!(fs::read_to_string(&file).unwrap(), "original");
        assert_eq!(fs::read_dir(dir.path()).unwrap().count(), 1);
    }
}
