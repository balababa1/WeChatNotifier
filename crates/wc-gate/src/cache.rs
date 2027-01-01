//! gate 候选缓存：按 DLL 身份（目录名 + 大小 + mtime）落盘，格式与 Python 版兼容。
//!
//! 对应 Python `GATE_CACHE_FILE` / `dll_identity` / `load_cache` / `save_cache`
//! （wx_uia_gate.py L82-113）。老版本 Python 写下的 gate_cache.json 可直接被读取，
//! 反之亦然——字段名与类型都没变：
//!
//! ```json
//! { "WeChat Files|268435456|1767000000": { "candidates": [184549376], "verified": 184549376 } }
//! ```
//!
//! `candidates` 为 `Some(vec![])` 表示"扫过了但没命中"，不能当成未扫重扫。

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::time::UNIX_EPOCH;

use serde::{Deserialize, Serialize};

/// 缓存文件在用户目录下的相对位置（与 Python 版一致）。
pub const CACHE_RELATIVE: &str = ".wechatauto/gate_cache.json";

/// 单个 DLL 版本的缓存条目。
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct VersionEntry {
    /// `None` = 没扫过；`Some(vec![])` = 扫过但无命中（负结果也要留住）。
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub candidates: Option<Vec<u32>>,
    /// 人工/运行时确认过可用的那个 RVA（放在候选队列最前面）。
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub verified: Option<u32>,
}

/// 整份缓存。键是 [`dll_identity`] 的产物。
pub type GateCache = BTreeMap<String, VersionEntry>;

/// 默认缓存路径：`%USERPROFILE%\.wechatauto\gate_cache.json`。
pub fn default_cache_path() -> PathBuf {
    std::env::var_os("USERPROFILE")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("."))
        .join(CACHE_RELATIVE)
}

/// DLL 身份串：`目录名|字节数|mtime(秒)`。
///
/// 微信升级会换目录名与 mtime，同时不同账号的 Weixin.dll 路径也不同，
/// 三个量一起足以区分版本。
pub fn dll_identity(dll_path: &Path) -> String {
    let dir_name = dll_path
        .parent()
        .and_then(|p| p.file_name())
        .map(|n| n.to_string_lossy().into_owned())
        .unwrap_or_else(|| {
            dll_path
                .parent()
                .map(|p| p.to_string_lossy().into_owned())
                .unwrap_or_default()
        });

    let (size, mtime) = match std::fs::metadata(dll_path) {
        Ok(md) => {
            let mtime = md
                .modified()
                .ok()
                .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
                .map(|d| d.as_secs())
                .unwrap_or(0);
            (md.len(), mtime)
        }
        Err(_) => (0, 0),
    };

    format!("{dir_name}|{size}|{mtime}")
}

/// 读缓存。文件不存在 / 解析失败一律返回空表（Python 版同样容忍坏文件）。
pub fn load(path: &Path) -> GateCache {
    let Ok(bytes) = std::fs::read(path) else {
        return GateCache::new();
    };
    serde_json::from_slice::<GateCache>(&bytes).unwrap_or_default()
}

/// 写缓存（先写临时文件再改名，避免半截 JSON 覆盖掉上一份可用缓存）。
pub fn save(cache: &GateCache, path: &Path) {
    if let Some(parent) = path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let Ok(text) = serde_json::to_vec_pretty(cache) else {
        return;
    };
    let tmp = path.with_extension("json.tmp");
    if std::fs::write(&tmp, &text).is_err() {
        return;
    }
    if std::fs::rename(&tmp, path).is_err() {
        let _ = std::fs::remove_file(&tmp);
    }
}

/// 取某 DLL 的条目（不存在返回默认空条目）。
pub fn entry<'a>(cache: &'a GateCache, identity: &str) -> Option<&'a VersionEntry> {
    cache.get(identity)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn identity_shape() {
        let id = dll_identity(Path::new("D:/nonexistent/dir/Weixin.dll"));
        assert_eq!(id.split('|').count(), 3);
        assert!(id.starts_with("dir|"));
    }

    #[test]
    fn roundtrip_keeps_negative_result() {
        let dir = std::env::temp_dir().join("wc_gate_cache_test");
        let _ = std::fs::create_dir_all(&dir);
        let path = dir.join("gate_cache.json");
        let mut cache = GateCache::new();
        cache.insert(
            "v|1|2".into(),
            VersionEntry {
                candidates: Some(Vec::new()),
                verified: None,
            },
        );
        save(&cache, &path);
        let back = load(&path);
        assert_eq!(back.get("v|1|2").and_then(|e| e.candidates.as_ref()).map(|v| v.len()), Some(0));
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn tolerates_bad_file() {
        let dir = std::env::temp_dir().join("wc_gate_cache_test2");
        let _ = std::fs::create_dir_all(&dir);
        let path = dir.join("bad.json");
        std::fs::write(&path, b"{not json").unwrap();
        assert!(load(&path).is_empty());
        let _ = std::fs::remove_file(&path);
    }
}
