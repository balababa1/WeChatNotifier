//! 通用 2D 绘制与颜色/编码辅助（全部基于 `wc_render` 非预乘 RGBA Canvas）。

use std::sync::OnceLock;

use wc_render::canvas::Canvas;
use wc_render::color::Rgba;
use wc_render::geom::RoundedRect;
use wc_render::paint::{fill_shape, stroke_shape};
use wc_render::text::{FontSpec, TextAnchor, TextRenderer};

pub fn pt2px(pt: f32, s: f32) -> f32 {
    (pt * s * 96.0 / 72.0 - 1e-6).ceil().max(1.0)
}

pub fn pt_px_i(pt: f32, s: f32) -> i32 {
    pt2px(pt, s) as i32
}

pub fn scale_px(v: f32, s: f32) -> i32 {
    (v * s).round().max(1.0) as i32
}

pub fn font_pt(pt: f32, s: f32, bold: bool) -> FontSpec {
    FontSpec::yahei(pt2px(pt, s), bold)
}

/// Pillow `anchor="la"`：x 左边界、y 行顶（基线 = y + ascent），`draw_line` 原生语义即如此。
pub fn draw_la(canvas: &mut Canvas, tr: &TextRenderer, text: &str, x: f32, y: f32, spec: &FontSpec, color: Rgba) {
    if !text.is_empty() {
        let _ = tr.draw_line(canvas, text, x, y, spec, color);
    }
}

/// Pillow `anchor="ra"`：右对齐（advance 宽度）+ la 行顶。
pub fn draw_ra(canvas: &mut Canvas, tr: &TextRenderer, text: &str, x_right: f32, y: f32, spec: &FontSpec, color: Rgba) {
    if !text.is_empty() {
        let w = tr.measure(text, spec);
        let _ = tr.draw_line(canvas, text, x_right - w, y, spec, color);
    }
}

pub fn draw_lm(canvas: &mut Canvas, tr: &TextRenderer, text: &str, x: f32, y_mid: f32, spec: &FontSpec, color: Rgba) {
    let _ = tr.draw_anchor(canvas, text, x, y_mid, spec, color, TextAnchor::LeftMiddle);
}

pub fn draw_mm(canvas: &mut Canvas, tr: &TextRenderer, text: &str, x_mid: f32, y_mid: f32, spec: &FontSpec, color: Rgba) {
    let _ = tr.draw_anchor(canvas, text, x_mid, y_mid, spec, color, TextAnchor::CenterMiddle);
}

pub fn draw_rm(canvas: &mut Canvas, tr: &TextRenderer, text: &str, x_right: f32, y_mid: f32, spec: &FontSpec, color: Rgba) {
    let _ = tr.draw_anchor(canvas, text, x_right, y_mid, spec, color, TextAnchor::RightMiddle);
}

pub fn text_width(tr: &TextRenderer, text: &str, spec: &FontSpec) -> f32 {
    tr.measure(text, spec)
}

pub fn ellipsize(tr: &TextRenderer, text: &str, spec: &FontSpec, max_w: f32) -> String {
    if text_width(tr, text, spec) <= max_w {
        return text.to_string();
    }
    let chars: Vec<char> = text.chars().collect();
    let mut n = chars.len();
    while n > 0 {
        let cand: String = chars[..n].iter().collect();
        if text_width(tr, &(cand.clone() + "..."), spec) <= max_w {
            return cand + "...";
        }
        n -= 1;
    }
    String::new()
}

pub fn take_chars(text: &str, n: usize) -> String {
    text.chars().take(n).collect()
}

