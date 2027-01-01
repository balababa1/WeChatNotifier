//! 控制面板**控件静态层**：只有形状与颜色，没有事件、状态机或业务逻辑。
//!
//! 覆盖范围（对齐 `assets/01-panel.png`）：
//! - 底部白色「发送一条测试弹窗」胶囊底板（浅色安全区 + 1px 描边）
//! - 底部主圆形按钮（橙色底 + 电源符号）
//! - 页脚两枚胶囊链接底板（GitHub / 检测更新）
//! - 三个开关的轨道与滑块（微信自动登录 / 托盘图标 / 开机自启）
//! - 停留时间橙色圆形色块（数值由文字层画）
//! - 深色 / 浅色分段控件（轨道 + 选中胶囊）
//! - 修改弹窗颜色胶囊（左侧圆形色块 + 右侧下拉箭头）
//! - 标题行右上角关闭按钮（圆底 + 叉号）
//!
//! 口径约定：
//! - 坐标一律是**内容区坐标**（与 `panel_content::TextItem` 完全一致），
//!   平移到画布的位置由本模块统一加 `PANEL_X0 / PANEL_Y0`；
//! - 所有尺寸与颜色取自 `theme.rs`，本模块不出现魔法数；
//! - 超采样与文字层一致：按 `scale * ss` 放大绘制后 `downsample_box` 还原；
//! - `render-panel` 的既有命令行参数语义不变，`--content` 现在表示
//!   「玻璃静态层 + 文字层 + 控件静态层」。

use crate::canvas::Canvas;
use crate::color::Rgba;
use crate::geom::RoundedRect;
use crate::panel::PanelOptions;
use crate::panel_content::{downsample_box, panel_ghost_width, PanelContent};
use crate::text::TextRenderer;
use crate::theme;

/// 渲染控件静态层（透明底），尺寸 = 面板画布（1x）。
pub fn render_panel_controls_layer(
    opts: &PanelOptions,
    c: &PanelContent,
    ss: u32,
) -> Option<Canvas> {
    let ss = ss.max(1);
    let k = opts.scale.max(1e-6) * ss as f32;
    let (w, h) = opts.canvas_size();
    let ghost_w = {
        let tr = TextRenderer::new().ok()?;
        panel_ghost_width(&tr, opts, c)
    };
    let mut big = Canvas::new(w * ss, h * ss);
    paint_controls(&mut big, k, c, ghost_w);
    Some(downsample_controls(&big, ss))
}

/// 控件层下采样：由 `WC_PANEL_CDS` 选择 `box`（缺省）/`lanczos`。
///
/// 原版把形状与文字画在同一张 `PANEL_SS` 倍画布上，最后统一 LANCZOS 下采样；
/// 该开关用于复现原版滤波，验证控件边缘的灰阶分布。
fn downsample_controls(src: &Canvas, factor: u32) -> Canvas {
    let sel = std::env::var("WC_PANEL_CDS").unwrap_or_default();
    if sel.eq_ignore_ascii_case("lanczos") {
        crate::panel_content::downsample_lanczos(src, factor)
    } else {
        downsample_box(src, factor)
    }
}

// ---------------------------------------------------------------------------
// 坐标映射
// ---------------------------------------------------------------------------

/// 内容区坐标 → 超采样画布坐标。
fn cx(x: f32, k: f32) -> f32 {
    (theme::PANEL_X0 + x) * k
}

fn cy(y: f32, k: f32) -> f32 {
    (theme::PANEL_Y0 + y) * k
}

/// 颜色线性插值（t = 0 取 a，t = 1 取 b）。
fn mix(a: Rgba, b: Rgba, t: f32) -> Rgba {
    let t = t.clamp(0.0, 1.0);
    let lerp = |p: u8, q: u8| (p as f32 + (q as f32 - p as f32) * t).round() as u8;
    Rgba::new(lerp(a.r, b.r), lerp(a.g, b.g), lerp(a.b, b.b), lerp(a.a, b.a))
}

