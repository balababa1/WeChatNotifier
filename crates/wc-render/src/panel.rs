//! 控制面板静态层（阶段二）。
//!
//! 只包含「结构性像素」：外阴影 → 玻璃底板 → 1px 描边 → 1.5px 内高光（对角衰减）。
//! 原版 `_panel_static_layer` 除控件外只画一层 `PANEL_DARK_FILL` 纯色底，面板内部
//! 没有分区底板、没有分隔线（65% 的内部像素与单层底色模型的残差 MAE = 0.66，
//! 见 stage-2 报告），因此本模块不虚构分区结构。
//!
//! 文字与控件（按钮 / 滑块 / 开关 / 列表 / 标题栏文字）本轮不做，留给阶段三。

use crate::canvas::Canvas;
use crate::color::Rgba;
use crate::geom::{diag_mask, RoundedRect};
use crate::paint::{fill_shape, stroke_shape, Fill};
use crate::theme;

/// 面板渲染参数（scale=1 时逐项等于 [`crate::theme`] 的实测常量）。
#[derive(Clone, Debug)]
pub struct PanelOptions {
    /// 缩放系数（DPR / 1.0）。
    pub scale: f32,
    /// 底板色。
    pub fill: Rgba,
    /// 描边色。
    pub border: Rgba,
    /// 圆角半径（逻辑 px）。
    pub radius: f32,
    /// 描边宽度（逻辑 px）。
    pub border_width: f32,
    /// 内高光宽度（逻辑 px）。
    pub highlight_width: f32,
    /// 内高光峰值 alpha（0..1）。
    pub highlight_alpha: f32,
    /// 外阴影峰值 alpha（0..1，0 表示不画）。
    pub shadow_alpha: f32,
    /// 外阴影高斯 sigma（逻辑 px）。
    pub shadow_sigma: f32,
    /// 外阴影垂直偏移（逻辑 px）。
    pub shadow_offset_y: f32,
    /// 外缘 1px 暗环 alpha（0..1，0 表示不画）。
    pub edge_ring_alpha: f32,
    /// 外缘暗环宽度（逻辑 px）。
    pub edge_ring_w: f32,
}

impl Default for PanelOptions {
    fn default() -> Self {
        Self {
            scale: 1.0,
            fill: theme::PANEL_FILL,
            border: theme::PANEL_BORDER,
            radius: theme::PANEL_RADIUS,
            border_width: theme::PANEL_BORDER_W,
            highlight_width: theme::PANEL_HL_WIDTH,
            highlight_alpha: theme::PANEL_HL_ALPHA,
            shadow_alpha: theme::PANEL_SHADOW_ALPHA,
            shadow_sigma: theme::PANEL_SHADOW_SIGMA,
            shadow_offset_y: theme::PANEL_SHADOW_OFFSET_Y,
            edge_ring_alpha: theme::PANEL_EDGE_RING_ALPHA,
            edge_ring_w: theme::PANEL_EDGE_RING_W,
        }
    }
}

impl PanelOptions {
    /// 画布尺寸（scale=1 时严格等于参考图 492x584）。
    pub fn canvas_size(&self) -> (u32, u32) {
        (
            (theme::PANEL_CANVAS_W as f32 * self.scale).round().max(1.0) as u32,
            (theme::PANEL_CANVAS_H as f32 * self.scale).round().max(1.0) as u32,
        )
    }

    /// 玻璃区外沿矩形（scale=1 时为 (26,26)-(466,558)，即 440x532）。
    pub fn shape(&self) -> RoundedRect {
        let s = self.scale;
        RoundedRect::new(
            theme::PANEL_X0 * s,
            theme::PANEL_Y0 * s,
            theme::PANEL_X1 * s,
            theme::PANEL_Y1 * s,
            self.radius * s,
        )
    }

    /// 内高光所用矩形：外沿内缩 1px，圆角半径同步减 1。
    pub fn highlight_shape(&self) -> RoundedRect {
        let s = self.scale;
        let inset = self.border_width * s;
        let shape = self.shape();
        RoundedRect::new(
            shape.x0 + inset,
            shape.y0 + inset,
            shape.x1 - inset,
            shape.y1 - inset,
            ((self.radius - self.border_width).max(0.0)) * s,
        )
    }
}

