//! 路径解析：程序目录、data 目录。
//!
//! 规则来自交接文档第 0 节：一切落盘都在新工程目录，不写系统其他位置。

use std::path::{Path, PathBuf};

/// 当前可执行文件所在目录；取不到时退回当前工作目录。
pub fn app_dir() -> PathBuf {
    std::env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(Path::to_path_buf))
        .or_else(|| std::env::current_dir().ok())
        .unwrap_or_else(|| PathBuf::from("."))
}

/// 数据目录：`<app_dir>\data`。
pub fn data_dir() -> PathBuf {
    app_dir().join("data")
}

/// 行情目录解析：优先 `<app_dir>\data`，其次 `<cwd>\data`。
pub fn resolve_data_dir() -> PathBuf {
    let primary = data_dir();
    if primary.is_dir() {
        return primary;
    }
    let alt = std::env::current_dir().unwrap_or_default().join("data");
    if alt.is_dir() {
        return alt;
    }
    primary
}

pub fn ensure_dir(path: &Path) -> std::io::Result<()> {
    if !path.is_dir() {
        std::fs::create_dir_all(path)?;
    }
    Ok(())
}