/// 对齐原版 `_fit_text`：先按 0.5pt 阶梯缩字号（最多降 2pt），仍超宽按 `…` 截断。
pub fn fit_text(tr: &TextRenderer, txt: &str, bold: bool, base_pt: f32, s: f32, max_w: f32) -> (String, FontSpec) {
    if txt.is_empty() {
        return (txt.to_string(), font_pt(base_pt, s, bold));
    }
    let mut size = base_pt;
    while size >= base_pt - 2.0 - 1e-6 {
        let spec = font_pt(size, s, bold);
        if text_width(tr, txt, &spec) <= max_w {
            return (txt.to_string(), spec);
        }
        size -= 0.5;
    }
    let spec = font_pt(base_pt - 2.0, s, bold);
    let chars: Vec<char> = txt.chars().collect();
    let mut n = chars.len();
    while n > 0 {
        let out: String = chars[..n].iter().collect();
        if text_width(tr, &(out.clone() + "…"), &spec) <= max_w {
            return (out + "…", spec);
        }
        n -= 1;
    }
    (txt.to_string(), spec)
}

/// 文字 + 柔和投影（在目标位置偏移 dx/dy 处先铺模糊暗色字层）。
pub fn draw_text_with_shadow(
    canvas: &mut Canvas,
    tr: &TextRenderer,
    text: &str,
    x: f32,
    y: f32,
    spec: &FontSpec,
    color: Rgba,
    anchor: &str,
    dy: f32,
    sigma: f32,
    shadow_a: u8,
) {
    if text.is_empty() {
        return;
    }
    let mut sh = Canvas::new(canvas.width, canvas.height);
    let sc = Rgba::new(10, 12, 30, shadow_a);
    let draw_at = |c: &mut Canvas, xx: f32, yy: f32, col: Rgba| match anchor {
        "lm" => draw_lm(c, tr, text, xx, yy, spec, col),
        "mm" => draw_mm(c, tr, text, xx, yy, spec, col),
        "rm" => draw_rm(c, tr, text, xx, yy, spec, col),
        "ra" => draw_ra(c, tr, text, xx, yy, spec, col),
        _ => draw_la(c, tr, text, xx, yy, spec, col),
    };
    draw_at(&mut sh, x, y + dy, sc);
    sh.blur(sigma);
    blit_at(canvas, &sh, 0, 0);
    draw_at(canvas, x, y, color);
}

pub fn blend_rgba(fill: Rgba, bg: (u8, u8, u8)) -> (u8, u8, u8) {
    let a = (fill.a as f64 / 255.0).clamp(0.0, 1.0);
    (
        (fill.r as f64 * a + bg.0 as f64 * (1.0 - a)).round() as u8,
        (fill.g as f64 * a + bg.1 as f64 * (1.0 - a)).round() as u8,
        (fill.b as f64 * a + bg.2 as f64 * (1.0 - a)).round() as u8,
    )
}

pub fn lum(rgb: (u8, u8, u8)) -> f64 {
    0.299 * rgb.0 as f64 + 0.587 * rgb.1 as f64 + 0.114 * rgb.2 as f64
}

/// 非预乘 RGBA 逐像素覆盖式合成：把 `src` 合成到 `dst` 的 `(ox, oy)` 位置。
pub fn blit_at(dst: &mut Canvas, src: &Canvas, ox: i32, oy: i32) {
    let dw = dst.width as i32;
    let dh = dst.height as i32;
    let sw = src.width as i32;
    let sh = src.height as i32;
    let x0 = ox.max(0);
    let y0 = oy.max(0);
    let x1 = (ox + sw).min(dw);
    let y1 = (oy + sh).min(dh);
    for y in y0..y1 {
        for x in x0..x1 {
            let si = (((y - oy) * sw) + (x - ox)) as usize * 4;
            let sa = src.data[si + 3];
            if sa == 0 {
                continue;
            }
            let di = (y * dw + x) as usize * 4;
            let sr = src.data[si] as f32;
            let sg = src.data[si + 1] as f32;
            let sb = src.data[si + 2] as f32;
            if sa == 255 {
                dst.data[di] = sr as u8;
                dst.data[di + 1] = sg as u8;
                dst.data[di + 2] = sb as u8;
                dst.data[di + 3] = 255;
                continue;
            }
            let a1 = sa as f32 / 255.0;
            let a2 = dst.data[di + 3] as f32 / 255.0;
            let outa = a1 + a2 * (1.0 - a1);
            if outa <= 1e-6 {
                continue;
            }
            let dr = dst.data[di] as f32;
            let dg = dst.data[di + 1] as f32;
            let db = dst.data[di + 2] as f32;
            dst.data[di] = ((sr * a1 + dr * a2 * (1.0 - a1)) / outa).round().clamp(0.0, 255.0) as u8;
            dst.data[di + 1] = ((sg * a1 + dg * a2 * (1.0 - a1)) / outa).round().clamp(0.0, 255.0) as u8;
            dst.data[di + 2] = ((sb * a1 + db * a2 * (1.0 - a1)) / outa).round().clamp(0.0, 255.0) as u8;
            dst.data[di + 3] = (outa * 255.0).round().clamp(0.0, 255.0) as u8;
        }
    }
}