// ---------------------------------------------------------------------------
// 基础绘制：把局部覆盖率缓冲混入画布
// ---------------------------------------------------------------------------

fn bbox_of(
    canvas: &Canvas,
    x0: f32,
    y0: f32,
    x1: f32,
    y1: f32,
    pad: f32,
) -> Option<(i32, i32, u32, u32)> {
    let cw = canvas.width as i32;
    let ch = canvas.height as i32;
    let bx = ((x0 - pad).floor() as i32).clamp(0, cw);
    let by = ((y0 - pad).floor() as i32).clamp(0, ch);
    let ex = ((x1 + pad).ceil() as i32).clamp(0, cw);
    let ey = ((y1 + pad).ceil() as i32).clamp(0, ch);
    if ex <= bx || ey <= by {
        return None;
    }
    Some((bx, by, (ex - bx) as u32, (ey - by) as u32))
}

fn blit(canvas: &mut Canvas, bx: i32, by: i32, bw: u32, bh: u32, cov: &[f32], color: Rgba) {
    let cw = canvas.width as i32;
    let ch = canvas.height as i32;
    for yy in 0..bh as i32 {
        let y = by + yy;
        if y < 0 || y >= ch {
            continue;
        }
        for xx in 0..bw as i32 {
            let x = bx + xx;
            if x < 0 || x >= cw {
                continue;
            }
            let c = cov[(yy as u32 * bw + xx as u32) as usize];
            if c <= 0.0 {
                continue;
            }
            let a = (color.a as f32 * c).round().clamp(0.0, 255.0) as u8;
            if a == 0 {
                continue;
            }
            let idx = ((y * cw + x) * 4) as usize;
            canvas.blend_pixel(idx, Rgba::new(color.r, color.g, color.b, a));
        }
    }
}

/// 实心圆角矩形（画布坐标）。
fn fill_round(canvas: &mut Canvas, x0: f32, y0: f32, x1: f32, y1: f32, radius: f32, color: Rgba) {
    let Some((bx, by, bw, bh)) = bbox_of(canvas, x0, y0, x1, y1, 1.0) else {
        return;
    };
    let local = RoundedRect::new(
        x0 - bx as f32,
        y0 - by as f32,
        x1 - bx as f32,
        y1 - by as f32,
        radius,
    );
    let cov = local.coverage_map(bw, bh);
    blit(canvas, bx, by, bw, bh, &cov, color);
}

/// 圆角矩形描边（画布坐标，描边居中于边界）。
fn stroke_round(
    canvas: &mut Canvas,
    x0: f32,
    y0: f32,
    x1: f32,
    y1: f32,
    radius: f32,
    width: f32,
    color: Rgba,
) {
    let pad = width + 1.0;
    let Some((bx, by, bw, bh)) = bbox_of(canvas, x0, y0, x1, y1, pad) else {
        return;
    };
    let local = RoundedRect::new(
        x0 - bx as f32,
        y0 - by as f32,
        x1 - bx as f32,
        y1 - by as f32,
        radius,
    );
    let cov = local.stroke_coverage(bw, bh, width);
    blit(canvas, bx, by, bw, bh, &cov, color);
}

/// 实心 + 描边（一次调用完成底板）。
fn plate(
    canvas: &mut Canvas,
    x0: f32,
    y0: f32,
    x1: f32,
    y1: f32,
    radius: f32,
    fill: Rgba,
    line: Rgba,
    line_w: f32,
) {
    fill_round(canvas, x0, y0, x1, y1, radius, fill);
    if line.a > 0 {
        // 描边向内收半个线宽，避免视觉上把底板撑大 1px
        let inset = line_w / 2.0;
        stroke_round(
            canvas,
            x0 + inset,
            y0 + inset,
            x1 - inset,
            y1 - inset,
            (radius - inset).max(0.0),
            line_w,
            line,
        );
    }
}

