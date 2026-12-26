use anyhow::{bail, ensure, Context, Result};
use fs2::FileExt;
use serde::{Deserialize, Serialize};
use std::{
    collections::HashSet,
    fs::{self, File, OpenOptions},
    io::Write,
    path::{Path, PathBuf},
    sync::{Mutex, MutexGuard},
    thread,
    time::{Duration, Instant},
};
use toml_edit::{Array, DocumentMut, InlineTable, Item, Table, Value};

static WRITE_LOCK: Mutex<()> = Mutex::new(());

struct ConfigLock {
    // Close the file before allowing the next writer through the process mutex.
    _file: File,
    _process: MutexGuard<'static, ()>,
}

fn default_every_minutes() -> f64 {
    10.0
}
fn default_cast_s() -> f64 {
    6.0
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Keypress {
    pub key: String,
    #[serde(default = "default_every_minutes")]
    pub every_minutes: f64,
    #[serde(default = "default_cast_s")]
    pub cast_s: f64,
}

impl Default for Keypress {
    fn default() -> Self {
        Self {
            key: String::new(),
            every_minutes: default_every_minutes(),
            cast_s: default_cast_s(),
        }
    }
}

macro_rules! settings {
    ($name:ident { $($field:ident: $ty:ty = $default:expr),* $(,)? }) => {
        #[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
        #[serde(default)]
        pub struct $name { $(pub $field: $ty),* }
        impl Default for $name {
            fn default() -> Self { Self { $($field: $default),* } }
        }
    };
}

settings!(Game {
    cast_key: String = "1".into(),
    interact_key: String = "f".into(),
    session_minutes: u32 = 0,
    quit_key: String = String::new(),
    keypress: Vec<Keypress> = Vec::new(),
    window_title: String = String::new(),
    pause_hotkey: String = "f8".into(),
    stop_hotkey: String = "f9".into(),
});
settings!(Vision {
    icon_size_px: u32 = 0,
    icon_native_size: u32 = 0,
    icon_threshold: f32 = 0.75,
    match_width: u32 = 1920,
    search_left: f32 = 0.0,
    search_top: f32 = 0.0,
    search_right: f32 = 1.0,
    search_bottom: f32 = 1.0,
});
settings!(Audio {
    capture: String = "game".into(),
    device: String = String::new(),
    bite_threshold: f32 = 0.66,
    refractory_s: f64 = 3.0,
    fallback_to_device: bool = true,
});
settings!(Run {
    icon_timeout_s: f64 = 4.0,
    cast_timeout_s: f64 = 30.0,
    pause_min_s: f64 = 0.5,
    pause_max_s: f64 = 2.0,
    key_hold_ms: u32 = 60,
    tick_interval_s: f64 = 0.02,
    background: bool = false,
});
settings!(Behavior {
    break_every_min_minutes: f64 = 0.0,
    break_every_max_minutes: f64 = 0.0,
    break_min_minutes: f64 = 0.0,
    break_max_minutes: f64 = 0.0,
    key_hold_jitter_ms: u32 = 0,
    jump_chance: f64 = 0.0,
    jump_key: String = "space".into(),
});

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Config {
    pub game: Game,
    pub vision: Vision,
    pub audio: Audio,
    pub run: Run,
    pub behavior: Behavior,
}

pub fn normalize_key(key: &str) -> String {
    key.trim().to_ascii_lowercase()
}

pub fn key_code(key: &str) -> Option<u16> {
    let key = normalize_key(key);
    if key.len() == 1 {
        let b = key.as_bytes()[0];
        if b.is_ascii_alphanumeric() {
            return Some(b.to_ascii_uppercase() as u16);
        }
    }
    if let Some(n) = key.strip_prefix('f').and_then(|n| n.parse::<u16>().ok()) {
        if (1..=12).contains(&n) {
            return Some(0x6f + n);
        }
    }
    Some(match key.as_str() {
        "space" => 0x20,
        "enter" => 0x0d,
        "tab" => 0x09,
        "escape" => 0x1b,
        "-" => 0xbd,
        "=" => 0xbb,
        "[" => 0xdb,
        "]" => 0xdd,
        ";" => 0xba,
        "'" => 0xde,
        "," => 0xbc,
        "." => 0xbe,
        "/" => 0xbf,
        "`" => 0xc0,
        "\\" => 0xdc,
        _ => return None,
    })
}

fn migrate_legacy_lure(raw: &mut toml::Value) -> Result<()> {
    let Some(root) = raw.as_table_mut() else {
        return Ok(());
    };
    let legacy_cast_s = root
        .get("run")
        .and_then(toml::Value::as_table)
        .and_then(|run| run.get("lure_cast_s"))
        .cloned();
    let Some(game) = root.get_mut("game").and_then(toml::Value::as_table_mut) else {
        return Ok(());
    };
    let Some(lure_key_val) = game.get("lure_key").cloned() else {
        return Ok(());
    };
    let lure_key = lure_key_val
        .as_str()
        .context("game.lure_key 必须为字符串")?;
    if lure_key.trim().is_empty() {
        return Ok(());
    }
    let mut entry = toml::map::Map::new();
    entry.insert("key".into(), toml::Value::String(lure_key.into()));
    if let Some(minutes) = game.get("lure_minutes").cloned() {
        entry.insert("every_minutes".into(), minutes);
    }
    if let Some(cast_s) = legacy_cast_s {
        entry.insert("cast_s".into(), cast_s);
    }
    let mut entries = match game.get("keypress") {
        None => Vec::new(),
        Some(toml::Value::Array(items)) => items.clone(),
        Some(_) => bail!("game.keypress 必须是表格数组"),
    };
    entries.insert(0, toml::Value::Table(entry));
    game.insert("keypress".into(), toml::Value::Array(entries));
    Ok(())
}

impl Config {
    pub fn parse(text: &str) -> Result<Self> {
        let mut raw: toml::Value =
            toml::from_str(text).context("配置格式错误，请检查 UTF-8 TOML 文件")?;
        migrate_legacy_lure(&mut raw)?;
        let config: Self = raw.try_into().context("配置字段类型错误，请检查配置文件")?;
        config.validate()?;
        Ok(config)
    }

    pub fn validate(&self) -> Result<()> {
        fn finite(value: &toml::Value) -> bool {
            match value {
                toml::Value::Float(v) => v.is_finite(),
                toml::Value::Table(t) => t.values().all(finite),
                toml::Value::Array(items) => items.iter().all(finite),
                _ => true,
            }
        }
        ensure!(
            finite(&toml::Value::try_from(self)?),
            "配置数值必须有限，不能是 nan 或 inf"
        );
        let (g, v, a, r, b) = (
            &self.game,
            &self.vision,
            &self.audio,
            &self.run,
            &self.behavior,
        );
        ensure!(
            key_code(&g.cast_key).is_some(),
            "抛竿键不能为空，且必须是支持的单键"
        );
        ensure!(
            key_code(&g.interact_key).is_some(),
            "互动键不能为空，且必须是支持的单键"
        );
        ensure!(
            g.quit_key.trim().is_empty() || key_code(&g.quit_key).is_some(),
            "退出宏键必须是支持的单键或留空"
        );
        let hotkeys: Vec<_> = [&g.pause_hotkey, &g.stop_hotkey]
            .into_iter()
            .filter(|k| !k.trim().is_empty())
            .map(|k| key_code(k))
            .collect();
        ensure!(
            hotkeys.iter().all(|k| matches!(k, Some(0x70..=0x7b))),
            "快捷键仅支持 F1–F12 或留空"
        );
        ensure!(
            hotkeys.len() < 2 || hotkeys[0] != hotkeys[1],
            "暂停与停止快捷键不能相同"
        );
        for key in [&g.cast_key, &g.interact_key, &g.quit_key] {
            ensure!(
                key.trim().is_empty() || !hotkeys.contains(&key_code(key)),
                "快捷键不能与游戏操作键冲突"
            );
        }
        let mut seen_keypress = HashSet::new();
        for (index, kp) in g.keypress.iter().enumerate() {
            let row = index + 1;
            let code = key_code(&kp.key)
                .with_context(|| format!("定时按键第 {row} 行：必须是支持的非空单键"))?;
            let normalized = normalize_key(&kp.key);
            ensure!(
                seen_keypress.insert(normalized),
                "定时按键第 {row} 行：按键与前面的条目重复"
            );
            ensure!(
                !hotkeys.contains(&Some(code)),
                "定时按键第 {row} 行：不能与全局快捷键冲突"
            );
            ensure!(
                kp.every_minutes.is_finite() && kp.every_minutes > 0.0,
                "定时按键第 {row} 行：周期必须大于 0"
            );
            ensure!(
                kp.cast_s.is_finite() && kp.cast_s >= 0.0,
                "定时按键第 {row} 行：等待时间不能小于 0"
            );
        }
        ensure!(
            v.icon_threshold > 0.0 && v.icon_threshold <= 1.0,
            "图标阈值必须在 (0, 1] 内"
        );
        ensure!(
            v.match_width >= 320 && v.match_width <= 8192,
            "识别宽度必须在 320–8192 内"
        );
        ensure!(v.icon_size_px <= 512, "图标尺寸必须在 0–512 内");
        ensure!(
            0.0 <= v.search_left
                && v.search_left < v.search_right
                && v.search_right <= 1.0
                && 0.0 <= v.search_top
                && v.search_top < v.search_bottom
                && v.search_bottom <= 1.0,
            "水面范围必须在 0–1 内，且左上角在右下角之前"
        );
        ensure!(
            a.capture == "game" || a.capture == "device",
            "声音来源必须是 game 或 device"
        );
        ensure!(
            a.bite_threshold > 0.0 && a.bite_threshold <= 1.0,
            "水花阈值必须在 (0, 1] 内"
        );
        ensure!(a.refractory_s >= 0.0, "水花间隔不能小于 0");
        ensure!(r.icon_timeout_s > 0.0, "抛竿后等待齿轮出现的时间必须大于 0");
        ensure!(r.cast_timeout_s > 0.0, "无咬钩声音重抛时间必须大于 0");
        ensure!(
            r.pause_min_s >= 0.0 && r.pause_min_s <= r.pause_max_s,
            "抛竿间隔范围无效"
        );
        ensure!(
            (0.005..=0.2).contains(&r.tick_interval_s),
            "状态检查间隔必须在 0.005–0.2 秒内"
        );
        ensure!(
            (10..=500).contains(&r.key_hold_ms),
            "按键时长必须在 10–500 毫秒内"
        );
        for (lo, hi) in [
            (b.break_every_min_minutes, b.break_every_max_minutes),
            (b.break_min_minutes, b.break_max_minutes),
        ] {
            ensure!(lo >= 0.0 && lo <= hi, "可选行为的时间范围无效");
        }
        ensure!((0.0..=1.0).contains(&b.jump_chance), "可选行为概率无效");
        ensure!(
            b.key_hold_jitter_ms <= r.key_hold_ms - 10,
            "按键抖动必须保留至少 10 毫秒"
        );
        ensure!(key_code(&b.jump_key).is_some(), "跳跃键无效");
        if b.jump_chance > 0.0 {
            ensure!(
                !hotkeys.contains(&key_code(&b.jump_key)),
                "跳跃键不能与全局快捷键冲突"
            );
        }
        Ok(())
    }
}

fn keypress_array_item(entries: &[Keypress]) -> Item {
    let mut array = Array::new();
    for kp in entries {
        let mut table = InlineTable::new();
        table.insert("key", Value::from(normalize_key(&kp.key)));
        table.insert("every_minutes", Value::from(kp.every_minutes));
        table.insert("cast_s", Value::from(kp.cast_s));
        array.push(Value::InlineTable(table));
    }
    Item::Value(Value::Array(array))
}

#[derive(Clone, Debug)]
pub struct Store {
    pub path: PathBuf,
}

impl Store {
    pub fn new(path: PathBuf) -> Self {
        Self { path }
    }

    fn lock(&self) -> Result<ConfigLock> {
        // Local writers queue before starting the cross-process timeout. On Windows,
        // several fsync-heavy saves can otherwise starve another local writer for 5 s.
        let process = WRITE_LOCK.lock().unwrap_or_else(|error| error.into_inner());
        fs::create_dir_all(parent_directory(&self.path))?;
        let mut name = self.path.as_os_str().to_os_string();
        name.push(".lock");
        let file = OpenOptions::new()
            .read(true)
            .write(true)
            .create(true)
            .truncate(false)
            .open(name)?;
        let deadline = Instant::now() + Duration::from_secs(5);
        loop {
            match file.try_lock_exclusive() {
                Ok(()) => {
                    return Ok(ConfigLock {
                        _file: file,
                        _process: process,
                    })
                }
                // Windows lock contention uses ERROR_LOCK_VIOLATION rather than WouldBlock.
                Err(error)
                    if error.raw_os_error() == fs2::lock_contended_error().raw_os_error() =>
                {
                    if Instant::now() >= deadline {
                        bail!("配置文件被其他任务占用，请稍后重试");
                    }
                    thread::sleep(Duration::from_millis(20));
                }
                Err(error) => return Err(error.into()),
            }
        }
    }

    fn text(&self) -> Result<String> {
        if self.path.exists() {
            fs::read_to_string(&self.path)
                .with_context(|| format!("无法读取 UTF-8 配置 {}", self.path.display()))
        } else {
            Ok(crate::assets::DEFAULT_CONFIG.into())
        }
    }

    pub fn load(&self) -> Result<Config> {
        Config::parse(&self.text()?).with_context(|| format!("配置文件：{}", self.path.display()))
    }

    pub fn ensure(&self) -> Result<()> {
        let _lock = self.lock()?;
        if !self.path.exists() {
            atomic_write(&self.path, crate::assets::DEFAULT_CONFIG)?;
        }
        Ok(())
    }

    /// Read the latest file inside one process-wide/cross-process filesystem lock.
    /// Callers modify just their section, preserving newer calibration and unknown fields.
    pub fn update(&self, change: impl FnOnce(&mut Config)) -> Result<Config> {
        let _lock = self.lock()?;
        let text = self.text()?;
        let mut config = Config::parse(&text)?;
        let before = config.clone();
        let previous = toml::to_string(&config)?.parse::<DocumentMut>()?;
        change(&mut config);
        config.validate()?;
        let mut document = text.parse::<DocumentMut>()?;
        let replacement = toml::to_string(&config)?.parse::<DocumentMut>()?;
        for (section, item) in replacement.iter() {
            let table = item.as_table().context("配置区段必须为表格")?;
            for (key, new) in table.iter() {
                if section == "game" && key == "keypress" {
                    continue;
                }
                // Compare typed values so untouched fields retain their original quotes,
                // numeric formatting and comments, including omitted default fields.
                if previous[section][key].to_string() == new.to_string() {
                    continue;
                }
                let target = document
                    .entry(section)
                    .or_insert_with(|| Item::Table(Table::new()))
                    .as_table_like_mut()
                    .context("配置区段必须为表格")?;
                if let (Some(old), Some(new_value)) =
                    (target.get(key).and_then(Item::as_value), new.as_value())
                {
                    let mut changed = new_value.clone();
                    *changed.decor_mut() = old.decor().clone();
                    target.insert(key, Item::Value(changed));
                } else {
                    target.insert(key, new.clone());
                }
            }
        }
        let had_legacy_lure = document
            .get("game")
            .and_then(Item::as_table_like)
            .is_some_and(|t| t.contains_key("lure_key") || t.contains_key("lure_minutes"))
            || document
                .get("run")
                .and_then(Item::as_table_like)
                .is_some_and(|t| t.contains_key("lure_cast_s"));
        if config.game.keypress != before.game.keypress || had_legacy_lure {
            let target = document
                .entry("game")
                .or_insert_with(|| Item::Table(Table::new()))
                .as_table_like_mut()
                .context("配置区段必须为表格")?;
            target.remove("keypress");
            target.remove("lure_key");
            target.remove("lure_minutes");
            if !config.game.keypress.is_empty() {
                target.insert("keypress", keypress_array_item(&config.game.keypress));
            }
            if let Some(run_table) = document.get_mut("run").and_then(Item::as_table_like_mut) {
                run_table.remove("lure_cast_s");
            }
        }
        atomic_write(&self.path, &document.to_string())?;
        Ok(config)
    }

    pub fn recover(&self) -> Result<PathBuf> {
        let _lock = self.lock()?;
        let mut backup = self.path.with_extension("toml.bak");
        let mut index = 0;
        while backup.exists() {
            index += 1;
            backup = self.path.with_extension(format!("toml.bak.{index}"));
        }
        if self.path.exists() {
            fs::copy(&self.path, &backup)?;
        }
        atomic_write(&self.path, crate::assets::DEFAULT_CONFIG)?;
        Ok(backup)
    }
}

pub fn atomic_write(path: &Path, text: &str) -> Result<()> {
    let parent = parent_directory(path);
    fs::create_dir_all(parent)?;
    let mut file = tempfile::NamedTempFile::new_in(parent)?;
    file.write_all(text.as_bytes())?;
    file.as_file().sync_all()?;
    file.persist(path).map_err(|error| error.error)?;
    #[cfg(unix)]
    File::open(parent)?.sync_all()?;
    Ok(())
}

fn parent_directory(path: &Path) -> &Path {
    path.parent()
        .filter(|parent| !parent.as_os_str().is_empty())
        .unwrap_or_else(|| Path::new("."))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn defaults_match_python_template() {
        assert_eq!(
            Config::parse(crate::assets::DEFAULT_CONFIG).unwrap(),
            Config::default()
        );
    }

    #[test]
    fn rejects_invalid_keys_conflicts_nan_and_region() {
        for text in [
            "[game]\ncast_key=''",
            "[game]\npause_hotkey='1'",
            "[game]\ncast_key='F8'",
            "[audio]\nbite_threshold=nan",
            "[vision]\nsearch_left=0.8\nsearch_right=0.5",
            "[run]\nicon_timeout_s=0.0",
            "[behavior]\nbreak_min_minutes=100\nbreak_max_minutes=10",
            "[[game.keypress]]\nkey='ctrl'\n",
            "[[game.keypress]]\nkey='3'\nevery_minutes=0\n",
            "[[game.keypress]]\nkey='3'\ncast_s=-1\n",
            "[[game.keypress]]\nkey='3'\n[[game.keypress]]\nkey='3'\n",
            "[[game.keypress]]\nkey='f8'\n",
            "[[game.keypress]]\nkey='3'\nevery_minutes=nan\n",
        ] {
            assert!(Config::parse(text).is_err(), "{text}");
        }
    }

    #[test]
    fn migrates_legacy_lure_and_persists_timed_keypresses() {
        let directory = tempfile::tempdir().unwrap();
        let store = Store::new(directory.path().join("config.toml"));
        fs::write(
            &store.path,
            "[game]\nlure_key='3'\nlure_minutes=5\n[run]\nlure_cast_s=8\n[[game.keypress]]\nkey='4'\n",
        )
        .unwrap();
        let loaded = store.load().unwrap();
        assert_eq!(
            loaded.game.keypress,
            vec![
                Keypress {
                    key: "3".into(),
                    every_minutes: 5.0,
                    cast_s: 8.0,
                },
                Keypress {
                    key: "4".into(),
                    every_minutes: 10.0,
                    cast_s: 6.0,
                },
            ]
        );
        store
            .update(|c| {
                c.game.keypress.push(Keypress {
                    key: "5".into(),
                    every_minutes: 30.0,
                    cast_s: 11.0,
                });
            })
            .unwrap();
        let saved_text = fs::read_to_string(&store.path).unwrap();
        assert!(!saved_text.contains("lure_key"));
        assert!(!saved_text.contains("lure_cast_s"));
        assert_eq!(store.load().unwrap().game.keypress.len(), 3);
    }

    #[test]
    fn preserves_comments_unknown_fields_and_latest_calibration() {
        let directory = tempfile::tempdir().unwrap();
        let store = Store::new(directory.path().join("中文配置.toml"));
        fs::write(&store.path, "# 中文注释\n[game]\ncast_key='1' # 保留\ncustom=42\n[audio]\ndevice='扬声器'\n[custom]\nhello='你好'\n").unwrap();
        store.update(|c| c.vision.icon_size_px = 26).unwrap();
        let calibrated = fs::read_to_string(&store.path).unwrap();
        assert!(calibrated.contains("cast_key='1' # 保留"));
        assert!(calibrated.contains("device='扬声器'"));
        assert!(!calibrated.contains("[behavior]"));
        store.update(|c| c.game.cast_key = "2".into()).unwrap();
        let result = fs::read_to_string(&store.path).unwrap();
        assert!(result.contains("# 中文注释") && result.contains("# 保留"));
        assert!(result.contains("custom=42") && result.contains("hello='你好'"));
        assert_eq!(store.load().unwrap().vision.icon_size_px, 26);
        assert_eq!(store.load().unwrap().audio.device, "扬声器");
    }

    #[test]
    fn updates_inline_tables_without_losing_unknown_values() {
        let directory = tempfile::tempdir().unwrap();
        let store = Store::new(directory.path().join("config.toml"));
        fs::write(
            &store.path,
            "game = { cast_key = '1', custom = '保留' } # 行内表\n",
        )
        .unwrap();
        store.update(|c| c.game.session_minutes = 30).unwrap();
        let text = fs::read_to_string(&store.path).unwrap();
        assert!(text.contains("cast_key = '1'"));
        assert!(text.contains("custom = '保留'"));
        assert!(text.contains("# 行内表"));
        assert_eq!(store.load().unwrap().game.session_minutes, 30);
    }

    #[test]
    fn concurrent_updates_do_not_overwrite_other_sections() {
        let directory = tempfile::tempdir().unwrap();
        let store = Store::new(directory.path().join("config.toml"));
        store.ensure().unwrap();
        let threads: Vec<_> = (0..8)
            .map(|_| {
                let path = store.path.clone();
                thread::spawn(move || {
                    let store = Store::new(path);
                    for _ in 0..10 {
                        store.update(|c| c.game.session_minutes += 1).unwrap();
                    }
                })
            })
            .collect();
        for thread in threads {
            thread.join().unwrap();
        }
        assert_eq!(store.load().unwrap().game.session_minutes, 80);
    }

    #[test]
    fn bad_utf8_is_backed_up_and_failed_validation_keeps_file() {
        let directory = tempfile::tempdir().unwrap();
        let store = Store::new(directory.path().join("config.toml"));
        fs::write(&store.path, [0xff, 0xfe]).unwrap();
        assert!(store.load().is_err());
        let backup = store.recover().unwrap();
        assert_eq!(fs::read(backup).unwrap(), [0xff, 0xfe]);
        let original = fs::read(&store.path).unwrap();
        assert!(store.update(|c| c.audio.bite_threshold = -1.0).is_err());
        assert_eq!(fs::read(&store.path).unwrap(), original);
    }
}