pub fn crop(canvas: &Canvas, x: i32, y: i32, w: u32, h: u32) -> Canvas {
    let mut out = Canvas::new(w, h);
    for yy in 0..h {
        for xx in 0..w {
            let sx = x + xx as i32;
            let sy = y + yy as i32;
            if sx < 0 || sy < 0 || sx >= canvas.width as i32 || sy >= canvas.height as i32 {
                continue;
            }
            let si = (sy as u32 * canvas.width + sx as u32) as usize * 4;
            let di = (yy * w + xx) as usize * 4;
            out.data[di..di + 4].copy_from_slice(&canvas.data[si..si + 4]);
        }
    }
    out
}

/// 预乘感知的双线性缩放（避免半透明边缘黑边）。
pub fn resize_bilinear(src: &Canvas, dw: u32, dh: u32) -> Canvas {
    let mut out = Canvas::new(dw, dh);
    if src.width == 0 || src.height == 0 || dw == 0 || dh == 0 {
        return out;
    }
    let sw = src.width as f32;
    let sh = src.height as f32;
    for y in 0..dh {
        let sy = ((y as f32 + 0.5) * sh / dh as f32 - 0.5).clamp(0.0, sh - 1.0);
        let y0 = sy.floor() as u32;
        let y1 = (y0 + 1).min(src.height - 1);
        let fy = sy - y0 as f32;
        for x in 0..dw {
            let sx = ((x as f32 + 0.5) * sw / dw as f32 - 0.5).clamp(0.0, sw - 1.0);
            let x0 = sx.floor() as u32;
            let x1 = (x0 + 1).min(src.width - 1);
            let fx = sx - x0 as f32;
            let mut acc = [0.0f32; 4]; // r*a, g*a, b*a, a
            let pts = [(x0, y0, (1.0 - fx) * (1.0 - fy)), (x1, y0, fx * (1.0 - fy)), (x0, y1, (1.0 - fx) * fy), (x1, y1, fx * fy)];
            for (px, py, w) in pts {
                let i = (py * src.width + px) as usize * 4;
                let a = src.data[i + 3] as f32 / 255.0;
                acc[0] += src.data[i] as f32 * a * w;
                acc[1] += src.data[i + 1] as f32 * a * w;
                acc[2] += src.data[i + 2] as f32 * a * w;
                acc[3] += a * w;
            }
            let di = (y * dw + x) as usize * 4;
            if acc[3] > 1e-6 {
                out.data[di] = (acc[0] / acc[3]).round().clamp(0.0, 255.0) as u8;
                out.data[di + 1] = (acc[1] / acc[3]).round().clamp(0.0, 255.0) as u8;
                out.data[di + 2] = (acc[2] / acc[3]).round().clamp(0.0, 255.0) as u8;
                out.data[di + 3] = (acc[3] * 255.0).round().clamp(0.0, 255.0) as u8;
            }
        }
    }
    out
}

