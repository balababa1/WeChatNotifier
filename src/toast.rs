//! 普通 / 红包 / 常驻提醒弹窗渲染与窗口管理（对齐 v0.4.1 `wechat_notifier.py`）。

use std::cell::RefCell;
use std::sync::{Mutex, OnceLock};
use std::thread;
use std::time::{Duration, Instant};

use wc_render::canvas::Canvas;
use wc_render::color::Rgba;
use wc_render::geom::RoundedRect;
use wc_render::paint::{cast_shadow, fill_shape, stroke_shape, Fill};
use wc_render::text::TextRenderer;

use crate::draw::{blit_at, circle, font_pt, scale_px, take_chars};
use crate::{resources, settings, sys};
use crate::sys::{LayeredSurface, WM_LBUTTONDOWN};

pub const NOTIFY_W: f32 = 380.0;
pub const NOTIFY_H: f32 = 110.0;
pub const MARGIN: f32 = 20.0;
pub const GLASS_PAD: f32 = 26.0;
pub const GLASS_FADE: f32 = 10.0;
pub const GS_RADIUS: f32 = 28.0;
pub const NT_ALPHA: u8 = 232;

thread_local! {
    /// 弹窗渲染线程复用的文字引擎：避免每条弹窗重复 FT_Init_FreeType + 打开两份雅黑字体，并复用字形缓存。
    static TOAST_TR: RefCell<Option<TextRenderer>> = const { RefCell::new(None) };
}

fn with_toast_tr(f: impl FnOnce(&TextRenderer)) {
    TOAST_TR.with(|cell| {
        let mut slot = cell.borrow_mut();
        if slot.is_none() {
            *slot = TextRenderer::new().ok();
        }
        if let Some(tr) = slot.as_ref() {
            f(tr);
        }
    });
}
pub const RP_ALPHA: u8 = 255;

const PANEL_SOLID: (u8, u8, u8) = (20, 20, 22);
const NT_TEXT_TAG: Rgba = Rgba::new(242, 237, 228, 172);
const NT_TEXT_MAIN: Rgba = Rgba::new(255, 255, 255, 255);
const NT_TEXT_SUB: Rgba = Rgba::new(242, 237, 228, 205);
const HINT_TIP_COL: Rgba = Rgba::new(242, 237, 228, 118);

pub const HINT_TAG_TEXT: &str = "WeChatNotifier";
pub const HINT_BODY1: &str = "微信窗口可以最小化至任务栏，但请勿关闭微信窗口，";
pub const HINT_BODY2: &str = "关闭会导致本工具失效";
pub const HINT_TIP: &str = "(点击关闭)";

pub fn is_redpacket(msg: &str) -> bool {
    !msg.is_empty() && msg.contains("[微信红包]")
}

/// 原版 `_toast_ink_set`：底色按 `toast_a` 叠到中性灰 (128,128,128)，亮度 >140 用深墨，否则亮字。
pub fn toast_ink_set(rgb: (u8, u8, u8), toast_a: u8) -> (Rgba, Rgba, Rgba) {
    let a = toast_a as f64 / 255.0;
    let bg = (
        (rgb.0 as f64 * a + 128.0 * (1.0 - a)).round() as u8,
        (rgb.1 as f64 * a + 128.0 * (1.0 - a)).round() as u8,
        (rgb.2 as f64 * a + 128.0 * (1.0 - a)).round() as u8,
    );
    let lum = 0.299 * bg.0 as f64 + 0.587 * bg.1 as f64 + 0.114 * bg.2 as f64;
    if lum > 140.0 {
        (Rgba::new(28, 30, 34, 172), Rgba::new(28, 30, 34, 255), Rgba::new(28, 30, 34, 205))
    } else {
        (NT_TEXT_TAG, NT_TEXT_MAIN, NT_TEXT_SUB)
    }
}

/// 固定色玻璃底板 + 阴影 + 银灰外描边 + 左上强右下弱的对角内高光（对齐 `_render_toast_bg_solid`）。
/// 返回 `(CW×CH 画布, 内容区偏移 P)`，内容区尺寸为 `(w, h)`。
pub fn render_solid_bg(w: i32, h: i32, s: f32, color: (u8, u8, u8), alpha: u8) -> (Canvas, i32) {
    let p = (GLASS_PAD * s) as i32;
    let cw = (w + 2 * p).max(1) as u32;
    let ch = (h + 2 * p).max(1) as u32;
    let r = (GS_RADIUS * s).round().max(1.0);

    let mut canvas = Canvas::new(cw, ch);
    // 1) 阴影：alpha = int(0.05*255) ≈ 13，下移 6*s、模糊半径 10*s
    let sh_shape = RoundedRect::new(p as f32, p as f32 + 6.0 * s, (p + w) as f32, (p + h) as f32 + 6.0 * s, r);
    cast_shadow(&mut canvas, &sh_shape, 0.0, (10.0 * s * 0.6).max(0.5), Rgba::new(0, 0, 0, 13));

    // 2) 圆角底板
    let body = RoundedRect::new(p as f32, p as f32, (p + w) as f32, (p + h) as f32, r);
    fill_shape(&mut canvas, &body, &Fill::Solid(Rgba::from_rgb(color, alpha)));

    // 3) 外描边：GS_BC=(232,234,238)，宽 max(1, 1.0*s)，alpha 255
    stroke_shape(&mut canvas, &body, (1.0 * s).max(1.0), Rgba::new(232, 234, 238, 255));

    // 4) 内高光：仅内缩一圈，沿左上(255)→右下(66)的对角衰减，峰值 GS_HA=56
    let inset = s.max(1.0);
    let hi_shape = RoundedRect::new(
        p as f32 + inset,
        p as f32 + inset,
        (p + w) as f32 - inset,
        (p + h) as f32 - inset,
        (r - 1.0).max(1.0),
    );
    let mut hi = Canvas::new(cw, ch);
    stroke_shape(&mut hi, &hi_shape, (1.5 * s).max(1.0), Rgba::WHITE);
    let denom = (cw + ch).max(1) as f32;
    for y in 0..ch {
        for x in 0..cw {
            let i = (y * cw + x) as usize * 4;
            if hi.data[i + 3] == 0 {
                continue;
            }
            let diag = (x + y) as f32 / denom;
            let seed = 255.0 + (66.0 - 255.0) * diag.clamp(0.0, 1.0);
            let a = (hi.data[i + 3] as f32) * (seed / 255.0) * (56.0 / 255.0);
            hi.data[i + 3] = a.round().clamp(0.0, 255.0) as u8;
        }
    }
    blit_at(&mut canvas, &hi, 0, 0);
    (canvas, p)
}