/// 实心圆。
fn fill_circle(canvas: &mut Canvas, cx0: f32, cy0: f32, r: f32, color: Rgba) {
    fill_round(canvas, cx0 - r, cy0 - r, cx0 + r, cy0 + r, r, color);
}

/// 线段（端点为中心线），带 1px 抗锯齿。
fn line(canvas: &mut Canvas, x0: f32, y0: f32, x1: f32, y1: f32, width: f32, color: Rgba) {
    let pad = width / 2.0 + 2.0;
    let (ax, ay) = (x0.min(x1) - pad, y0.min(y1) - pad);
    let (bx, by) = (x0.max(x1) + pad, y0.max(y1) + pad);
    let Some((ox, oy, bw, bh)) = bbox_of(canvas, ax, ay, bx, by, 0.0) else {
        return;
    };
    let half = width / 2.0;
    let (vx, vy) = (x1 - x0, y1 - y0);
    let len2 = (vx * vx + vy * vy).max(1e-6);
    let mut cov = vec![0.0f32; (bw * bh) as usize];
    for yy in 0..bh {
        for xx in 0..bw {
            let px = ox as f32 + xx as f32 + 0.5;
            let py = oy as f32 + yy as f32 + 0.5;
            let t = (((px - x0) * vx + (py - y0) * vy) / len2).clamp(0.0, 1.0);
            let dx = px - (x0 + vx * t);
            let dy = py - (y0 + vy * t);
            let d = (dx * dx + dy * dy).sqrt();
            // 覆盖率 = 距离阈值内的软过渡
            let c = (half + 0.5 - d).clamp(0.0, 1.0);
            cov[(yy * bw + xx) as usize] = c;
        }
    }
    blit(canvas, ox, oy, bw, bh, &cov, color);
}

/// 圆弧（角度制，0° = 正右、顺时针增大；用于电源符号的开口圆环）。
#[allow(clippy::too_many_arguments)]
fn arc(
    canvas: &mut Canvas,
    cx0: f32,
    cy0: f32,
    r: f32,
    width: f32,
    start_deg: f32,
    end_deg: f32,
    color: Rgba,
) {
    let pad = width / 2.0 + 2.0;
    let Some((ox, oy, bw, bh)) =
        bbox_of(canvas, cx0 - r, cy0 - r, cx0 + r, cy0 + r, pad)
    else {
        return;
    };
    let half = width / 2.0;
    let norm = |a: f32| ((a % 360.0) + 360.0) % 360.0;
    let (s, e) = (norm(start_deg), norm(end_deg));
    let mut cov = vec![0.0f32; (bw * bh) as usize];
    for yy in 0..bh {
        for xx in 0..bw {
            let px = ox as f32 + xx as f32 + 0.5;
            let py = oy as f32 + yy as f32 + 0.5;
            let (dx, dy) = (px - cx0, py - cy0);
            let d = (dx * dx + dy * dy).sqrt();
            let radial = (half + 0.5 - (d - r).abs()).clamp(0.0, 1.0);
            if radial <= 0.0 {
                continue;
            }
            let ang = norm(dy.atan2(dx).to_degrees());
            let in_sweep = if s <= e {
                ang >= s && ang <= e
            } else {
                ang >= s || ang <= e
            };
            if in_sweep {
                cov[(yy * bw + xx) as usize] = radial;
            }
        }
    }
    blit(canvas, ox, oy, bw, bh, &cov, color);
}

// ---------------------------------------------------------------------------
// 各控件
// ---------------------------------------------------------------------------