/// BOX 面积平均下采样（整数倍）。
pub fn downsample_box(src: &Canvas, factor: u32) -> Canvas {
    let factor = factor.max(1);
    let dw = (src.width / factor).max(1);
    let dh = (src.height / factor).max(1);
    let mut out = Canvas::new(dw, dh);
    let n = (factor * factor) as f32;
    for y in 0..dh {
        for x in 0..dw {
            let mut acc = [0.0f32; 4];
            for dy in 0..factor {
                for dx in 0..factor {
                    let sx = (x * factor + dx).min(src.width - 1);
                    let sy = (y * factor + dy).min(src.height - 1);
                    let i = (sy * src.width + sx) as usize * 4;
                    let a = src.data[i + 3] as f32 / 255.0;
                    acc[0] += src.data[i] as f32 * a;
                    acc[1] += src.data[i + 1] as f32 * a;
                    acc[2] += src.data[i + 2] as f32 * a;
                    acc[3] += a;
                }
            }
            let di = (y * dw + x) as usize * 4;
            if acc[3] > 1e-6 {
                out.data[di] = (acc[0] / acc[3]).round().clamp(0.0, 255.0) as u8;
                out.data[di + 1] = (acc[1] / acc[3]).round().clamp(0.0, 255.0) as u8;
                out.data[di + 2] = (acc[2] / acc[3]).round().clamp(0.0, 255.0) as u8;
                out.data[di + 3] = (acc[3] / n * 255.0).round().clamp(0.0, 255.0) as u8;
            }
        }
    }
    out
}

pub fn circle(canvas: &mut Canvas, cx: f32, cy: f32, r: f32, fill: Option<Rgba>, stroke_w: f32, stroke_c: Option<Rgba>) {
    let r = r.max(0.5);
    let rr = RoundedRect::new(cx - r, cy - r, cx + r, cy + r, r);
    if let Some(f) = fill {
        fill_shape(canvas, &rr, &wc_render::paint::Fill::Solid(f));
    }
    if let Some(sc) = stroke_c {
        if stroke_w > 0.0 {
            stroke_shape(canvas, &rr, stroke_w, sc);
        }
    }
}

/// 线段（圆头）抗锯齿绘制。
pub fn segment(canvas: &mut Canvas, x0: f32, y0: f32, x1: f32, y1: f32, width: f32, color: Rgba) {
    if color.a == 0 || width <= 0.0 {
        return;
    }
    let half = width * 0.5;
    let minx = (x0.min(x1) - half - 1.0).floor().max(0.0) as i32;
    let maxx = (x0.max(x1) + half + 1.0).ceil().min(canvas.width as f32 - 1.0) as i32;
    let miny = (y0.min(y1) - half - 1.0).floor().max(0.0) as i32;
    let maxy = (y0.max(y1) + half + 1.0).ceil().min(canvas.height as f32 - 1.0) as i32;
    let vx = x1 - x0;
    let vy = y1 - y0;
    let len2 = (vx * vx + vy * vy).max(1e-6);
    for y in miny..=maxy {
        for x in minx..=maxx {
            let px = x as f32 + 0.5;
            let py = y as f32 + 0.5;
            let t = (((px - x0) * vx + (py - y0) * vy) / len2).clamp(0.0, 1.0);
            let dx = px - (x0 + t * vx);
            let dy = py - (y0 + t * vy);
            let d = (dx * dx + dy * dy).sqrt();
            let cov = (half + 0.5 - d).clamp(0.0, 1.0);
            if cov > 0.0 {
                let c = Rgba::new(color.r, color.g, color.b, (color.a as f32 * cov).round() as u8);
                canvas.blend_pixel(((y as u32 * canvas.width + x as u32) as usize) * 4, c);
            }
        }
    }
}

pub fn checkerboard(canvas: &mut Canvas, x0: i32, y0: i32, w: i32, h: i32, cell: i32, c1: Rgba, c2: Rgba, radius: f32) {
    let cell = cell.max(1);
    let mut mask_canvas = Canvas::new(w.max(1) as u32, h.max(1) as u32);
    for y in 0..h {
        for x in 0..w {
            let odd = ((x / cell) + (y / cell)) % 2 == 1;
            let c = if odd { c2 } else { c1 };
            let i = (y as u32 * mask_canvas.width + x as u32) as usize * 4;
            mask_canvas.data[i..i + 4].copy_from_slice(&c.to_array());
        }
    }
    if radius > 0.0 {
        let rr = RoundedRect::new(0.0, 0.0, w as f32, h as f32, radius);
        let cov = rr.coverage_map(w.max(1) as u32, h.max(1) as u32);
        for i in 0..(w.max(1) as usize * h.max(1) as usize) {
            mask_canvas.data[i * 4 + 3] = ((mask_canvas.data[i * 4 + 3] as f32 * cov[i]) as u8).min(255);
        }
    }
    blit_at(canvas, &mask_canvas, x0, y0);
}