pub fn render_toast_bg(w: i32, h: i32, s: f32, color: Option<(u8, u8, u8)>, alpha: Option<u8>) -> (Canvas, i32) {
    let tk = settings::theme_tokens(&settings::current_mode(), &settings::get_theme_custom());
    let custom = settings::get_theme_custom();
    let rgb = color.unwrap_or_else(|| {
        custom.get("toast")
            .map(|_| settings::theme_tokens(&settings::current_mode(), &custom).toast)
            .unwrap_or(tk.toast)
    });
    let a = alpha.unwrap_or(tk.toast_a);
    render_solid_bg(w, h, s, rgb, a)
}

/// 原版 `_ellipsize` 同口径（`...` 截断），但测宽走 emoji 分段口径（原版 `_text_width`）。
fn ellipsize_mixed(tr: &TextRenderer, text: &str, font: &wc_render::text::FontSpec, max_w: f32) -> String {
    if tr.measure_mixed(text, font) <= max_w {
        return text.to_string();
    }
    let chars: Vec<char> = text.chars().collect();
    let (mut lo, mut hi) = (0usize, chars.len());
    while lo < hi {
        let mid = (lo + hi + 1) / 2;
        let cand = format!("{}...", chars[..mid].iter().collect::<String>());
        if tr.measure_mixed(&cand, font) <= max_w {
            lo = mid;
        } else {
            hi = mid - 1;
        }
    }
    format!("{}...", chars[..lo].iter().collect::<String>())
}

#[allow(clippy::too_many_arguments)]
fn draw_toast_ss_line(
    out: &mut Canvas,
    tr: &TextRenderer,
    text: &str,
    x: f32,
    y: f32,
    font: &wc_render::text::FontSpec,
    color: Rgba,
    anchor: wc_render::text::SsAnchor,
    with_shadow: bool,
    sigma: f32,
) {
    let shadow = if with_shadow {
        Some(wc_render::text::SsShadow { dy: 2.0, sigma, alpha: 90 })
    } else {
        None
    };
    let _ = tr.draw_line_ss(out, text, x, y, font, color, anchor, 6, shadow);
}

pub fn render_toast_text(w: i32, h: i32, s: f32, title: &str, body: &str, ink_set: Option<(Rgba, Rgba, Rgba)>) -> Canvas {
    use wc_render::text::SsAnchor::LeftTop;
    let (c_tag, c_main, c_sub) = ink_set.unwrap_or((NT_TEXT_TAG, NT_TEXT_MAIN, NT_TEXT_SUB));
    let p = (GLASS_PAD * s) as i32;
    let cw = (w + 2 * p).max(1) as u32;
    let ch = (h + 2 * p).max(1) as u32;
    let px = (p + (16.0 * s) as i32) as f32;
    let max_w = (w - (16.0 * s) as i32 - (12.0 * s) as i32).max(10) as f32;

    let f_h = font_pt(9.0, s, false);
    let f_t = font_pt(12.0, s, true);
    let f_b = font_pt(10.0, s, false);

    let mut out = Canvas::new(cw, ch);
    with_toast_tr(|tr| {
        let t_title = ellipsize_mixed(tr, &take_chars(title, 30), &f_t, max_w);
        let bt_raw = format!("{}{}", take_chars(body, 60), if body.chars().count() > 60 { "..." } else { "" });
        let t_body = ellipsize_mixed(tr, &bt_raw, &f_b, max_w);
        draw_toast_ss_line(&mut out, tr, "微信", px, (p + (11.0 * s) as i32) as f32, &f_h, c_tag, LeftTop, true, 5.0);
        draw_toast_ss_line(&mut out, tr, &t_title, px, (p + (34.0 * s) as i32) as f32, &f_t, c_main, LeftTop, true, 5.0);
        draw_toast_ss_line(&mut out, tr, &t_body, px, (p + (56.0 * s) as i32) as f32, &f_b, c_sub, LeftTop, true, 5.0);
    });
    out
}

