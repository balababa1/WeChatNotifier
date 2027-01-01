//! toast 静态层：底色 + 描边剖面 + 亮环 + 外阴影 + 三行文字。
//!
//! 几何量、配色、剖面、字号全部来自 [`crate::theme`]，本模块只负责组织与光栅。

use crate::canvas::Canvas;
use crate::color::Rgba;
use crate::geom::RoundedRect;
use crate::glass::{paint_glass, paint_shadow, FrameProfile, HaloProfile};
use crate::paint::Fill;
use crate::text::{FontSpec, TextRenderer};
use crate::theme;

/// 字号换算：pt → 像素（与原版 Pillow 口径一致，`max(1, ceil(...))`）。
pub fn px_per_pt(pt: f32, s: f32) -> u32 {
    let v = pt * s * 96.0 / 72.0 - 1e-6;
    (v.ceil() as i64).max(1) as u32
}

/// DPI → 缩放系数（96 DPI 对应 1.0）。
pub fn scale_from_dpi(dpi: u32) -> f32 {
    if dpi == 0 {
        1.0
    } else {
        dpi as f32 / 96.0
    }
}

/// 三行文字颜色。
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct ToastTextColors {
    /// tag 行（小字，如「微信」）。
    pub tag: Rgba,
    /// title 行（标题，纯白）。
    pub title: Rgba,
    /// body 行（正文，次级灰）。
    pub body: Rgba,
}

impl Default for ToastTextColors {
    fn default() -> Self {
        Self {
            tag: theme::TEXT_COLOR_TAG,
            title: theme::TEXT_COLOR_TITLE,
            body: theme::TEXT_COLOR_BODY,
        }
    }
}

/// toast 渲染参数。
#[derive(Clone, Debug)]
pub struct ToastOptions {
    /// 玻璃区宽（外沿到外沿，scale=1 时为 384，落在 24..408）。
    pub width: f32,
    /// 玻璃区高（scale=1 时为 114，落在 24..138）。
    pub height: f32,
    /// 缩放系数。
    pub scale: f32,
    /// tag 文本。
    pub tag: String,
    /// title 文本。
    pub title: String,
    /// body 文本。
    pub body: String,
    /// 字体族。
    pub family: String,
    /// 底色填充。
    pub fill: Fill,
    /// 描边剖面。
    pub frame: FrameProfile,
    /// 外侧亮环（None 表示不画）。
    pub halo: Option<HaloProfile>,
    /// 三行文字颜色。
    pub colors: ToastTextColors,
    /// 边缘衰减圈数（参考图为 0）。
    pub fade: u32,
    /// 外阴影峰值 alpha（仅影响真实合成，参考图为 RGB 截图观测不到）。
    pub shadow_alpha: f32,
}

impl Default for ToastOptions {
    fn default() -> Self {
        Self {
            width: theme::GLASS_X1 - theme::GLASS_X0,
            height: theme::GLASS_Y1 - theme::GLASS_Y0,
            scale: 1.0,
            tag: "微信".to_string(),
            title: "WeChatNotifier".to_string(),
            body: "这是一条测试弹窗".to_string(),
            family: theme::FONT_FAMILY.to_string(),
            fill: Fill::Solid(theme::GLASS_FILL),
            frame: FrameProfile::toast(),
            halo: Some(HaloProfile::toast()),
            colors: ToastTextColors::default(),
            fade: theme::GLASS_FADE,
            shadow_alpha: theme::SHADOW_ALPHA,
        }
    }
}

impl ToastOptions {
    /// 画布尺寸（scale=1 时严格等于参考图 426x162）。
    pub fn canvas_size(&self) -> (u32, u32) {
        let s = self.scale;
        let x1 = theme::GLASS_X0 * s + self.width * s;
        let y1 = theme::GLASS_Y0 * s + self.height * s;
        let right = (theme::CANVAS_W as f32 - theme::GLASS_X1) * s;
        let bottom = (theme::CANVAS_H as f32 - theme::GLASS_Y1) * s;
        (
            (x1 + right).round().max(1.0) as u32,
            (y1 + bottom).round().max(1.0) as u32,
        )
    }

    /// 玻璃区圆角矩形（scale=1 时严格 (24,24)-(408,138)）。
    pub fn shape(&self) -> RoundedRect {
        let s = self.scale;
        let x0 = theme::GLASS_X0 * s;
        let y0 = theme::GLASS_Y0 * s;
        RoundedRect::new(
            x0,
            y0,
            x0 + self.width * s,
            y0 + self.height * s,
            theme::GLASS_RADIUS * s,
        )
    }

    /// 文字左边界 x。
    pub fn content_x(&self) -> f32 {
        theme::GLASS_X0 * self.scale + theme::TEXT_INSET_X * self.scale
    }