/// 仅绘制棋盘格并在其上叠半透明色。
pub fn alpha_tile(canvas: &mut Canvas, x0: i32, y0: i32, w: i32, h: i32, cell: i32, color: Rgba, radius: f32) {
    checkerboard(canvas, x0, y0, w, h, cell, Rgba::new(230, 230, 230, 255), Rgba::new(195, 195, 195, 255), radius);
    if color.a > 0 {
        let rr = RoundedRect::new(x0 as f32, y0 as f32, (x0 + w) as f32, (y0 + h) as f32, radius);
        fill_shape(canvas, &rr, &wc_render::paint::Fill::Solid(color));
    }
}

pub fn hsv_to_rgb(h: f32, s: f32, v: f32) -> (u8, u8, u8) {
    let h = h.rem_euclid(1.0);
    let s = s.clamp(0.0, 1.0);
    let v = v.clamp(0.0, 1.0);
    if s <= 1e-6 {
        let g = (v * 255.0).round() as u8;
        return (g, g, g);
    }
    let hp = h * 6.0;
    let i = hp.floor() as i32 % 6;
    let f = hp - hp.floor();
    let p = v * (1.0 - s);
    let q = v * (1.0 - s * f);
    let t = v * (1.0 - s * (1.0 - f));
    let (r, g, b) = match i {
        0 => (v, t, p),
        1 => (q, v, p),
        2 => (p, v, t),
        3 => (p, q, v),
        4 => (t, p, v),
        _ => (v, p, q),
    };
    ((r * 255.0).round() as u8, (g * 255.0).round() as u8, (b * 255.0).round() as u8)
}

pub fn rgb_to_hsv(rgb: (u8, u8, u8)) -> (f32, f32, f32) {
    let r = rgb.0 as f32 / 255.0;
    let g = rgb.1 as f32 / 255.0;
    let b = rgb.2 as f32 / 255.0;
    let max = r.max(g).max(b);
    let min = r.min(g).min(b);
    let d = max - min;
    let v = max;
    let s = if max <= 1e-6 { 0.0 } else { d / max };
    let h = if d <= 1e-6 {
        0.0
    } else if (max - r).abs() < 1e-6 {
        ((g - b) / d).rem_euclid(6.0) / 6.0
    } else if (max - g).abs() < 1e-6 {
        ((b - r) / d + 2.0) / 6.0
    } else {
        ((r - g) / d + 4.0) / 6.0
    };
    (h, s, v)
}

pub fn hex_of(rgb: (u8, u8, u8)) -> String {
    format!("#{:02X}{:02X}{:02X}", rgb.0, rgb.1, rgb.2)
}

pub fn hex_to_rgb(s: &str) -> Option<(u8, u8, u8)> {
    let t = s.trim().trim_start_matches('#');
    if t.len() != 6 {
        return None;
    }
    let r = u8::from_str_radix(&t[0..2], 16).ok()?;
    let g = u8::from_str_radix(&t[2..4], 16).ok()?;
    let b = u8::from_str_radix(&t[4..6], 16).ok()?;
    Some((r, g, b))
}