pub fn render_hint_text(w: i32, h: i32, s: f32) -> Canvas {
    use wc_render::text::SsAnchor::{LeftTop, RightTop};
    let p = (GLASS_PAD * s) as i32;
    let cw = (w + 2 * p).max(1) as u32;
    let ch = (h + 2 * p).max(1) as u32;
    let px = (p + (16.0 * s) as i32) as f32;
    let right = (p + w - (14.0 * s) as i32) as f32;
    let f_tag = font_pt(9.0, s, false);
    let f_b = font_pt(10.0, s, false);
    let f_tip = font_pt(8.5, s, false);

    let mut out = Canvas::new(cw, ch);
    with_toast_tr(|tr| {
        draw_toast_ss_line(&mut out, tr, HINT_TAG_TEXT, px, (p + (11.0 * s) as i32) as f32, &f_tag, NT_TEXT_TAG, LeftTop, true, 5.0);
        draw_toast_ss_line(&mut out, tr, HINT_BODY1, px, (p + (34.0 * s) as i32) as f32, &f_b, NT_TEXT_SUB, LeftTop, true, 5.0);
        draw_toast_ss_line(&mut out, tr, HINT_BODY2, px, (p + (54.0 * s) as i32) as f32, &f_b, NT_TEXT_SUB, LeftTop, true, 5.0);
        draw_toast_ss_line(&mut out, tr, HINT_TIP, right, (p + (86.0 * s) as i32) as f32, &f_tip, HINT_TIP_COL, RightTop, true, 5.0);
    });
    out
}

/// 红包玻璃底（红金竖直渐变 + 顶部柔光 + 阴影/描边/顶部高光 + 封口条 + 「開」钮）。
pub fn render_redpacket_bg(w: i32, h: i32, s: f32) -> (Canvas, i32) {
    let p = (GLASS_PAD * s) as i32;
    let cw = (w + 2 * p).max(1) as u32;
    let ch = (h + 2 * p).max(1) as u32;
    let r = (22.0 * s).round().max(2.0);

    let mut out = Canvas::new(cw, ch);
    // 阴影（对齐 RPG_SHADOW = (6, 10, 13)）
    let sh = RoundedRect::new(p as f32, p as f32 + 6.0 * s, (p + w) as f32, (p + h) as f32 + 6.0 * s, r);
    cast_shadow(&mut out, &sh, 0.0, (10.0 * s * 0.6).max(0.5), Rgba::new(0, 0, 0, 13));

    // 玻璃层（渐变 + 顶部椭圆柔光 + 细微磨砂颗粒）
    let body = RoundedRect::new(p as f32, p as f32, (p + w) as f32, (p + h) as f32, r);
    let mut glass = Canvas::new(cw, ch);
    crate::draw::vertical_gradient(&mut glass, 0, 0, cw as i32, ch as i32, (150, 32, 37), (116, 20, 26));
    let cx_e = cw as f32 * 0.5;
    let cy_e = ch as f32 * 0.10;
    let rx = cw as f32 * 0.38;
    let ry = ch as f32 * 0.65;
    let mut seed: u32 = 0x9E3779B9 ^ (w as u32).wrapping_mul(7919) ^ (h as u32);
    for y in 0..ch {
        for x in 0..cw {
            seed ^= seed << 13;
            seed ^= seed >> 17;
            seed ^= seed << 5;
            let n = ((seed >> 24) as i32 % 11) as f32 / 255.0; // 轻微磨砂噪声 ±2 级
            let ex = (x as f32 - cx_e) / rx;
            let ey = (y as f32 - cy_e) / ry;
            let d2 = ex * ex + ey * ey;
            let glow = if d2 < 1.0 { (1.0 - d2) * (52.0 / 255.0) } else { 0.0 };
            let i = (y * cw + x) as usize * 4;
            for c in 0..3 {
                let base_c = glass.data[i + c] as f32;
                let with_glow = base_c * (1.0 - glow) + [255.0, 248.0, 236.0][c] * glow;
                glass.data[i + c] = (with_glow + n * 255.0).clamp(0.0, 255.0).round() as u8;
            }
        }
    }
    let cov = body.coverage_map(cw, ch);
    for (i, c) in cov.iter().enumerate() {
        glass.data[i * 4 + 3] = ((glass.data[i * 4 + 3] as f32 * c).round() as u8).min(255);
    }
    blit_at(&mut out, &glass, 0, 0);

    // 外描边（白 alpha 46，宽 1.5*s）
    stroke_shape(&mut out, &body, (1.5 * s).max(1.0), Rgba::new(255, 255, 255, 46));
    // 顶部 18*s 渐隐内高光（alpha 峰值 56）
    let inset = s.max(1.0);
    let hi_shape = RoundedRect::new(p as f32 + inset, p as f32 + inset, (p + w) as f32 - inset, (p + h) as f32 - inset, (r - 1.0).max(1.0));
    let mut hi = Canvas::new(cw, ch);
    stroke_shape(&mut hi, &hi_shape, (1.5 * s).max(1.0), Rgba::WHITE);
    let fade_end = (p as f32 + 18.0 * s).max(p as f32 + 1.0);
    for y in 0..ch {
        let f = if y as f32 <= p as f32 { 1.0 } else { ((fade_end - y as f32) / (fade_end - p as f32)).clamp(0.0, 1.0) };
        for x in 0..cw {
            let i = (y * cw + x) as usize * 4;
            if hi.data[i + 3] > 0 {
                hi.data[i + 3] = (hi.data[i + 3] as f32 * f * (56.0 / 255.0)).round() as u8;
            }
        }
    }
    blit_at(&mut out, &hi, 0, 0);

    // 封口金条
    let bar_h = ((6.0 * s).round()).max(3.0) as i32;
    let bx0 = (p as f32 + r).round() as i32;
    let bx1 = ((p + w) as f32 - r).round() as i32;
    for yy in 0..=(bar_h) {
        let col = if yy < bar_h { Rgba::new(245, 208, 122, 222) } else { Rgba::new(227, 182, 90, 210) };
        for xx in bx0..bx1.max(bx0) {
            if xx >= 0 && xx < cw as i32 {
                let y = p as i32 + yy;
                if y >= 0 && y < ch as i32 {
                    let i = (y as u32 * cw + xx as u32) as usize * 4;
                    out.data[i..i + 4].copy_from_slice(&col.to_array());
                }
            }
        }
    }

    // 「開」圆钮
    let ccx = p as f32 + 52.0 * s;
    let ccy = p as f32 + (h / 2) as f32;
    let rad = (26.0 * s).round().max(4.0);
    circle(&mut out, ccx, ccy, rad, Some(Rgba::new(251, 231, 180, 238)), (2.0 * s).round().max(2.0), Some(Rgba::new(227, 182, 90, 255)));
    circle(&mut out, ccx, ccy, rad - 4.0 * s, None, (1.0 * s).round().max(1.0), Some(Rgba::new(245, 208, 122, 255)));
    with_toast_tr(|tr| {
        draw_toast_ss_line(
            &mut out,
            tr,
            "開",
            ccx,
            ccy,
            &font_pt(15.0, s, true),
            Rgba::new(176, 52, 31, 255),
            wc_render::text::SsAnchor::CenterMiddle,
            false,
            0.0,
        );
    });

    (out, p)
}

