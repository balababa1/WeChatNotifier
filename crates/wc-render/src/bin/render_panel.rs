//! CLI：渲染控制面板静态层（阶段二）。
//!
//! 用法：
//! ```text
//! render-panel --out panel.png [--bg bg.png] [--scale 1.0] [--meta meta.json]
//!              [--base 20,20,22,240] [--radius 28] [--border 232,234,238,255]
//!              [--hl 1.5,0.2196] [--shadow 0.05,10,6] [--no-shadow]
//! ```
//!
//! `--out` 在不传 `--bg` 时输出**透明底 RGBA 面板层**；传 `--bg` 时输出合成图
//! （用于与 `assets/01-panel.png` 这种带桌面壁纸的真实截图逐像素 diff）。

use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::ExitCode;

use wc_render::canvas::Canvas;
use wc_render::color::Rgba;
use wc_render::panel::{panel_layout_box, render_panel_layer, render_panel_over, PanelOptions};
use wc_render::panel_content::{
    panel_text_items, render_panel_content_over, render_panel_text_layer, text_items_meta_json,
    PanelContent, PANEL_SS,
};
use wc_render::text::TextRenderer;

fn parse_rgba(s: &str) -> Option<Rgba> {
    let v: Vec<u8> = s.split(',').filter_map(|t| t.trim().parse::<u8>().ok()).collect();
    if v.len() != 4 {
        return None;
    }
    Some(Rgba::new(v[0], v[1], v[2], v[3]))
}

fn parse_f32s(s: &str) -> Option<Vec<f32>> {
    let v: Vec<f32> = s.split(',').filter_map(|t| t.trim().parse::<f32>().ok()).collect();
    if v.is_empty() {
        None
    } else {
        Some(v)
    }
}

/// 读 PNG 为 Canvas（支持 RGB / RGBA 8bit）。
fn load_png(path: &Path) -> Result<Canvas, String> {
    let file = fs::File::open(path).map_err(|e| format!("打开背景失败 {}：{e}", path.display()))?;
    let mut reader = png::Decoder::new(file)
        .read_info()
        .map_err(|e| format!("解析背景失败 {}：{e}", path.display()))?;
    let mut buf = vec![0u8; reader.output_buffer_size()];
    let info = reader
        .next_frame(&mut buf)
        .map_err(|e| format!("读取背景帧失败 {}：{e}", path.display()))?;
    let ch = match info.color_type {
        png::ColorType::Rgba => 4usize,
        png::ColorType::Rgb => 3usize,
        other => return Err(format!("背景仅支持 RGB/RGBA PNG，实际 {other:?}")),
    };
    let (w, h) = (info.width, info.height);
    let mut canvas = Canvas::new(w, h);
    for y in 0..h {
        for x in 0..w {
            let i = ((y as usize) * (w as usize) + x as usize) * ch;
            let a = if ch == 4 { buf[i + 3] } else { 255 };
            canvas.set_pixel(x, y, Rgba::new(buf[i], buf[i + 1], buf[i + 2], a));
        }
    }
    Ok(canvas)
}