pub fn b64_decode(s: &str) -> Result<Vec<u8>, String> {
    let mut out = Vec::with_capacity(s.len() * 3 / 4);
    let mut acc = 0u32;
    let mut bits = 0u32;
    for b in s.bytes() {
        if b.is_ascii_whitespace() || b == b'=' {
            continue;
        }
        let v = match b {
            b'A'..=b'Z' => b - b'A',
            b'a'..=b'z' => b - b'a' + 26,
            b'0'..=b'9' => b - b'0' + 52,
            b'+' | b'-' => 62,
            b'/' | b'_' => 63,
            _ => return Err(format!("非法 base64 字符: {}", b as char)),
        };
        acc = (acc << 6) | v as u32;
        bits += 6;
        if bits >= 8 {
            bits -= 8;
            out.push(((acc >> bits) & 0xFF) as u8);
        }
    }
    Ok(out)
}

#[link(name = "user32")]
extern "system" {
    fn GetDC(hwnd: isize) -> isize;
    fn ReleaseDC(hwnd: isize, hdc: isize) -> i32;
    fn GetSystemMetrics(n: i32) -> i32;
}
#[link(name = "gdi32")]
extern "system" {
    fn GetDeviceCaps(hdc: isize, index: i32) -> i32;
}

pub fn screen_size() -> (i32, i32) {
    unsafe { (GetSystemMetrics(0).max(1), GetSystemMetrics(1).max(1)) }
}

pub fn display_scale() -> f32 {
    static CACHE: OnceLock<f32> = OnceLock::new();
    *CACHE.get_or_init(|| unsafe {
        let hdc = GetDC(0);
        if hdc == 0 {
            return 1.0;
        }
        let dpi = GetDeviceCaps(hdc, 88);
        ReleaseDC(0, hdc);
        if dpi > 0 { (dpi as f32 / 96.0).clamp(0.5, 2.0) } else { 1.0 }
    })
}

/// 修改像素 RGB（保留原 alpha）并做水平/垂直渐变。
pub fn vertical_gradient(canvas: &mut Canvas, x0: i32, y0: i32, w: i32, h: i32, top: (u8, u8, u8), bot: (u8, u8, u8)) {
    if w <= 0 || h <= 0 {
        return;
    }
    for yy in 0..h {
        let t = yy as f32 / (h.saturating_sub(1)).max(1) as f32;
        let r = (top.0 as f32 + (bot.0 as f32 - top.0 as f32) * t).round() as u8;
        let g = (top.1 as f32 + (bot.1 as f32 - top.1 as f32) * t).round() as u8;
        let b = (top.2 as f32 + (bot.2 as f32 - top.2 as f32) * t).round() as u8;
        for xx in 0..w {
            let px = x0 + xx;
            let py = y0 + yy;
            if px >= 0 && py >= 0 && px < canvas.width as i32 && py < canvas.height as i32 {
                let i = (py as u32 * canvas.width + px as u32) as usize * 4;
                canvas.data[i] = r;
                canvas.data[i + 1] = g;
                canvas.data[i + 2] = b;
                canvas.data[i + 3] = 255;
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn pt2px_monotonic() {
        let a = pt2px(11.5, 1.0);
        let b = pt2px(11.0, 1.0);
        assert!(a > b);
        assert_eq!(pt2px(12.0, 1.0), 16.0);
    }

    #[test]
    fn hsv_rgb_roundtrip() {
        let c = (200, 120, 50);
        let (h, s, v) = rgb_to_hsv(c);
        let c2 = hsv_to_rgb(h, s, v);
        assert!((c.0 as i32 - c2.0 as i32).abs() <= 2);
        assert!((c.1 as i32 - c2.1 as i32).abs() <= 2);
        assert!((c.2 as i32 - c2.2 as i32).abs() <= 2);
    }

    #[test]
    fn b64_matches_github_content_shape() {
        let data = br#"{"version":"0.4.1"}"#;
        // 用 Python 已知 base64 常量核对
        let enc = "eyJ2ZXJzaW9uIjoiMC40LjEifQ==";
        assert_eq!(b64_decode(enc).unwrap(), data);
    }

    #[test]
    fn hex_roundtrip() {
        assert_eq!(hex_of(hex_to_rgb("#14B8A6").unwrap()), "#14B8A6");
        assert!(hex_to_rgb("#12345").is_none());
    }
}