pub fn render_redpacket_text(w: i32, h: i32, s: f32, title: &str, body: &str) -> Canvas {
    use wc_render::text::SsAnchor::LeftMiddle;
    let p = (GLASS_PAD * s) as i32;
    let cw = (w + 2 * p).max(1) as u32;
    let ch = (h + 2 * p).max(1) as u32;
    let tx = (p + (94.0 * s) as i32) as f32;
    let cy = p as f32 + (h / 2) as f32;
    let max_w = (w - (94.0 * s) as i32 - (16.0 * s) as i32).max(10) as f32;
    let f_t = font_pt(12.0, s, true);
    let f_b = font_pt(10.0, s, false);

    let mut out = Canvas::new(cw, ch);
    with_toast_tr(|tr| {
        let t_title = ellipsize_mixed(tr, &take_chars(title, 26), &f_t, max_w);
        let bt = format!("{}{}", take_chars(body, 42), if body.chars().count() > 42 { "..." } else { "" });
        let t_body = ellipsize_mixed(tr, &bt, &f_b, max_w);
        // Python 原版：cy ± int(15*s)，锚点 "lm"，正文色 (255,255,255,220)，投影 sigma=4
        let y_t = cy - (15.0 * s) as i32 as f32;
        let y_b = cy + (15.0 * s) as i32 as f32;
        draw_toast_ss_line(&mut out, tr, &t_title, tx, y_t, &f_t, Rgba::new(255, 255, 255, 255), LeftMiddle, true, 4.0);
        draw_toast_ss_line(&mut out, tr, &t_body, tx, y_b, &f_b, Rgba::new(255, 255, 255, 220), LeftMiddle, true, 4.0);
    });
    out
}

/// 已做好边缘渐隐的弹窗底板缓存（文字仍每条现绘后合成到克隆体上，缓存本体永不被改）。
/// key = (kind, nw, nh, s_bits, r, g, b, a)；底板生成完全确定（含红包磨砂噪声固定 seed），
/// 命中即省去阴影模糊/渐变/高光像素遍历，LRU 上限 8 条（自定义取色连点也不涨内存）。
type BgKey = (u8, i32, i32, u32, u8, u8, u8, u8);
thread_local! {
    static BG_CACHE: RefCell<Vec<(BgKey, Canvas)>> = const { RefCell::new(Vec::new()) };
}

fn cached_bg_canvas(key: BgKey, build: impl FnOnce() -> Canvas) -> Canvas {
    BG_CACHE.with(|cell| {
        let mut v = cell.borrow_mut();
        if let Some(pos) = v.iter().position(|(k, _)| *k == key) {
            let hit = v.remove(pos);
            let out = hit.1.clone();
            v.push(hit);
            return out;
        }
        let canvas = build();
        if v.len() >= 8 {
            v.remove(0);
        }
        v.push((key, canvas.clone()));
        canvas
    })
}

pub fn render_normal_full(title: &str, body: &str, color: Option<(u8, u8, u8)>, alpha: Option<u8>, s: f32) -> (Canvas, i32, i32, u8) {
    let nw = (NOTIFY_W * s) as i32;
    let nh = (NOTIFY_H * s) as i32;
    let tk = settings::current_theme();
    let rgb = color.unwrap_or(tk.toast);
    let a = alpha.unwrap_or(tk.toast_a);
    let key: BgKey = (0, nw, nh, s.to_bits(), rgb.0, rgb.1, rgb.2, a);
    let mut bg = cached_bg_canvas(key, || {
        let (mut c, _) = render_solid_bg(nw, nh, s, rgb, a);
        c.apply_fade(scale_px(GLASS_FADE, s) as u32);
        c
    });
    let ink = toast_ink_set(rgb, a);
    let txt = render_toast_text(nw, nh, s, title, body, Some(ink));
    blit_at(&mut bg, &txt, 0, 0);
    (bg, nw, nh, a)
}