/// 只渲染面板层（透明底 RGBA），背景由调用方合成。
///
/// 绘制顺序与原版一致：外阴影 → 底板 → 描边 → 内高光。
pub fn render_panel_layer(opts: &PanelOptions) -> Canvas {
    let (w, h) = opts.canvas_size();
    let shape = opts.shape();
    let mut canvas = Canvas::new(w, h);

    // 1) 外阴影：偏移后的圆角矩形填黑，整层模糊，再合成。
    //    与 PIL 的「圆角矩形 fill=(0,0,0,12) + GaussianBlur(10)」等价（模糊是线性算子）。
    if opts.shadow_alpha > 0.0 && opts.shadow_sigma > 0.0 {
        let mut shadow = Canvas::new(w, h);
        let dy = opts.shadow_offset_y * opts.scale;
        let shifted = RoundedRect::new(shape.x0, shape.y0 + dy, shape.x1, shape.y1 + dy, shape.radius);
        let a = (opts.shadow_alpha * 255.0).round().clamp(0.0, 255.0) as u8;
        fill_shape(&mut shadow, &shifted, &Fill::Solid(Rgba::new(0, 0, 0, a)));
        shadow.blur(opts.shadow_sigma * opts.scale);
        canvas.alpha_composite(&shadow);
    }

    // 2) 底板。
    fill_shape(&mut canvas, &shape, &Fill::Solid(opts.fill));

    // 3) 1px 描边（沿边界向内）。
    stroke_shape(&mut canvas, &shape, opts.border_width * opts.scale, opts.border);

    // 3.5) 外缘 1px 暗环：外扩 coverage 减去本体 coverage，只留紧贴外沿的环带。
    //      原版是超采样贴图 LANCZOS 缩回时的非预乘边缘压暗，实测为固定 0.3843 的黑色。
    if opts.edge_ring_alpha > 0.0 && opts.edge_ring_w > 0.0 {
        let rw = opts.edge_ring_w * opts.scale;
        let outer = RoundedRect::new(
            shape.x0 - rw,
            shape.y0 - rw,
            shape.x1 + rw,
            shape.y1 + rw,
            shape.radius + rw,
        );
        let oc = outer.coverage_map(w, h);
        let ic = shape.coverage_map(w, h);
        let ring: Vec<f32> = oc
            .iter()
            .zip(ic.iter())
            .map(|(o, i)| (o - i).max(0.0))
            .collect();
        //      直边与圆角弧段的压暗强度不同：直边是整列 1px 覆盖（0.386，常数），
        //      圆角弧段的压暗随像素中心到圆弧的距离线性衰减（实测 0.478@d=0.29
        //      → 0.371@d=0.50 → 0.0@d=0.89），因此弧段再乘一条 sdf 斜坡。
        let corner = corner_arc_weight(w, h, &shape);
        let straight: Vec<f32> = ring
            .iter()
            .zip(corner.iter())
            .map(|(r, c)| r * (1.0 - c))
            .collect();
        let a_peak = theme::PANEL_EDGE_RING_CORNER_ALPHA.clamp(0.0, 1.0);
        let mut arc_cov = vec![0.0f32; (w as usize) * (h as usize)];
        if a_peak > 0.0 {
            for y in 0..h {
                let py = y as f32 + 0.5;
                for x in 0..w {
                    let i = (y as usize) * (w as usize) + x as usize;
                    if corner[i] <= 0.0 || ring[i] <= 0.0 {
                        continue;
                    }
                    // sdf 以设备像素计，按 scale 折回逻辑像素再套拟合斜坡。
                    let d = shape.sdf(x as f32 + 0.5, py) / opts.scale;
                    let a = (theme::PANEL_EDGE_RING_CORNER_A0
                        - theme::PANEL_EDGE_RING_CORNER_K * d)
                        .clamp(0.0, a_peak);
                    arc_cov[i] = ring[i] * (a / a_peak);
                }
            }
        }
        let a_straight = (opts.edge_ring_alpha * 255.0).round().clamp(0.0, 255.0) as u8;
        let a_arc = (a_peak * 255.0).round().clamp(0.0, 255.0) as u8;
        canvas.blend_coverage(&straight, Rgba::new(0, 0, 0, a_straight));
        canvas.blend_coverage(&arc_cov, Rgba::new(0, 0, 0, a_arc));
    }

    // 4) 内高光：内缩 1px 的框向内 1.5px，透明度按 2x2 对角种子双线性衰减。
    if opts.highlight_alpha > 0.0 && opts.highlight_width > 0.0 {
        let hl = opts.highlight_shape();
        let mut cov = hl.stroke_coverage(w, h, opts.highlight_width * opts.scale);
        let diag = diag_mask(w, h);
        for (c, m) in cov.iter_mut().zip(diag.iter()) {
            *c *= m / 255.0;
        }
        let a = (opts.highlight_alpha * 255.0).round().clamp(0.0, 255.0) as u8;
        canvas.blend_coverage(&cov, Rgba::new(255, 255, 255, a));
    }

    canvas
}