/// 底部白色「发送一条测试弹窗」胶囊底板（浅色安全区，深色文字由文字层画）。
fn ghost_capsule(canvas: &mut Canvas, k: f32, ghost_w: f32) {
    // 参考图胶囊比「文字墨迹 + 2×PADX」窄 1px，绘制时四边内收 1px 对齐实拍边缘
    let (x0, y0) = (theme::PANEL_GHOST_X + 1.0, theme::PANEL_GHOST_Y + 1.0);
    let (x1, y1) = (x0 + ghost_w - 2.0, y0 + theme::PANEL_GHOST_H - 2.0);
    plate(
        canvas,
        cx(x0, k),
        cy(y0, k),
        cx(x1, k),
        cy(y1, k),
        (y1 - y0) / 2.0 * k,
        theme::PANEL_GHOST_FILL,
        theme::PANEL_GHOST_LINE,
        theme::PANEL_LINE_W * k,
    );
}

/// 底部主圆形按钮 + 电源符号。
fn primary_button(canvas: &mut Canvas, k: f32) {
    let d = theme::PANEL_PRIMARY_D;
    let (x0, y0) = (theme::PANEL_PRIMARY_X, theme::PANEL_PRIMARY_Y);
    let (bcx, bcy) = (cx(x0 + d / 2.0, k), cy(y0 + d / 2.0, k));
    let r = d / 2.0 * k;
    fill_circle(canvas, bcx, bcy, r, theme::PANEL_ACCENT);
    // 电源符号按 48px 基准直径等比缩放
    let u = k * (d / theme::PANEL_POWER_BASE);
    let stroke = theme::PANEL_POWER_STROKE * u;
    let ring = theme::PANEL_POWER_RING_R * u;
    // 开口圆环：缺口朝上（-59.3° → 239.3° 顺时针）
    arc(
        canvas,
        bcx,
        bcy + theme::PANEL_POWER_RING_DY * u,
        ring,
        stroke,
        theme::PANEL_POWER_ARC_START,
        theme::PANEL_POWER_ARC_END,
        theme::PANEL_ACCENT_INK,
    );
    // 竖笔
    let stem = theme::PANEL_POWER_STEM_LEN * u;
    let top = bcy + theme::PANEL_POWER_RING_DY * u - ring - theme::PANEL_POWER_STEM_TOP_PAD * u;
    line(
        canvas,
        bcx,
        top,
        bcx,
        top + stem,
        stroke,
        theme::PANEL_ACCENT_INK,
    );
}

/// 页脚两枚胶囊链接底板。
fn foot_links(canvas: &mut Canvas, k: f32, ghost_w: f32) {
    let link_w = (ghost_w - theme::PANEL_LINK_GAP) / 2.0;
    let y0 = theme::PANEL_GHOST_Y + theme::PANEL_GHOST_H + theme::PANEL_FOOT_GAP;
    for i in 0..2 {
        let x0 = theme::PANEL_GHOST_X + i as f32 * (link_w + theme::PANEL_LINK_GAP);
        plate(
            canvas,
            cx(x0, k),
            cy(y0, k),
            cx(x0 + link_w, k),
            cy(y0 + theme::PANEL_LINK_H, k),
            theme::PANEL_LINK_H / 2.0 * k,
            theme::PANEL_FOOT_FILL,
            theme::PANEL_FOOT_LINE,
            theme::PANEL_FOOT_LINE_W * k,
        );
    }
}

/// 一个开关（轨道 + 滑块），on 决定滑块位置与轨道色调。
fn switch(canvas: &mut Canvas, k: f32, row_y: f32, on: bool) {
    let (x0, h) = (theme::PANEL_SW_X, theme::PANEL_SW_H);
    let w = theme::PANEL_SW_W;
    let y0 = row_y - h / 2.0;
    let track = if on {
        theme::PANEL_ACCENT
    } else {
        mix(theme::PANEL_SW_TRACK_OFF, theme::PANEL_ACCENT, 0.0)
    };
    plate(
        canvas,
        cx(x0, k),
        cy(y0, k),
        cx(x0 + w, k),
        cy(y0 + h, k),
        h / 2.0 * k,
        track,
        theme::PANEL_SW_TRACK_LINE,
        theme::PANEL_LINE_W * k,
    );
    // 滑块：开启靠右，关闭靠左
    let kd = theme::PANEL_SW_KNOB_D;
    let pad = theme::PANEL_SW_KNOB_PAD;
    let kx = if on { x0 + w - pad - kd } else { x0 + pad };
    let ky = y0 + pad;
    fill_circle(
        canvas,
        cx(kx + kd / 2.0, k),
        cy(ky + kd / 2.0, k),
        kd / 2.0 * k,
        theme::PANEL_SW_KNOB,
    );
    if !on {
        stroke_round(
            canvas,
            cx(kx, k),
            cy(ky, k),
            cx(kx + kd, k),
            cy(ky + kd, k),
            kd / 2.0 * k,
            theme::PANEL_LINE_W * k,
            theme::PANEL_SW_KNOB_LINE,
        );
    }
}