pub fn render_redpacket_full(title: &str, body: &str, s: f32) -> (Canvas, i32, i32, u8) {
    let nw = (380.0 * s) as i32;
    let nh = (110.0 * s) as i32;
    let key: BgKey = (1, nw, nh, s.to_bits(), 0, 0, 0, 0);
    let mut bg = cached_bg_canvas(key, || {
        let (mut c, _) = render_redpacket_bg(nw, nh, s);
        c.apply_fade(scale_px(GLASS_FADE, s) as u32);
        c
    });
    let txt = render_redpacket_text(nw, nh, s, title, body);
    blit_at(&mut bg, &txt, 0, 0);
    (bg, nw, nh, RP_ALPHA)
}

pub fn render_hint_full(s: f32) -> (Canvas, i32, i32, u8) {
    let nw = (NOTIFY_W * s) as i32;
    let nh = (NOTIFY_H * s) as i32;
    let key: BgKey = (0, nw, nh, s.to_bits(), PANEL_SOLID.0, PANEL_SOLID.1, PANEL_SOLID.2, NT_ALPHA);
    let mut bg = cached_bg_canvas(key, || {
        let (mut c, _) = render_solid_bg(nw, nh, s, PANEL_SOLID, NT_ALPHA);
        c.apply_fade(scale_px(GLASS_FADE, s) as u32);
        c
    });
    let txt = render_hint_text(nw, nh, s);
    blit_at(&mut bg, &txt, 0, 0);
    (bg, nw, nh, NT_ALPHA)
}

// ---------------- 点击调起微信（对齐 _request_wechat_activate） ----------------

#[link(name = "user32")]
extern "system" {
    fn GetForegroundWindow() -> isize;
    fn SetForegroundWindow(hwnd: isize) -> i32;
    fn BringWindowToTop(hwnd: isize) -> i32;
    fn ShowWindow(hwnd: isize, n: i32) -> i32;
    fn AttachThreadInput(idattach: u32, idattachto: u32, fattach: i32) -> i32;
}
#[link(name = "kernel32")]
extern "system" {
    fn GetCurrentThreadId() -> u32;
}
#[link(name = "user32")]
extern "system" {
    #[link_name = "GetWindowThreadProcessId"]
    fn get_pid_of_wnd(hwnd: isize, pid: *mut u32) -> u32;
}

#[derive(Default)]
struct ActState {
    last: Option<Instant>,
    busy_until: Option<Instant>,
    gen: u64,
}

fn act_state() -> &'static Mutex<ActState> {
    static S: OnceLock<Mutex<ActState>> = OnceLock::new();
    S.get_or_init(|| Mutex::new(ActState::default()))
}

pub fn request_wechat_activate() -> bool {
    let hwnd = crate::uia_mon::wechat_hwnd();
    if hwnd != 0 {
        let fg = unsafe { GetForegroundWindow() };
        if fg == hwnd {
            return false;
        }
    }
    let now = Instant::now();
    let my_gen = {
        let mut st = act_state().lock().unwrap_or_else(|e| e.into_inner());
        if let Some(l) = st.last {
            if now.saturating_duration_since(l) < Duration::from_millis(1500) {
                return false;
            }
        }
        if let Some(b) = st.busy_until {
            if now < b {
                return false;
            }
        }
        st.last = Some(now);
        st.busy_until = Some(now + Duration::from_secs(15));
        st.gen += 1;
        st.gen
    };
    let spawned = thread::Builder::new().name("activate-wechat".into()).spawn(move || {
        activate_worker(my_gen);
    }).is_ok();
    if !spawned {
        if let Ok(mut st) = act_state().lock() {
            if st.gen == my_gen {
                st.busy_until = None;
            }
        }
    }
    spawned
}

fn activate_worker(my_gen: u64) {
    unsafe {
        let hwnd = crate::uia_mon::wechat_hwnd();
        if hwnd != 0 {
            let mut msg: crate::sys::MSG = std::mem::zeroed();
            crate::sys::PeekMessageW(&mut msg, 0, 0, 0, 0);
            let my_tid = GetCurrentThreadId();
            let mut attached: Vec<u32> = Vec::new();
            let fg = GetForegroundWindow();
            let mut tids = Vec::new();
            if fg != 0 {
                let mut tid = 0u32;
                get_pid_of_wnd(fg, &mut tid);
                tids.push(tid);
            }
            let mut wt = 0u32;
            get_pid_of_wnd(hwnd, &mut wt);
            tids.push(wt);
            for tid in tids {
                if tid != 0 && tid != my_tid && !attached.contains(&tid) {
                    if AttachThreadInput(my_tid, tid, 1) != 0 {
                        attached.push(tid);
                    }
                }
            }
            ShowWindow(hwnd, sys::SW_RESTORE);
            let mut ok = SetForegroundWindow(hwnd) != 0;
            if !ok {
                BringWindowToTop(hwnd);
                ok = SetForegroundWindow(hwnd) != 0;
            }
            let _ = ok;
            for tid in attached.into_iter().rev() {
                AttachThreadInput(my_tid, tid, 0);
            }
        }
    }
    if let Ok(mut st) = act_state().lock() {
        if st.gen == my_gen {
            st.busy_until = None;
        }
    }
}

// ---------------- 弹窗栈管理 ----------------

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ToastKind {
    Normal,
    Redpacket,
    Hint,
}

struct ToastItem {
    surf: LayeredSurface,
    kind: ToastKind,
    expire_at: Option<Instant>,
}

pub struct ToastManager {
    items: Vec<ToastItem>,
    pub enabled: bool,
}

impl Default for ToastManager {
    fn default() -> Self {
        Self { items: Vec::new(), enabled: true }
    }
}

impl ToastManager {
    pub fn active_count(&self) -> usize {
        self.items.len()
    }