/// 圆角弧段权重：像素以角圆心为中心、半径不超过 `radius + ring_w + 1` 时返回 1，
/// 到 `radius + ring_w + 2` 处线性降到 0。
///
/// 早期判据是「距角圆心的两个轴向距离都小于半径」，会把角的**肩部**像素
/// （如右上角 `(466,49)`，轴向 dx=28.5 略大于 radius=28）误判成直边，从而套上
/// 直边的满额压暗 0.386，实测该处只该压 0.05，造成单点差 49。改成按
/// 「到角圆心的径向距离」判定后肩部归入弧带，由 sdf 斜坡给出小压暗。
fn corner_arc_weight(w: u32, h: u32, shape: &RoundedRect) -> Vec<f32> {
    let r = shape.radius;
    let centers = [
        (shape.x0 + r, shape.y0 + r),
        (shape.x1 - r, shape.y0 + r),
        (shape.x0 + r, shape.y1 - r),
        (shape.x1 - r, shape.y1 - r),
    ];
    // 外沿 1px 环带，再留 1px 过渡。
    let d_in = r + theme::PANEL_EDGE_RING_W + 1.0;
    let d_out = d_in + 1.0;
    let mut out = vec![0.0f32; (w as usize) * (h as usize)];
    for y in 0..h {
        let py = y as f32 + 0.5;
        let row = (y as usize) * (w as usize);
        for x in 0..w {
            let px = x as f32 + 0.5;
            let mut best = 0.0f32;
            for (cx, cy) in centers.iter() {
                let dx = px - cx;
                let dy = py - cy;
                let d = (dx * dx + dy * dy).sqrt();
                let t = ((d_out - d) / (d_out - d_in)).clamp(0.0, 1.0);
                if t > best {
                    best = t;
                }
            }
            out[row + x as usize] = best;
        }
    }
    out
}

/// 把面板层合成到给定背景上（`bg` 尺寸必须与画布一致，否则返回 `None`）。
pub fn render_panel_over(opts: &PanelOptions, bg: &Canvas) -> Option<Canvas> {
    let (w, h) = opts.canvas_size();
    if bg.pixel_count() != (w as usize) * (h as usize) {
        return None;
    }
    let layer = render_panel_layer(opts);
    let mut canvas = Canvas::new(w, h);
    canvas.alpha_composite(bg);
    canvas.alpha_composite(&layer);
    Some(canvas)
}

/// 面板结构区几何信息，供 diff 工具圈定区域、供报告核对。
#[derive(Clone, Debug, PartialEq)]
pub struct PanelLayoutBox {
    /// 画布尺寸。
    pub canvas: (u32, u32),
    /// 玻璃区外沿 `(x0, y0, x1, y1)`（半开区间）。
    pub glass: (u32, u32, u32, u32),
    /// 描边峰值环带宽度（px）。
    pub border_w: u32,
    /// 内部（距外沿 > border_w）区域，diff 只在此统计结构区偏差。
    pub inner: (u32, u32, u32, u32),
    /// 圆角区外接方框尺寸（px），四角各一个。
    pub corner_box: u32,
}