    /// 三行行顶 y（绝对值）与字号（px）。
    pub fn rows(&self) -> ([f32; 3], [f32; 3]) {
        let s = self.scale;
        let top = theme::GLASS_Y0 * s;
        let rows = [
            top + theme::ROW_TAG_Y * s,
            top + theme::ROW_TITLE_Y * s,
            top + theme::ROW_BODY_Y * s,
        ];
        let sizes = [
            (theme::FONT_PX_TAG * s).max(1.0),
            (theme::FONT_PX_TITLE * s).max(1.0),
            (theme::FONT_PX_BODY * s).max(1.0),
        ];
        (rows, sizes)
    }
}

/// 静态层结果：画布 + 玻璃区几何。
pub struct ToastStatic {
    /// 已画好底色 / 描边 / 亮环 / 阴影的画布。
    pub canvas: Canvas,
    /// 玻璃区几何。
    pub shape: RoundedRect,
}

/// 只画静态层（底色 + 描边 + 亮环 + 阴影）。
pub fn toast_static(opts: &ToastOptions) -> ToastStatic {
    let (w, h) = opts.canvas_size();
    let shape = opts.shape();
    let mut canvas = Canvas::new(w, h);
    paint_shadow(
        &mut canvas,
        &shape,
        theme::SHADOW_COLOR,
        opts.shadow_alpha,
        theme::SHADOW_SIGMA * opts.scale,
        theme::SHADOW_OFFSET_Y * opts.scale,
    );
    paint_glass(
        &mut canvas,
        &shape,
        &opts.fill,
        &opts.frame,
        opts.halo.as_ref(),
    );
    if opts.fade > 0 {
        canvas.apply_fade(opts.fade);
    }
    ToastStatic { canvas, shape }
}

/// 只画背景（`toast_static` 的语义别名，供 CLI 使用）。
pub fn render_bg(opts: &ToastOptions) -> Canvas {
    toast_static(opts).canvas
}

/// 文字排版盒信息（供 diff 工具圈出文字区、供报告核对）。
#[derive(Clone, Debug, PartialEq)]
pub struct TextLayoutBox {
    /// 画布宽。
    pub canvas_w: u32,
    /// 画布高。
    pub canvas_h: u32,
    /// 文字左边界 x。
    pub content_x: f32,
    /// 三行行顶 y。
    pub rows: [f32; 3],
    /// 三行字号（px）。
    pub font_px: [f32; 3],
    /// 文字区四至 `(x0, y0, x1, y1)`，含 2px 余量。
    pub region: (u32, u32, u32, u32),
}

/// 计算文字排版盒。
pub fn text_layout_box(opts: &ToastOptions) -> TextLayoutBox {
    let (w, h) = opts.canvas_size();
    let (rows, sizes) = opts.rows();
    let x0 = opts.content_x();
    let right = opts.shape().x1 - theme::TEXT_INSET_RIGHT * opts.scale;
    let mut y0 = f32::MAX;
    let mut y1 = f32::MIN;
    for i in 0..3 {
        // 行顶到行底按 ascent + descent ≈ 1.35 em 估算
        y0 = y0.min(rows[i]);
        y1 = y1.max(rows[i] + sizes[i] * 1.35);
    }
    let region = (
        (x0 - 2.0).max(0.0) as u32,
        (y0 - 2.0).max(0.0) as u32,
        right.min(w as f32) as u32,
        (y1 + 2.0).min(h as f32) as u32,
    );
    TextLayoutBox {
        canvas_w: w,
        canvas_h: h,
        content_x: x0,
        rows,
        font_px: sizes,
        region,
    }
}

/// 超宽时按像素宽截断并补省略号。
fn ellipsize(tr: &TextRenderer, text: &str, spec: &FontSpec, max_w: f32) -> String {
    if tr.measure(text, spec) <= max_w {
        return text.to_string();
    }
    let chars: Vec<char> = text.chars().collect();
    for n in (0..chars.len()).rev() {
        let candidate: String = chars[..n].iter().collect::<String>() + "…";
        if tr.measure(&candidate, spec) <= max_w {
            return candidate;
        }
    }
    "…".to_string()
}

/// 只画文字层（透明底画布），便于单独 diff。
pub fn render_text_layer(
    tr: &TextRenderer,
    opts: &ToastOptions,
) -> Result<Canvas, windows::core::Error> {
    let (w, h) = opts.canvas_size();
    let mut canvas = Canvas::new(w, h);
    let (rows, sizes) = opts.rows();
    let x = opts.content_x();
    let max_w = opts.shape().x1 - theme::TEXT_INSET_RIGHT * opts.scale - x;
    let specs = [
        FontSpec::new(&opts.family, sizes[0], theme::FONT_BOLD_TAG),
        FontSpec::new(&opts.family, sizes[1], theme::FONT_BOLD_TITLE),
        FontSpec::new(&opts.family, sizes[2], theme::FONT_BOLD_BODY),
    ];
    let texts = [
        ellipsize(tr, &opts.tag, &specs[0], max_w),
        ellipsize(tr, &opts.title, &specs[1], max_w),
        ellipsize(tr, &opts.body, &specs[2], max_w),
    ];
    let colors = [opts.colors.tag, opts.colors.title, opts.colors.body];
    for i in 0..3 {
        tr.draw_line(&mut canvas, &texts[i], x, rows[i], &specs[i], colors[i])?;
    }
    Ok(canvas)
}