fn run() -> Result<(), String> {
    let argv: Vec<String> = env::args().skip(1).collect();
    let mut out: Option<PathBuf> = None;
    let mut bg: Option<PathBuf> = None;
    let mut meta: Option<PathBuf> = None;
    let mut opts = PanelOptions::default();
    let mut no_shadow = false;
    let mut with_content = false;
    let mut ss: u32 = PANEL_SS;
    let mut text_out: Option<PathBuf> = None;
    let mut content = PanelContent::reference();
    let mut overrides: Vec<String> = Vec::new();

    let mut i = 0;
    while i < argv.len() {
        let key = argv[i].as_str();
        let val = |i: usize| -> Result<String, String> {
            argv.get(i + 1)
                .cloned()
                .ok_or_else(|| format!("参数 {key} 缺少取值"))
        };
        match key {
            "--out" => {
                out = Some(PathBuf::from(val(i)?));
                i += 2;
            }
            "--bg" => {
                bg = Some(PathBuf::from(val(i)?));
                i += 2;
            }
            "--meta" => {
                meta = Some(PathBuf::from(val(i)?));
                i += 2;
            }
            "--scale" => {
                opts.scale = val(i)?.parse().map_err(|e| format!("--scale 非法：{e}"))?;
                i += 2;
            }
            "--base" => {
                opts.fill = parse_rgba(&val(i)?).ok_or("--base 需要 r,g,b,a")?;
                i += 2;
            }
            "--border" => {
                opts.border = parse_rgba(&val(i)?).ok_or("--border 需要 r,g,b,a")?;
                i += 2;
            }
            "--radius" => {
                opts.radius = val(i)?.parse().map_err(|e| format!("--radius 非法：{e}"))?;
                i += 2;
            }
            "--hl" => {
                let v = parse_f32s(&val(i)?).ok_or("--hl 需要 width,alpha")?;
                opts.highlight_width = *v.first().unwrap_or(&1.5);
                if let Some(a) = v.get(1) {
                    opts.highlight_alpha = *a;
                }
                i += 2;
            }
            "--shadow" => {
                let v = parse_f32s(&val(i)?).ok_or("--shadow 需要 alpha,sigma,dy")?;
                opts.shadow_alpha = *v.first().unwrap_or(&0.0);
                if let Some(s) = v.get(1) {
                    opts.shadow_sigma = *s;
                }
                if let Some(d) = v.get(2) {
                    opts.shadow_offset_y = *d;
                }
                i += 2;
            }
            "--no-shadow" => {
                no_shadow = true;
                i += 1;
            }
            "--content" => {
                with_content = true;
                i += 1;
            }
            "--ss" => {
                ss = val(i)?
                    .parse()
                    .map_err(|e| format!("--ss 非法：{e}"))?;
                i += 2;
            }
            "--text-out" => {
                text_out = Some(PathBuf::from(val(i)?));
                i += 2;
            }
            "--set" => {
                let kv = val(i)?;
                let (k, v) = kv
                    .split_once('=')
                    .ok_or_else(|| format!("--set 需要 key=value，实际 {kv}"))?;
                let boxed: &mut String = match k {
                    "title" => &mut content.title,
                    "version" => &mut content.version,
                    "author" => &mut content.author,
                    "duration_row" => &mut content.duration_row,
                    "login_row" => &mut content.login_row,
                    "color_row" => &mut content.color_row,
                    "system_group" => &mut content.system_group,
                    "tray_row" => &mut content.tray_row,
                    "boot_row" => &mut content.boot_row,
                    "test_button" => &mut content.test_button,
                    "mark" => &mut content.mark,
                    other => return Err(format!("--set 未知字段：{other}")),
                };
                *boxed = v.to_string();
                overrides.push(format!("{k}={v}"));
                i += 2;
            }
            other => return Err(format!("未知参数：{other}")),
        }
    }

    if no_shadow {
        opts.shadow_alpha = 0.0;
    }

    let out = out.ok_or("缺少 --out <png>")?;
    let (w, h) = opts.canvas_size();
    let size_err = |b: &Canvas| {
        format!(
            "背景尺寸不符：背景 {}x{}，需要 {}x{}",
            b.width, b.height, w, h
        )
    };
    let canvas = match bg.as_ref() {
        Some(p) => {
            let b = load_png(p)?;
            if with_content {
                render_panel_content_over(&opts, &b, &content, ss)
                    .ok_or_else(|| size_err(&b))?
            } else {
                render_panel_over(&opts, &b).ok_or_else(|| size_err(&b))?
            }
        }
        None => {
            let mut c = render_panel_layer(&opts);
            if with_content {
                let t = render_panel_text_layer(&opts, &content, ss)
                    .ok_or("文字层渲染失败（DirectWrite 初始化失败）")?;
                c.alpha_composite(&t);
            }
            c
        }
    };
    canvas.save_png(&out).map_err(|e| format!("写 PNG 失败：{e}"))?;
    println!("panel -> {} ({}x{})", out.display(), w, h);

    if let Some(tp) = text_out.as_ref() {
        let tr = TextRenderer::new().map_err(|e| format!("TextRenderer 初始化失败：{e}"))?;
        let items = panel_text_items(&tr, &opts, &content);
        let t = render_panel_text_layer(&opts, &content, ss)
            .ok_or("文字层渲染失败（DirectWrite 初始化失败）")?;
        t.save_png(tp).map_err(|e| format!("写文字层 PNG 失败：{e}"))?;
        println!("text  -> {} ({}x{}) 共 {} 条", tp.display(), w, h, items.len());
    }

    let lb = panel_layout_box(&opts);
    let meta_json = format!(
        concat!(
            "{{\n",
            "  \"canvas\": {{\"w\": {}, \"h\": {}}},\n",
            "  \"glass\": {{\"x0\": {}, \"y0\": {}, \"x1\": {}, \"y1\": {}, \"w\": {}, \"h\": {}, \"radius\": {}}},\n",
            "  \"inner\": {{\"x0\": {}, \"y0\": {}, \"x1\": {}, \"y1\": {}}},\n",
            "  \"corner_box\": {},\n",
            "  \"border\": {{\"width\": {}, \"color\": [{},{},{},{}]}},\n",
            "  \"fill\": [{},{},{},{}],\n",
            "  \"highlight\": {{\"width\": {}, \"alpha\": {}}},\n",
            "  \"shadow\": {{\"alpha\": {}, \"sigma\": {}, \"offset_y\": {}}},\n",
            "  \"scale\": {},\n",
            "  \"bg\": \"{}\"\n",
            "}}\n"
        ),
        lb.canvas.0,
        lb.canvas.1,
        lb.glass.0,
        lb.glass.1,
        lb.glass.2,
        lb.glass.3,
        lb.glass.2 - lb.glass.0,
        lb.glass.3 - lb.glass.1,
        opts.radius,
        lb.inner.0,
        lb.inner.1,
        lb.inner.2,
        lb.inner.3,
        lb.corner_box,
        opts.border_width,
        opts.border.r,
        opts.border.g,
        opts.border.b,
        opts.border.a,
        opts.fill.r,
        opts.fill.g,
        opts.fill.b,
        opts.fill.a,
        opts.highlight_width,
        opts.highlight_alpha,
        opts.shadow_alpha,
        opts.shadow_sigma,
        opts.shadow_offset_y,
        opts.scale,
        bg.as_ref()
            .map(|p| p.display().to_string())
            .unwrap_or_else(|| "none".to_string()),
    );
    let content_json = match TextRenderer::new() {
        Ok(t) => text_items_meta_json(&panel_text_items(&t, &opts, &content)),
        Err(_) => "[]".to_string(),
    };
    let ov = overrides
        .iter()
        .map(|s| format!("\"{}\"", s))
        .collect::<Vec<_>>()
        .join(", ");
    let head = meta_json.trim_end();
    let head = head.strip_suffix('}').unwrap_or(head).trim_end();
    let meta_json = format!(
        "{head},\n  \"content\": {{\"ss\": {ss}, \"overrides\": [{ov}], \"items\": {content_json}}}\n}}\n"
    );
    println!("{meta_json}");
    if let Some(m) = meta {
        fs::write(&m, meta_json.as_bytes()).map_err(|e| format!("写 meta 失败：{e}"))?;
        println!("meta  -> {}", m.display());
    }
    Ok(())
}

fn main() -> ExitCode {
    match run() {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("render-panel 失败：{e}");
            ExitCode::FAILURE
        }
    }
}