/// 计算面板结构区几何。
pub fn panel_layout_box(opts: &PanelOptions) -> PanelLayoutBox {
    let (w, h) = opts.canvas_size();
    let sh = opts.shape();
    let bw = (opts.border_width * opts.scale).round().max(1.0) as u32;
    let r = (opts.radius * opts.scale).ceil() as u32;
    PanelLayoutBox {
        canvas: (w, h),
        glass: (sh.x0 as u32, sh.y0 as u32, sh.x1 as u32, sh.y1 as u32),
        border_w: bw,
        inner: (
            sh.x0 as u32 + bw,
            sh.y0 as u32 + bw,
            sh.x1 as u32 - bw,
            sh.y1 as u32 - bw,
        ),
        corner_box: r + bw,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// 画布与玻璃区必须与参考图实测一致。
    #[test]
    fn geometry_matches_panel_asset() {
        let o = PanelOptions::default();
        assert_eq!(o.canvas_size(), (492, 584));
        let s = o.shape();
        assert_eq!((s.x0, s.y0, s.x1, s.y1), (26.0, 26.0, 466.0, 558.0));
        assert_eq!(s.radius, 28.0);
        assert_eq!((s.width(), s.height()), (440.0, 532.0));
    }

    /// 内高光框必须内缩 1px 且半径同步减 1。
    #[test]
    fn highlight_shape_is_inset_by_one() {
        let o = PanelOptions::default();
        let h = o.highlight_shape();
        assert_eq!((h.x0, h.y0, h.x1, h.y1), (27.0, 27.0, 465.0, 557.0));
        assert_eq!(h.radius, 27.0);
    }

    /// 四角必须透明（画布比面板大 26px），中心底板 over 84% 黑 ≈ (17,17,18)。
    #[test]
    fn layer_corners_transparent_and_center_opaque() {
        let o = PanelOptions::default();
        let c = render_panel_layer(&o);
        assert_eq!(c.pixel(0, 0).a, 0);
        assert_eq!(c.pixel(491, 0).a, 0);
        assert_eq!(c.pixel(0, 583).a, 0);
        assert_eq!(c.pixel(491, 583).a, 0);
        let p = c.pixel(246, 292);
        assert_eq!(p.a, 240, "底板 alpha 应为 240");
    }

    /// 四条直边 x=26 / x=465 / y=26 / y=557 必须是描边高光峰。
    #[test]
    fn straight_edges_peak_at_measured_positions() {
        let o = PanelOptions::default();
        let c = render_panel_layer(&o);
        let over_bg = |x: u32, y: u32| -> i32 {
            let p = c.pixel(x, y);
            // over 白壁纸 (238,242,244)
            let f = |ch: u8, bg: f32| -> f32 {
                ch as f32 * (p.a as f32 / 255.0) + bg * (1.0 - p.a as f32 / 255.0)
            };
            f(p.r, 238.0).round() as i32
        };
        assert!(over_bg(26, 292) > 225, "左边框 {}", over_bg(26, 292));
        assert!(over_bg(465, 292) > 225, "右边框 {}", over_bg(465, 292));
        assert!(over_bg(246, 26) > 225, "上边框 {}", over_bg(246, 26));
        assert!(over_bg(246, 557) > 225, "下边框 {}", over_bg(246, 557));
    }

    /// 内高光必须比底板亮，且左上强于右下（对角衰减）。
    #[test]
    fn inner_highlight_covers_inset_and_fades_to_bottom_right() {
        let o = PanelOptions::default();
        let c = render_panel_layer(&o);
        let r_at = |x: u32, y: u32| c.pixel(x, y).r as i32;
        // x=27 为内高光第一路
        let tl = r_at(28, 120);
        let br = r_at(28, 460);
        assert!(tl > 30, "左上内高光 {}", tl);
        assert!(br >= 20, "右下内高光 {}", br);
        assert!(tl >= br, "左上 {} 应不暗于右下 {}", tl, br);
        // 距边 5px 起已回到纯底色
        assert_eq!(r_at(32, 292), theme::PANEL_FILL.r as i32);
    }

    /// 外阴影必须向下偏移：面板上方 3px 处比下方 3px 处更亮（底色更纯）。
    ///
    /// 实测面板外侧与壁纸逐像素同值，默认 `theme::PANEL_SHADOW_ALPHA = 0`，
    /// 所以这里显式打开阴影验证偏移几何本身；默认值另由
    /// [`shadow_disabled_by_default`] 守护。
    #[test]
    fn shadow_is_offset_downward() {
        let o = PanelOptions {
            shadow_alpha: 0.5,
            shadow_sigma: theme::PANEL_SHADOW_SIGMA,
            ..PanelOptions::default()
        };
        let c = render_panel_layer(&o);
        let a_top = c.pixel(246, 22).a;
        let a_bot = c.pixel(246, 562).a;
        assert!(a_top < a_bot, "上 {} 应小于下 {}", a_top, a_bot);
        assert!(a_bot > 4, "下侧阴影 alpha 应可见：{}", a_bot);
    }

    /// 默认参数下不得出现外阴影（实测参考图面板外侧无 blur 宽阴影）。
    #[test]
    fn shadow_disabled_by_default() {
        let o = PanelOptions::default();
        assert_eq!(o.shadow_alpha, 0.0);
        let c = render_panel_layer(&o);
        assert_eq!(c.pixel(246, 22).a, 0);
        assert_eq!(c.pixel(246, 562).a, 0);
        assert_eq!(c.pixel(20, 292).a, 0);
    }

    /// 缩放 2x 时画布与玻璃区同步放大。
    #[test]
    fn scale_two_doubles_geometry() {
        let mut o = PanelOptions::default();
        o.scale = 2.0;
        assert_eq!(o.canvas_size(), (984, 1168));
        let s = o.shape();
        assert_eq!((s.x0, s.y0, s.x1, s.y1), (52.0, 52.0, 932.0, 1116.0));
    }

    /// 背景尺寸不匹配时不得静默合成。
    #[test]
    fn render_over_rejects_wrong_bg_size() {
        let o = PanelOptions::default();
        let bg = Canvas::filled(10, 10, Rgba::new(0, 0, 0, 255));
        assert!(render_panel_over(&o, &bg).is_none());
        let bg = Canvas::filled(492, 584, Rgba::new(238, 242, 244, 255));
        assert!(render_panel_over(&o, &bg).is_some());
    }

    /// 对角衰减种子必须与 geom::diag_mask 的实际端点一致。
    #[test]
    fn diag_mask_endpoints_match_theme() {
        let m = diag_mask(64, 64);
        let tl = m[0];
        let tr = m[63];
        let bl = m[63 * 64];
        let br = m[63 * 64 + 63];
        assert!((tl - theme::PANEL_HL_DIAG_TL).abs() < 1.0, "tl={tl}");
        assert!((tr - theme::PANEL_HL_DIAG_TR).abs() < 6.0, "tr={tr}");
        assert!((bl - theme::PANEL_HL_DIAG_BL).abs() < 6.0, "bl={bl}");
        assert!((br - theme::PANEL_HL_DIAG_BR).abs() < 6.0, "br={br}");
    }

    /// 几何信息必须与渲染一致。
    #[test]
    fn layout_box_matches_render() {
        let o = PanelOptions::default();
        let b = panel_layout_box(&o);
        assert_eq!(b.canvas, (492, 584));
        assert_eq!(b.glass, (26, 26, 466, 558));
        assert_eq!(b.inner, (27, 27, 465, 557));
        assert_eq!(b.border_w, 1);
        assert_eq!(b.corner_box, 29);
    }

    /// 角域权重只命中四角象限，直边（含靠近角的直边）必须为 0。
    #[test]
    fn corner_arc_weight_marks_only_corner_quadrants() {
        let o = PanelOptions::default();
        let sh = o.shape();
        let (w, _h) = o.canvas_size();
        let cw = corner_arc_weight(w, 584, &sh);
        let at = |x: u32, y: u32| cw[(y as usize) * (w as usize) + x as usize];
        // 右上角弧带外侧（距角圆心 ≈28.9px）。
        assert_eq!(at(449, 27), 1.0);
        assert_eq!(at(464, 42), 1.0);
        // 角的肩部：轴向 dx=2.5、dy=-28.5，距角圆心 28.6，仍在弧带内。
        assert_eq!(at(440, 25), 1.0);
        // 上边直边中点与左边直边中点：距最近角圆心都远超 ring 半径。
        assert_eq!(at(246, 25), 0.0);
        assert_eq!(at(25, 292), 0.0);
        // 左下角弧带：（54,530）为左下角圆心，距其 27.2px。
        assert_eq!(at(28, 538), 1.0);
        // 角的外接方框尖角（距圆心 36px）不再被算作弧带，那里 ring 覆盖本来就是 0。
        assert_eq!(at(29, 555), 0.0);
    }

    /// 弧带压暗随 sdf 衰减：贴近弧线强、外缘几乎不压暗。
    #[test]
    fn corner_ring_fades_with_sdf() {
        let o = PanelOptions::default();
        let bg = Canvas::filled(492, 584, Rgba::new(255, 255, 255, 255));
        let out = render_panel_over(&o, &bg).expect("compose");
        // (457,33) sdf≈0.29（最暗）、(445,26) sdf≈0.50（半衰）、(466,292) 直边常数。
        let deep = out.pixel(457, 33).r;
        let near = out.pixel(445, 26).r;
        let edge = out.pixel(466, 292).r;
        assert!(deep < near, "deep={deep} 应比 near={near} 更暗");
        assert!(near < 200, "near={near}");
        assert!((100..200).contains(&edge), "edge={edge}");
    }
}
