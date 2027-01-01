//! settings.json 读写。
//!
//! 字段与原 Python 版保持兼容：旧字段照旧读取，未知字段原样保留（不丢用户数据）。
//! 不沿用 data\settings.json 里的任何具体值，只保留结构与默认值。

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};
use serde_json::Value;

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct DbStorageCache {
    #[serde(default)]
    pub path: String,
    #[serde(default)]
    pub ts: f64,
    #[serde(default)]
    pub wal: f64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Settings {
    #[serde(default)]
    pub exit_requested: bool,
    #[serde(default)]
    pub panel_quit: bool,
    #[serde(default)]
    pub hint_shown: bool,
    #[serde(default = "default_theme")]
    pub theme: String,
    #[serde(default)]
    pub theme_custom: BTreeMap<String, Value>,
    #[serde(default)]
    pub wake_panel: bool,
    #[serde(default)]
    pub hide_tray: bool,
    #[serde(default = "default_duration")]
    pub duration_sec: u32,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub db_storage_cache: Option<DbStorageCache>,
    /// 未知字段（前向/后向兼容）。
    #[serde(flatten, default)]
    pub extra: BTreeMap<String, Value>,
}

fn default_theme() -> String {
    "dark".to_string()
}

fn default_duration() -> u32 {
    6
}

impl Default for Settings {
    fn default() -> Self {
        Self {
            exit_requested: false,
            panel_quit: false,
            hint_shown: false,
            theme: default_theme(),
            theme_custom: BTreeMap::new(),
            wake_panel: false,
            hide_tray: false,
            duration_sec: default_duration(),
            db_storage_cache: None,
            extra: BTreeMap::new(),
        }
    }
}

impl Settings {
    /// 从路径读取；文件不存在或损坏时返回默认值。
    pub fn load(path: &Path) -> Self {
        match std::fs::read(path) {
            Ok(bytes) => match serde_json::from_slice::<Settings>(&bytes) {
                Ok(s) => s,
                Err(e) => {
                    crate::log_warn!("settings.json 解析失败({}), 使用默认值: {}", path.display(), e);
                    Settings::default()
                }
            },
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => Settings::default(),
            Err(e) => {
                crate::log_warn!("settings.json 读取失败({}): {}", path.display(), e);
                Settings::default()
            }
        }
    }

    /// 原子写：先写 `.tmp` 再 rename，避免断电留下半截文件。
    pub fn save(&self, path: &Path) -> std::io::Result<()> {
        if let Some(parent) = path.parent() {
            crate::ensure_dir(parent)?;
        }
        let body = serde_json::to_vec_pretty(self)
            .map_err(|e| std::io::Error::new(std::io::ErrorKind::InvalidData, e))?;
        let tmp = tmp_path(path);
        std::fs::write(&tmp, &body)?;
        match std::fs::rename(&tmp, path) {
            Ok(()) => Ok(()),
            Err(_) => {
                // Windows 上 rename 到已存在文件在有占用时可能失败，退化为直接覆盖。
                std::fs::write(path, &body)?;
                let _ = std::fs::remove_file(&tmp);
                Ok(())
            }
        }
    }
}

fn tmp_path(path: &Path) -> PathBuf {
    let mut name = path.file_name().map(|s| s.to_os_string()).unwrap_or_default();
    name.push(".tmp");
    path.with_file_name(name)
}

/// data 目录下的默认 settings 路径。
pub fn default_settings_path() -> PathBuf {
    crate::paths::resolve_data_dir().join("settings.json")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn unknown_fields_survive_roundtrip() {
        let raw = r#"{"theme":"light","hide_tray":true,"duration_sec":8,"future_field":123}"#;
        let s: Settings = serde_json::from_str(raw).unwrap();
        assert_eq!(s.theme, "light");
        assert!(s.hide_tray);
        assert_eq!(s.duration_sec, 8);
        assert!(s.extra.contains_key("future_field"));
        let back = serde_json::to_string(&s).unwrap();
        assert!(back.contains("future_field"));
    }

    #[test]
    fn missing_fields_use_defaults() {
        let s: Settings = serde_json::from_str("{}").unwrap();
        assert_eq!(s.theme, "dark");
        assert_eq!(s.duration_sec, 6);
        assert!(!s.hide_tray);
    }
}