    fn show_full(&mut self, kind: ToastKind, img: Canvas, nw: i32, nh: i32, const_alpha: u8, dur_ms: Option<u64>) {
        if !self.enabled && kind != ToastKind::Hint {
            return;
        }
        let s = crate::draw::display_scale();
        let p = (GLASS_PAD * s) as i32;
        let cw = img.width as i32;
        let ch = img.height as i32;
        let (screen_w, screen_h) = crate::draw::screen_size();
        let margin = (MARGIN * s) as i32;
        let bottom_off = (60.0 * s) as i32;
        let gap = (8.0 * s) as i32;
        let x = screen_w - nw - margin;
        let base_y = screen_h - nh - bottom_off;
        let offset = nh + gap;

        let mut surf = match LayeredSurface::new(x - p, base_y - p, cw, ch, true, true, "WeChatNotifierToast") {
            Some(s) => s,
            None => return,
        };
        surf.const_alpha = const_alpha;
        if !surf.present(&img, x - p, base_y - p) {
            surf.close();
            return;
        }

        // 新窗占最底部，其余倒序上移（与原版 `_reflow_toasts` 一致）
        // 栈总长 = 旧窗 n 个 + 新窗 1 个 = n + 1，最底部索引 n 的 y 恰为 base_y。
        let n = self.items.len();
        for i in (0..n).rev() {
            let new_y = stack_item_y(base_y, offset, n + 1, i);
            self.items[i].surf.move_to(x - p, new_y - p);
        }

        let expire_at = dur_ms.map(|ms| Instant::now() + Duration::from_millis(ms));
        self.items.push(ToastItem { surf, kind, expire_at });
    }

    pub fn show_normal(&mut self, title: &str, body: &str) {
        let s = crate::draw::display_scale();
        let (img, nw, nh, a) = render_normal_full(title, body, None, None, s);
        self.show_full(ToastKind::Normal, img, nw, nh, a, Some(settings::get_duration_ms().max(500)));
    }

    pub fn show_test(&mut self, title: &str, body: &str, color: Option<(u8, u8, u8)>, alpha: Option<u8>) {
        let s = crate::draw::display_scale();
        let (img, nw, nh, a) = render_normal_full(title, body, color, alpha, s);
        let dur = settings::get_duration_ms().max(500);
        self.show_full(ToastKind::Normal, img, nw, nh, a, Some(dur));
    }

    pub fn show_redpacket(&mut self, title: &str, body: &str) {
        let s = crate::draw::display_scale();
        let (img, nw, nh, a) = render_redpacket_full(title, body, s);
        self.show_full(ToastKind::Redpacket, img, nw, nh, a, Some(settings::get_duration_ms().max(500)));
        resources::play_rp_sound();
    }

    pub fn show_hint(&mut self) {
        if self.items.iter().any(|t| t.kind == ToastKind::Hint && t.surf.is_alive()) {
            return;
        }
        let s = crate::draw::display_scale();
        let (img, nw, nh, a) = render_hint_full(s);
        self.show_full(ToastKind::Hint, img, nw, nh, a, None);
    }

    fn close_index(&mut self, idx: usize, reflow: bool) {
        if idx >= self.items.len() {
            return;
        }
        self.items[idx].surf.close();
        self.items.remove(idx);
        if reflow {
            self.reflow_all();
        }
    }

    fn reflow_all(&mut self) {
        if self.items.is_empty() {
            return;
        }
        let s = crate::draw::display_scale();
        let p = (GLASS_PAD * s) as i32;
        let nh = (110.0 * s) as i32;
        let gap = (8.0 * s) as i32;
        let offset = nh + gap;
        let screen_h = crate::draw::screen_size().1;
        let base_y = screen_h - nh - (60.0 * s) as i32;
        let n = self.items.len();
        for i in (0..n).rev() {
            let x_pos = self.items[i].surf.x;
            let new_y = stack_item_y(base_y, offset, n, i);
            self.items[i].surf.move_to(x_pos, new_y - p);
        }
    }

    /// 主循环每帧调用：处理点击、过期清理、重排；返回当前存活弹窗数。
    pub fn pump(&mut self) -> usize {
        let events = sys::take_window_events();
        self.pump_with(&events)
    }

    pub fn pump_with(&mut self, events: &[crate::sys::WinEvent]) -> usize {
        let hwnds: Vec<isize> = self.items.iter().map(|t| t.surf.hwnd).collect();
        let mut removed = false;
        for ev in events {
            let Some(pos) = hwnds.iter().position(|&h| h == ev.hwnd) else { continue };
            if pos >= self.items.len() || self.items[pos].surf.hwnd != ev.hwnd {
                continue;
            }
            if ev.msg == WM_LBUTTONDOWN {
                let kind = self.items[pos].kind;
                self.close_index(pos, false);
                removed = true;
                match kind {
                    ToastKind::Hint => {
                        settings::patch_one("hint_shown", serde_json::json!(true));
                    }
                    _ => {
                        request_wechat_activate();
                    }
                }
            }
        }
        let now = Instant::now();
        let mut i = 0;
        while i < self.items.len() {
            let dead = !self.items[i].surf.is_alive()
                || self.items[i].expire_at.map(|t| now > t).unwrap_or(false);
            if dead {
                self.close_index(i, false);
                removed = true;
            } else {
                i += 1;
            }
        }
        if removed {
            self.reflow_all();
        }
        self.items.len()
    }

    pub fn close_all(&mut self) {
        for t in self.items.iter_mut() {
            t.surf.close();
        }
        self.items.clear();
    }

