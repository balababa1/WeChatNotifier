//! 内嵌图标与提示音：缺失时释放到 data/，绝不覆盖用户已有文件。

#![allow(dead_code)]

use std::path::PathBuf;

use crate::app_paths;
use crate::sys;

const ICON_BYTES: &[u8] = include_bytes!(concat!(env!("CARGO_MANIFEST_DIR"), "/data/wechat_new.ico"));
const WAV_BYTES: &[u8] = include_bytes!(concat!(env!("CARGO_MANIFEST_DIR"), "/data/notify.wav"));

pub fn ensure_extracted() {
    let d = app_paths::data_dir();
    let _ = std::fs::create_dir_all(&d);
    let ico = d.join("wechat_new.ico");
    if !ico.is_file() {
        let _ = std::fs::write(&ico, ICON_BYTES);
    }
    let wav = d.join("notify.wav");
    if !wav.is_file() {
        let _ = std::fs::write(&wav, WAV_BYTES);
    }
}

pub fn resolve_icon() -> Option<PathBuf> {
    ensure_extracted();
    let mut out = Vec::new();
    for dir in [app_paths::data_dir(), app_paths::app_dir()] {
        for name in ["wechat_new.ico", "wechat.ico", "app.ico"] {
            out.push(dir.join(name));
        }
    }
    out.into_iter().find(|p| p.is_file())
}

pub fn play_rp_sound() {
    ensure_extracted();
    let p = app_paths::data_dir().join("notify.wav");
    sys::play_sound_file(&p);
}