/// 完整 toast：静态层 + 文字层。
pub fn render_toast(
    tr: &TextRenderer,
    opts: &ToastOptions,
) -> Result<Canvas, windows::core::Error> {
    let mut canvas = render_bg(opts);
    let text = render_text_layer(tr, opts)?;
    canvas.alpha_composite(&text);
    Ok(canvas)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn pt_to_px_matches_pil_formula() {
        assert_eq!(px_per_pt(9.0, 1.0), 12);
        assert_eq!(px_per_pt(12.0, 1.0), 16);
        assert_eq!(px_per_pt(10.0, 1.0), 14);
        assert_eq!(px_per_pt(0.1, 0.01), 1);
    }

    #[test]
    fn scale_from_dpi_maps_96_to_one() {
        assert_eq!(scale_from_dpi(96), 1.0);
        assert!((scale_from_dpi(144) - 1.5).abs() < 1e-6);
        assert_eq!(scale_from_dpi(0), 1.0);
    }

    /// 画布必须与参考图同尺寸，玻璃区必须严格落在 (24,24)-(408,138)。
    #[test]
    fn geometry_matches_asset_at_scale_one() {
        let o = ToastOptions::default();
        assert_eq!(o.canvas_size(), (426, 162));
        let s = o.shape();
        assert_eq!((s.x0, s.y0, s.x1, s.y1), (24.0, 24.0, 408.0, 138.0));
        assert_eq!(s.radius, theme::GLASS_RADIUS);
        assert_eq!(o.content_x(), 42.0);
    }

    /// 文字行顶必须落在实测位置（tag 40/50、title 64/77、body 85/98 的墨迹区间内）。
    #[test]
    fn text_rows_sit_in_measured_bands() {
        let o = ToastOptions::default();
        let (rows, sizes) = o.rows();
        // 行顶 ≈ 墨迹顶上方 2~4px（CJK 字形上留白）
        assert!((rows[0] - 37.8).abs() < 0.6, "tag row={}", rows[0]);
        assert!((rows[1] - 60.1).abs() < 0.6, "title row={}", rows[1]);
        assert!((rows[2] - 82.2).abs() < 0.6, "body row={}", rows[2]);
        assert_eq!(sizes, [12.0, 16.0, 14.0]);
    }

    /// 静态层四角必须为透明（参考图角外是纯黑 + 亮环，不含底色）。
    #[test]
    fn bg_corners_transparent_center_opaque() {
        let o = ToastOptions::default();
        let c = render_bg(&o);
        assert_eq!(c.pixel(0, 0).a, 0);
        assert_eq!(c.pixel(425, 0).a, 0);
        assert_eq!(c.pixel(0, 161).a, 0);
        assert_eq!(c.pixel(425, 161).a, 0);
        assert_eq!(c.pixel(200, 80).a, 241);
    }

    /// 描边剖面在四条直边都成立：1px 高光峰比底色亮 190 以上。
    #[test]
    fn bg_has_border_brighter_than_body() {
        let o = ToastOptions::default();
        let c = render_bg(&o);
        let over = |x: u32, y: u32| -> i32 {
            let p = c.pixel(x, y);
            (p.r as f32 * p.a as f32 / 255.0).round() as i32
        };
        assert!(over(26, 80) > 200, "左高光 {}", over(26, 80));
        assert!(over(405, 80) > 200, "右高光 {}", over(405, 80));
        assert!(over(200, 26) > 200, "上高光 {}", over(200, 26));
        assert!(over(200, 135) > 200, "下高光 {}", over(200, 135));
        assert_eq!(over(200, 80), 16);
    }

    /// 文字区四至必须框住三行文字且落在玻璃区内。
    #[test]
    fn text_region_covers_three_rows() {
        let o = ToastOptions::default();
        let b = text_layout_box(&o);
        let (x0, y0, x1, y1) = b.region;
        // 右界 = 玻璃区右沿 - TEXT_INSET_RIGHT(12) = 396，即原版文字最大可用宽度。
        assert!(x0 <= 42 && x1 >= 396);
        assert!(y0 <= 38 && y1 >= 98, "region={:?}", b.region);
        assert_eq!((b.canvas_w, b.canvas_h), (426, 162));
    }
}