/// 三个开关。
fn switches(canvas: &mut Canvas, k: f32, c: &PanelContent) {
    switch(canvas, k, theme::PANEL_ROW_LOGIN_Y, c.login_on);
    switch(canvas, k, theme::PANEL_ROW_TRAY_Y, c.tray_on);
    switch(canvas, k, theme::PANEL_ROW_BOOT_Y, c.boot_on);
}

/// 停留时间橙色圆形色块（数值文字在文字层）。
fn duration_cap(canvas: &mut Canvas, k: f32) {
    let d = theme::PANEL_DUR_CAP_W;
    let (x0, y0) = (theme::PANEL_DUR_CAP_X, theme::PANEL_ROW_DURATION_Y - d / 2.0);
    // 参考图色块外径 28px：填充半径内让 0.5px，描边完全压在外径之内
    fill_circle(
        canvas,
        cx(x0 + d / 2.0, k),
        cy(y0 + d / 2.0, k),
        (d / 2.0 - theme::PANEL_LINE_W / 2.0) * k,
        theme::PANEL_ACCENT,
    );
    stroke_round(
        canvas,
        cx(x0 + theme::PANEL_LINE_W / 2.0, k),
        cy(y0 + theme::PANEL_LINE_W / 2.0, k),
        cx(x0 + d - theme::PANEL_LINE_W / 2.0, k),
        cy(y0 + d - theme::PANEL_LINE_W / 2.0, k),
        (d - theme::PANEL_LINE_W) / 2.0 * k,
        theme::PANEL_LINE_W * k,
        theme::PANEL_DUR_CAP_LINE,
    );
}

/// 深色 / 浅色分段控件：轨道 + 选中项胶囊。
fn segmented(canvas: &mut Canvas, k: f32, dark: bool) {
    let (x0, y0) = (theme::PANEL_SEG_X, theme::PANEL_SEG_Y);
    let (w, h) = (theme::PANEL_SEG_W, theme::PANEL_SEG_H);
    plate(
        canvas,
        cx(x0, k),
        cy(y0, k),
        cx(x0 + w, k),
        cy(y0 + h, k),
        theme::PANEL_SEG_H / 2.0 * k,
        theme::PANEL_SEG_TRACK,
        theme::PANEL_SEG_LINE,
        theme::PANEL_LINE_W * k,
    );
    let pw = theme::PANEL_SEG_PILL_W;
    let ph = h - theme::PANEL_SEG_PAD * 2.0;
    let px0 = if dark {
        x0 + theme::PANEL_SEG_PAD
    } else {
        x0 + theme::PANEL_SEG_PAD + pw
    };
    let py0 = y0 + theme::PANEL_SEG_PAD;
    fill_round(
        canvas,
        cx(px0, k),
        cy(py0, k),
        cx(px0 + pw, k),
        cy(py0 + ph, k),
        (theme::PANEL_SEG_H - theme::PANEL_SEG_PAD * 2.0) / 2.0 * k,
        theme::PANEL_ACCENT,
    );
}

