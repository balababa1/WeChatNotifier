//! `config.ini` 读写。字段与 Python 版完全一致，旧值语义保留。

use crate::consts::{DEFAULT_DELAY, LEGACY_DELAY, TOTAL_TIMEOUT};
use std::path::Path;

#[derive(Debug, Clone)]
pub struct Config {
    /// `[weixin] path`
    pub weixin: String,
    /// `[login] delay`（秒）
    pub delay: i32,
    /// `[login] timeout`（秒）
    pub timeout: f64,
}

impl Default for Config {
    fn default() -> Self {
        Config {
            weixin: String::new(),
            delay: DEFAULT_DELAY,
            timeout: TOTAL_TIMEOUT,
        }
    }
}

fn key_lower(s: &str) -> String {
    s.trim().to_ascii_lowercase()
}

/// 轻量 INI 解析：只关心 `[weixin]`、`[login]` 两段的三个键，其余行进其它段留存。
pub fn read_config(path: &Path) -> Config {
    let mut cfg = Config::default();
    let Ok(text) = std::fs::read_to_string(path) else {
        return cfg;
    };
    let mut section = String::new();
    for raw in text.lines() {
        let line = raw.trim();
        if line.is_empty() || line.starts_with(';') || line.starts_with('#') {
            continue;
        }
        if line.starts_with('[') && line.contains(']') {
            let end = line.find(']').unwrap_or(line.len());
            section = key_lower(&line[1..end]);
            continue;
        }
        let Some(eq) = line.find('=') else { continue };
        let k = key_lower(&line[..eq]);
        let v = line[eq + 1..].trim().to_string();
        match (section.as_str(), k.as_str()) {
            ("weixin", "path") => cfg.weixin = v,
            ("login", "delay") => {
                if let Ok(d) = v.parse::<i32>() {
                    // 旧版写死在配置里的 20 秒是历史默认值，读到时回退新默认。
                    cfg.delay = if d == LEGACY_DELAY { DEFAULT_DELAY } else { d };
                }
            }
            ("login", "timeout") => {
                if let Ok(t) = v.parse::<f64>() {
                    if t > 0.0 {
                        cfg.timeout = t;
                    }
                }
            }
            _ => {}
        }
    }
    cfg
}

/// 与 Python `write_config(weixin_path, delay, timeout)` 相同的固定模板覆盖写入。
pub fn write_config(path: &Path, cfg: &Config) -> bool {
    let timeout = if cfg.timeout > 0.0 { cfg.timeout } else { TOTAL_TIMEOUT } as i64;
    // Python Windows 文本模式把 \n 落成 \r\n；这里直接写 CRLF 字节，效果一致。
    let body = format!(
        "; 微信自动登录配置（由部署程序自动生成，可手动修改）\r\n\
[weixin]\r\n\
; 微信主程序路径，留空则每次启动时自动探测\r\n\
path = {weixin}\r\n\
\r\n\
[login]\r\n\
; 开机后拉起微信前的等待秒数\r\n\
delay = {delay}\r\n\
; 单次运行最长等待秒数\r\n\
timeout = {timeout}\r\n",
        weixin = cfg.weixin,
        delay = cfg.delay,
        timeout = timeout,
    );
    if let Some(parent) = path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    std::fs::write(path, body.as_bytes()).is_ok()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn legacy_delay_falls_back() {
        let dir = std::env::temp_dir().join("wc_login_ini_test1");
        let _ = std::fs::create_dir_all(&dir);
        let p = dir.join("config.ini");
        std::fs::write(&p, "[weixin]\r\npath=C:\\Weixin\\Weixin.exe\r\n[login]\r\ndelay=20\r\ntimeout=150\r\n").unwrap();
        let cfg = read_config(&p);
        assert_eq!(cfg.delay, DEFAULT_DELAY);
        assert_eq!(cfg.weixin, r"C:\Weixin\Weixin.exe");
        assert!((cfg.timeout - 150.0).abs() < 1e-9);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn write_matches_python_template() {
        let dir = std::env::temp_dir().join(format!("wc_login_ini_test2_{}", std::process::id()));
        let _ = std::fs::create_dir_all(&dir);
        let p = dir.join("config.ini");
        let cfg = Config {
            weixin: "D:\\a.exe".into(),
            delay: 12,
            timeout: 90.0,
        };
        assert!(write_config(&p, &cfg));
        let back = read_config(&p);
        assert_eq!(back.delay, 12);
        assert_eq!(back.weixin, "D:\\a.exe");
        assert!((back.timeout - 90.0).abs() < 1e-9);
        let text = std::fs::read_to_string(&p).unwrap();
        assert!(text.contains("path = D:\\a.exe\r\n"));
        assert!(text.contains("delay = 12\r\n"));
        assert!(text.contains("timeout = 90\r\n"));
        let _ = std::fs::remove_dir_all(&dir);
    }
}
