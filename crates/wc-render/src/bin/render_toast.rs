//! 调试 CLI：渲染 toast（静态层 + 文字层），输出 PNG 与排版 meta JSON。
//!
//! 用法：
//! ```text
//! render-toast --out full.png [--bg-out bg.png] [--scale 1.0]
//!              [--tag 微信] [--title WeChatNotifier] [--body 文本]
//!              [--family "Microsoft YaHei"] [--base 17,21,30,241]
//!              [--fade 0] [--meta meta.json]
//! ```

use std::fs::File;
use std::io::Write;
use std::path::PathBuf;
use std::process::ExitCode;

use wc_render::paint::Fill;
use wc_render::text::TextRenderer;
use wc_render::toast::{render_bg, render_toast, text_layout_box, ToastOptions};
use wc_render::{theme, Rgba};

fn parse_rgba(s: &str) -> Option<Rgba> {
    let parts: Vec<&str> = s.split(',').collect();
    if parts.len() != 4 {
        return None;
    }
    let v: Vec<u8> = parts.iter().filter_map(|p| p.trim().parse::<u8>().ok()).collect();
    if v.len() != 4 {
        return None;
    }
    Some(Rgba::new(v[0], v[1], v[2], v[3]))
}

fn main() -> ExitCode {
    match run() {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("render-toast 失败：{e}");
            ExitCode::FAILURE
        }
    }
}

fn run() -> Result<(), Box<dyn std::error::Error>> {
    let argv: Vec<String> = std::env::args().skip(1).collect();
    let mut out: Option<PathBuf> = None;
    let mut bg_out: Option<PathBuf> = None;
    let mut meta: Option<PathBuf> = None;
    let mut opts = ToastOptions::default();

    let mut i = 0;
    while i < argv.len() {
        let key = argv[i].as_str();
        let val = argv.get(i + 1).cloned();
        match key {
            "--out" => out = val.map(PathBuf::from),
            "--bg-out" => bg_out = val.map(PathBuf::from),
            "--meta" => meta = val.map(PathBuf::from),
            "--scale" => {
                if let Some(v) = val.as_deref().and_then(|v| v.parse::<f32>().ok()) {
                    opts.scale = v;
                }
            }
            "--tag" => {
                if let Some(v) = val {
                    opts.tag = v;
                }
            }
            "--title" => {
                if let Some(v) = val {
                    opts.title = v;
                }
            }
            "--body" => {
                if let Some(v) = val {
                    opts.body = v;
                }
            }
            "--family" => {
                if let Some(v) = val {
                    opts.family = v;
                }
            }
            "--base" => {
                if let Some(c) = val.as_deref().and_then(parse_rgba) {
                    opts.fill = Fill::Solid(c);
                }
            }
            "--fade" => {
                if let Some(v) = val.as_deref().and_then(|v| v.parse::<u32>().ok()) {
                    opts.fade = v;
                }
            }
            other => {
                eprintln!("忽略未知参数：{other}");
            }
        }
        let takes_value = matches!(
            key,
            "--out"
                | "--bg-out"
                | "--meta"
                | "--scale"
                | "--tag"
                | "--title"
                | "--body"
                | "--family"
                | "--base"
                | "--fade"
        );
        i += if takes_value { 2 } else { 1 };
    }

    let Some(out) = out else {
        return Err("缺少 --out <full.png>".into());
    };

    let tr = TextRenderer::new().map_err(|e| format!("DirectWrite 初始化失败：{e}"))?;
    let canvas = render_toast(&tr, &opts)?;
    canvas.save_png(&out)?;
    println!("full  -> {} ({}x{})", out.display(), canvas.width, canvas.height);

    if let Some(bg_path) = bg_out {
        let bg = render_bg(&opts);
        bg.save_png(&bg_path)?;
        println!("bg    -> {} ({}x{})", bg_path.display(), bg.width, bg.height);
    }

    let lb = text_layout_box(&opts);
    if let Some(meta_path) = meta {
        let shape = opts.shape();
        let mut s = String::new();
        s.push_str("{\n");
        s.push_str(&format!("  \"scale\": {:.4},\n", opts.scale));
        s.push_str(&format!(
            "  \"canvas\": {{\"w\": {}, \"h\": {}}},\n",
            lb.canvas_w, lb.canvas_h
        ));
        s.push_str(&format!(
            "  \"glass\": {{\"x0\": {:.1}, \"y0\": {:.1}, \"x1\": {:.1}, \"y1\": {:.1}, \"radius\": {:.1}}},\n",
            shape.x0, shape.y0, shape.x1, shape.y1, shape.radius
        ));
        s.push_str(&format!("  \"content_x\": {:.1},\n", lb.content_x));
        s.push_str(&format!(
            "  \"rows\": [{:.2}, {:.2}, {:.2}],\n",
            lb.rows[0], lb.rows[1], lb.rows[2]
        ));
        s.push_str(&format!(
            "  \"font_px\": [{:.1}, {:.1}, {:.1}],\n",
            lb.font_px[0], lb.font_px[1], lb.font_px[2]
        ));
        s.push_str(&format!(
            "  \"text_region\": [{}, {}, {}, {}],\n",
            lb.region.0, lb.region.1, lb.region.2, lb.region.3
        ));
        s.push_str(&format!(
            "  \"family\": \"{}\",\n  \"tag\": \"{}\",\n  \"title\": \"{}\",\n  \"body\": \"{}\",\n",
            opts.family, opts.tag, opts.title, opts.body
        ));
        s.push_str(&format!(
            "  \"fill\": [{}, {}, {}, {}],\n",
            theme::GLASS_FILL.r, theme::GLASS_FILL.g, theme::GLASS_FILL.b, theme::GLASS_FILL.a
        ));
        s.push_str(&format!(
            "  \"shadow\": {{\"sigma\": {:.2}, \"layers\": {}, \"alpha\": {:.3}, \"offset_y\": {:.1}}}\n",
            theme::SHADOW_SIGMA, theme::SHADOW_LAYERS, opts.shadow_alpha, theme::SHADOW_OFFSET_Y
        ));
        s.push_str("}\n");
        let mut f = File::create(&meta_path)?;
        f.write_all(s.as_bytes())?;
        println!("meta  -> {}", meta_path.display());
    }
    Ok(())
}