/// 修改弹窗颜色胶囊：圆底色块 + 下拉箭头。
fn color_capsule(canvas: &mut Canvas, k: f32, c: &PanelContent) {
    let (x0, h) = (theme::PANEL_RGB_X, theme::PANEL_RGB_H);
    let w = theme::PANEL_RGB_W;
    let y0 = theme::PANEL_ROW_COLOR_Y - h / 2.0;
    plate(
        canvas,
        cx(x0, k),
        cy(y0, k),
        cx(x0 + w, k),
        cy(y0 + h, k),
        h / 2.0 * k,
        theme::PANEL_RGB_FILL,
        theme::PANEL_FOOT_LINE,
        theme::PANEL_LINE_W * k,
    );
    // 左侧橙色圆底 + 当前颜色
    let kd = theme::PANEL_RGB_KNOB_D;
    let inset = theme::PANEL_RGB_KNOB_INSET;
    let (kcx, kcy) = (
        cx(x0 + inset + kd / 2.0, k),
        cy(y0 + (h - kd) / 2.0 + kd / 2.0, k),
    );
    fill_circle(canvas, kcx, kcy, kd / 2.0 * k, theme::PANEL_ACCENT);
    fill_circle(canvas, kcx, kcy, kd / 2.0 * k, c.rgb_knob);
    // 亮环压在滑块外沿上（实拍仅 1px，居中外扩会让环变粗 2px）
    stroke_round(
        canvas,
        kcx - kd / 2.0 * k,
        kcy - kd / 2.0 * k,
        kcx + kd / 2.0 * k,
        kcy + kd / 2.0 * k,
        kd / 2.0 * k,
        theme::PANEL_RGB_KNOB_RING_W * k,
        theme::PANEL_RGB_KNOB_LINE2,
    );
    // 右侧「v」形下拉箭头
    let (ax, ay) = (
        cx(x0 + w - theme::PANEL_RGB_CHEVRON_RIGHT, k),
        cy(theme::PANEL_ROW_COLOR_Y + theme::PANEL_RGB_CHEVRON_DY, k),
    );
    let (hw, hh) = (
        theme::PANEL_RGB_CHEVRON_W * k,
        theme::PANEL_RGB_CHEVRON_H * k,
    );
    let sw = theme::PANEL_CHEVRON_STROKE * k;
    line(canvas, ax - hw, ay - hh, ax, ay + hh, sw, theme::PANEL_SEG_INK);
    line(canvas, ax, ay + hh, ax + hw, ay - hh, sw, theme::PANEL_SEG_INK);
}

/// 标题行右上角关闭按钮。
fn close_button(canvas: &mut Canvas, k: f32) {
    let s = theme::PANEL_CLOSE_SIZE;
    let (x0, y0) = (theme::PANEL_CLOSE_X, theme::PANEL_CLOSE_Y);
    plate(
        canvas,
        cx(x0, k),
        cy(y0, k),
        cx(x0 + s, k),
        cy(y0 + s, k),
        s / 2.0 * k,
        theme::PANEL_CLOSE_FILL,
        theme::PANEL_CLOSE_LINE,
        theme::PANEL_LINE_W * k,
    );
    let (ccx, ccy) = (cx(x0 + s / 2.0, k), cy(y0 + s / 2.0, k));
    let g = theme::PANEL_CLOSE_GLYPH * k;
    let sw = theme::PANEL_CLOSE_STROKE * k;
    line(canvas, ccx - g, ccy - g, ccx + g, ccy + g, sw, theme::PANEL_CLOSE_INK);
    line(canvas, ccx - g, ccy + g, ccx + g, ccy - g, sw, theme::PANEL_CLOSE_INK);
}

/// 全部控件按「底板先、符号后」的顺序绘制。
fn paint_controls(canvas: &mut Canvas, k: f32, c: &PanelContent, ghost_w: f32) {
    ghost_capsule(canvas, k, ghost_w);
    foot_links(canvas, k, ghost_w);
    primary_button(canvas, k);
    switches(canvas, k, c);
    duration_cap(canvas, k);
    segmented(canvas, k, c.theme_dark);
    color_capsule(canvas, k, c);
    close_button(canvas, k);
}