    /// 供渲染断言/外部测试用：把当前全部弹窗截图坐标返回 `(x, y, w, h, kind)`。
    pub fn bounds(&self) -> Vec<(i32, i32, i32, i32, ToastKind)> {
        self.items.iter().map(|t| (t.surf.x, t.surf.y, t.surf.w, t.surf.h, t.kind)).collect()
    }
}


/// 原版 close() 公式：栈长 len 中第 i 个（0=最老/最顶，len-1=最新/最底）的目标 y。
/// 最新一个永远落在 base_y；show_full 在入栈前调用时传 len = 旧数 + 1 即可共用同一锚点。
fn stack_item_y(base_y: i32, offset: i32, len: usize, i: usize) -> i32 {
    base_y - ((len - 1 - i) as i32) * offset
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn stack_positions_consistent_on_push_and_remove() {
        let base_y = 1000;
        let offset = 118;
        for old_n in 0..8usize {
            // push 新窗后：新窗占底 base_y，相邻间距严格为一个 offset
            let on_push: Vec<i32> = (0..=old_n)
                .map(|i| stack_item_y(base_y, offset, old_n + 1, i))
                .collect();
            assert_eq!(on_push[old_n], base_y);
            // 模拟任意一个弹窗到期/点击移除后：底部恒贴 base_y，不留空位，间距均匀不重叠
            for removed in 0..=old_n {
                let remain_len = old_n; // 移除 1 个后剩余数量
                if remain_len == 0 { continue; }
                let after: Vec<i32> = (0..remain_len)
                    .map(|pos| stack_item_y(base_y, offset, remain_len, pos))
                    .collect();
                assert_eq!(after[remain_len - 1], base_y, "bottom must anchor at base_y (removed={removed}, old_n={old_n})");
                for pos in 0..remain_len.saturating_sub(1) {
                    assert_eq!(after[pos + 1] - after[pos], offset, "uniform gap");
                }
            }
        }
    }

    #[test]
    fn toast_ink_polarity_threshold() {
        let (_, main_dark, _) = toast_ink_set((20, 20, 22), 232);
        assert_eq!(main_dark, Rgba::new(255, 255, 255, 255));
        let (_, main_light, _) = toast_ink_set((246, 246, 248), 244);
        assert_eq!(main_light, Rgba::new(28, 30, 34, 255));
    }

    #[test]
    fn redpacket_marker_only() {
        assert!(is_redpacket("某人: [微信红包]恭喜发财"));
        assert!(!is_redpacket("领取了你的红包"));
        assert!(!is_redpacket(""));
    }

    #[test]
    fn offscreen_render_shapes_and_sizes() {
        let s = 1.0;
        let (bg, nw, nh, a) = render_normal_full("文件传输助手", "这是一条普通消息弹窗测试", None, None, s);
        assert_eq!((nw, nh, a), (380, 110, 232));
        assert_eq!((bg.width, bg.height), (432, 162));
        assert!(bg.data.iter().skip(3).step_by(4).any(|&v| v > 0));

        let (rp, _, _, rpa) = render_redpacket_full("无畏契约", "精灵:[微信红包]恭喜发财大吉大利", s);
        assert_eq!(rpa, 255);
        assert_eq!((rp.width, rp.height), (432, 162));

        let (himg, _, _, _) = render_hint_full(1.0);
        assert_eq!((himg.width, himg.height), (432, 162));

        let (bg15, _, _, _) = render_normal_full("测试", "内容", Some((0x14, 0xB8, 0xA6)), Some(255), 1.5);
        assert_eq!((bg15.width, bg15.height), ((570 + 78) as u32, (165 + 78) as u32));
    }

    #[test]
    fn cached_bg_matches_uncached_reference_pixel_for_pixel() {
        for (s, title, body, col, alp) in [
            (1.0f32, "张三 (3)", "普通消息缓存命中测试 🎉", None, None),
            (1.0f32, "张三 (3)", "普通消息缓存命中测试 🎉", None, None),
            (1.5f32, "李四", "1.5x 尺度底板缓存", Some((30, 60, 90)), Some(210)),
            (1.0f32, "自定义", "颜色A", Some((11, 22, 33)), Some(200)),
            (1.0f32, "自定义", "颜色B", Some((44, 55, 66)), Some(200)),
            (1.0f32, "自定义", "颜色C", Some((77, 88, 99)), Some(200)),
            (1.0f32, "自定义", "颜色D", Some((110, 120, 130)), Some(200)),
            (1.0f32, "自定义", "颜色E", Some((140, 150, 160)), Some(200)),
            (1.0f32, "自定义", "颜色F", Some((170, 180, 190)), Some(200)),
            (1.0f32, "自定义", "颜色G", Some((200, 210, 220)), Some(200)),
            // 超过 8 条缓存上限后重取第一条（触发 LRU 淘汰再重建）
            (1.5f32, "李四", "1.5x 尺度底板缓存", Some((30, 60, 90)), Some(210)),
        ] {
            let s_scale = s;
            let nw = (NOTIFY_W * s_scale) as i32;
            let nh = (NOTIFY_H * s_scale) as i32;
            let tk = settings::current_theme();
            let rgb = col.unwrap_or(tk.toast);
            let a_val = alp.unwrap_or(tk.toast_a);
            let (got, _, _, _) = render_normal_full(title, body, col, alp, s_scale);
            let (mut bg_ref, _) = render_solid_bg(nw, nh, s_scale, rgb, a_val);
            bg_ref.apply_fade(scale_px(GLASS_FADE, s_scale) as u32);
            let ink = toast_ink_set(rgb, a_val);
            let txt_ref = render_toast_text(nw, nh, s_scale, title, body, Some(ink));
            blit_at(&mut bg_ref, &txt_ref, 0, 0);
            assert_eq!(got.data, bg_ref.data, "normal cached bg differs at s={s_scale}");
        }

        // 红包底板缓存与未缓存参考对比（连续两次覆盖缓存命中路径）
        for s in [1.0f32, 1.5f32] {
            for _ in 0..2 {
                let nw = (380.0 * s) as i32;
                let nh = (110.0 * s) as i32;
                let (got, _, _, _) = render_redpacket_full("无畏契约(1)", "精灵:[微信红包]恭喜发财", s);
                let (mut ref_bg, _) = render_redpacket_bg(nw, nh, s);
                ref_bg.apply_fade(scale_px(GLASS_FADE, s) as u32);
                let txt_ref = render_redpacket_text(nw, nh, s, "无畏契约(1)", "精灵:[微信红包]恭喜发财");
                blit_at(&mut ref_bg, &txt_ref, 0, 0);
                assert_eq!(got.data, ref_bg.data, "redpacket cached bg differs at s={s}");
            }
        }

        // 常驻提醒底板缓存对比
        let s = 1.0f32;
        let nw = (NOTIFY_W * s) as i32;
        let nh = (NOTIFY_H * s) as i32;
        let (hg, _, _, _) = render_hint_full(s);
        let (mut hr, _) = render_solid_bg(nw, nh, s, PANEL_SOLID, NT_ALPHA);
        hr.apply_fade(scale_px(GLASS_FADE, s) as u32);
        let htxt = render_hint_text(nw, nh, s);
        blit_at(&mut hr, &htxt, 0, 0);
        assert_eq!(hg.data, hr.data);
    }

    #[test]
    fn bench_cached_toast_when_env_set() {
        if std::env::var("WCN_BENCH_TOAST").ok().as_deref() != Some("1") {
            return;
        }
        let s = 1.5f32;
        // 预热字形与缓存
        let _ = render_normal_full("张三(3)", "这是一条普通消息弹窗测试 [微笑]", None, None, s);
        let _ = render_redpacket_full("无畏契约(1)", "精灵:[微信红包]恭喜发财大吉大利", s);
        let t0 = std::time::Instant::now();
        for i in 0..20 {
            let _ = render_normal_full(&format!("张三({})", i % 5 + 1), &format!("普通消息内容第 {} 条 [微笑]", i), None, None, s);
        }
        let norm_cached = t0.elapsed().as_secs_f64() * 1000.0 / 20.0;
        let t1 = std::time::Instant::now();
        for i in 0..20 {
            let _ = render_redpacket_full(&format!("好友{}(1)", i), "精灵:[微信红包]恭喜发财大吉大利", s);
        }
        let rp_cached = t1.elapsed().as_secs_f64() * 1000.0 / 20.0;
        // 强制绕过缓存直算底板（仅基准对比用）
        let t2 = std::time::Instant::now();
        for i in 0..10 {
            let nw = (NOTIFY_W * s) as i32;
            let nh = (NOTIFY_H * s) as i32;
            let tk = settings::current_theme();
            let (mut bg, _) = render_solid_bg(nw, nh, s, tk.toast, tk.toast_a);
            bg.apply_fade(scale_px(GLASS_FADE, s) as u32);
            let txt = render_toast_text(nw, nh, s, &format!("张三({})", i), "普通消息内容第 i 条 [微笑]", Some(toast_ink_set(tk.toast, tk.toast_a)));
            blit_at(&mut bg, &txt, 0, 0);
        }
        let norm_uncached = t2.elapsed().as_secs_f64() * 1000.0 / 10.0;
        println!("BENCH normal_uncached={norm_uncached:.2}ms normal_cached={norm_cached:.2}ms redpacket_cached={rp_cached:.2}ms");
    }

    #[test]
    fn dump_toast_previews_when_env_set() {
        let Ok(dir) = std::env::var("WCN_PREVIEW_DIR") else { return };
        std::fs::create_dir_all(&dir).unwrap();
        let (a, _, _, _) = render_normal_full("张三 (3)", "这是一条普通消息弹窗测试 [微笑]", None, None, 1.0);
        a.save_png(&std::path::Path::new(&dir).join("toast_normal.png")).unwrap();
        let (b, _, _, _) = render_redpacket_full("无畏契约(1)", "精灵:[微信红包]恭喜发财大吉大利", 1.0);
        b.save_png(&std::path::Path::new(&dir).join("toast_red.png")).unwrap();
        let (c, _, _, _) = render_hint_full(1.0);
        c.save_png(&std::path::Path::new(&dir).join("toast_hint.png")).unwrap();
        let (d, _, _, _) = render_normal_full("浅色底深字测试", "自定义浅色弹窗底自动适配深字色", Some((246,246,248)), Some(244), 1.0);
        d.save_png(&std::path::Path::new(&dir).join("toast_light.png")).unwrap();
        let (t, _, _, _) = render_normal_full("WeChatNotifier", "这是一条测试弹窗", None, None, 1.0);
        t.save_png(&std::path::Path::new(&dir).join("toast_test.png")).unwrap();
        let (e, _, _, _) = render_normal_full("张三 🎉", "收到红包 🧧 恭喜发财", None, None, 1.0);
        e.save_png(&std::path::Path::new(&dir).join("toast_emoji.png")).unwrap();
    }
}
