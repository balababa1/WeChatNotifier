//! 控制面板内容层（阶段三 · 第一步）：静态文字。
//!
//! 对照原版 `_panel_static_layer`（wechat_notifier.py L5680-5785）逐条复刻面板里的
//! 11 段文字：标题、版本号、署名、三个分组行名与「系统」标签、底部白色胶囊文字、
//! 「微信自动登录」行的必填星号。
//!
//! 三条硬性口径：
//! 1. **文案参数化**：会随运行时变化的内容（版本号、署名等）一律由 [`PanelContent`]
//!    注入，渲染层不写死任何具体字符串；`meta` 里逐条标明字段来源。
//! 2. **坐标分域**：`theme::PANEL_*` 与 [`TextItem`] 的 x / y 都是**内容区坐标**
//!    （原点 = 玻璃区内沿左上角），绘制时统一平移到画布，便于与原版 layout 常量对照。
//! 3. **超采样**：原版在 `PANEL_SS = 4` 倍画布上画字再 LANCZOS 下采样；本模块照做
//!    （几何 × 4、字号先按 1x 取整再 × 4），下采样默认走真 LANCZOS（`WC_PANEL_DS=box` 可回旧口径）。

use crate::canvas::Canvas;
use crate::color::Rgba;
use crate::panel::{render_panel_over, PanelOptions};
use crate::text::{FontSpec, InkBox, TextAnchor, TextRenderer};
use crate::theme;

/// 原版超采样倍率（`PANEL_SS`）。
pub const PANEL_SS: u32 = 4;

/// pt → 像素字号，取整口径与原版 `_pt2px(pt, s) = max(1, ceil(pt*s*96/72 - 1e-6))` 一致。
pub fn px_per_pt(pt: f32, scale: f32) -> f32 {
    let v = pt * scale * 96.0 / 72.0;
    (v - 1e-6).ceil().max(1.0)
}

/// 面板里所有**可变文案**：由调用方注入，渲染层只负责排版。
///
/// 复现 `assets/01-panel.png` 时用 [`PanelContent::reference`] 的固定值。
#[derive(Clone, Debug, PartialEq)]
pub struct PanelContent {
    /// 标题（截图当刻："WeChatNotifier"）。
    pub title: String,
    /// 版本号（截图当刻："v0.3.7"）。
    pub version: String,
    /// 署名（截图当刻："By 不理笨笨"）。
    pub author: String,
    /// 停留时间行行名（截图当刻："弹窗停留时间"）。
    pub duration_row: String,
    /// 微信自动登录行行名（截图当刻："微信自动登录"）。
    pub login_row: String,
    /// 修改弹窗颜色行行名（截图当刻："修改弹窗颜色"）。
    pub color_row: String,
    /// 系统分组标签（截图当刻："系统"）。
    pub system_group: String,
    /// 托盘图标行行名（截图当刻："托盘图标"）。
    pub tray_row: String,
    /// 开机自自行行名（截图当刻："开机自启"）。
    pub boot_row: String,
    /// 底部测试胶囊文案（截图当刻："发送一条测试弹窗"）。
    pub test_button: String,
    /// 必填星号（截图当刻："*"）。
    pub mark: String,
    /// 停留时间数值（参考图当刻为 6；运行时由设置项注入）。
    pub duration_value: String,
    /// 停留时间单位。
    pub duration_unit: String,
    /// 分段控件左选项文案。
    pub seg_dark: String,
    /// 分段控件右选项文案。
    pub seg_light: String,
    /// 页脚左侧链接文案。
    pub foot_left: String,
    /// 页脚右侧链接文案。
    pub foot_right: String,
    /// 微信自动登录开关状态（仅静态绘制，无交互）。
    pub login_on: bool,
    /// 托盘图标开关状态。
    pub tray_on: bool,
    /// 开机自启开关状态。
    pub boot_on: bool,
    /// 是否深色主题（决定分段控件哪一侧高亮）。
    pub theme_dark: bool,
    /// 颜色胶囊左侧圆形色块颜色。
    pub rgb_knob: Rgba,
}

impl PanelContent {
    /// 复现 `assets/01-panel.png` 截图当刻的固定取值。
    pub fn reference() -> Self {
        Self {
            title: "WeChatNotifier".into(),
            version: "v0.3.7".into(),
            author: "By 不理笨笨".into(),
            duration_row: "弹窗停留时间".into(),
            login_row: "微信自动登录".into(),
            color_row: "修改弹窗颜色".into(),
            system_group: "系统".into(),
            tray_row: "托盘图标".into(),
            boot_row: "开机自启".into(),
            test_button: "发送一条测试弹窗".into(),
            mark: "*".into(),
            duration_value: "6".into(),
            duration_unit: "秒".into(),
            seg_dark: "深色".into(),
            seg_light: "浅色".into(),
            foot_left: theme::PANEL_FOOT_GH_TXT.into(),
            foot_right: theme::PANEL_FOOT_UPD_TXT.into(),
            login_on: true,
            tray_on: false,
            boot_on: true,
            theme_dark: true,
            rgb_knob: theme::PANEL_RGB_KNOB,
        }
    }
}

impl Default for PanelContent {
    fn default() -> Self {
        Self::reference()
    }
}

/// 一条文字绘制指令。x / y 是**内容区坐标**（未平移、未超采样），可逐条与原版
/// `_panel_static_layer` 里的常量对照，用于打印偏移清单。
#[derive(Clone, Debug)]
pub struct TextItem {
    /// 条目名（写进 meta 与偏移报告）。
    pub name: &'static str,
    /// 文案来源字段（写进 meta，说明该条来自哪个可变字段）。
    pub source: &'static str,
    pub text: String,
    pub x: f32,
    pub y: f32,
    /// 字号（pt，原版 `P_FONT` 口径）。
    pub pt: f32,
    /// 1x 下的像素字号。
    pub px: f32,
    pub bold: bool,
    pub ink: Rgba,
    pub anchor: TextAnchor,
}

/// 生成全部静态文字条目（含依赖墨迹度量的派生 x：版本号、两行行名、底部胶囊）。
pub fn panel_text_items(tr: &TextRenderer, opts: &PanelOptions, c: &PanelContent) -> Vec<TextItem> {
    let s = opts.scale.max(1e-6);
    let px = |pt: f32| px_per_pt(pt, s);
    // 逻辑坐标下的墨迹左偏移（原版用 `_panel_ink_width` 做行名对齐）
    let ink_left = |text: &str, pt: f32, bold: bool| -> f32 {
        let spec = FontSpec::yahei(px(pt), bold);
        tr.ink_box(text, &spec).map(|b| b.left).unwrap_or(0.0) / s
    };
    let ink_w = |text: &str, pt: f32, bold: bool| -> f32 {
        let spec = FontSpec::yahei(px(pt), bold);
        tr.ink_width(text, &spec) / s
    };
    let ink_box = |text: &str, pt: f32, bold: bool| -> InkBox {
        let spec = FontSpec::yahei(px(pt), bold);
        tr.ink_box(text, &spec)
            .map(|b| InkBox {
                left: b.left / s,
                top: b.top / s,
                right: b.right / s,
                bottom: b.bottom / s,
            })
            .unwrap_or_default()
    };

    let pad = theme::PANEL_PAD_X;
    let title_px = px(theme::PANEL_PT_TITLE);
    let tw_title = ink_w(&c.title, theme::PANEL_PT_TITLE, true);

    let row_pt = theme::PANEL_PT_ROW;
    let mut v = Vec::with_capacity(11);

    v.push(TextItem {
        name: "title",
        source: "PanelContent::title",
        text: c.title.clone(),
        x: pad + theme::PANEL_TITLE_DX,
        y: theme::PANEL_ROW_TITLE_Y + theme::PANEL_TITLE_DY,
        pt: theme::PANEL_PT_TITLE,
        px: title_px,
        bold: true,
        ink: theme::PANEL_INK_TITLE,
        anchor: TextAnchor::LeftMiddle,
    });
    v.push(TextItem {
        name: "version",
        source: "PanelContent::version",
        text: c.version.clone(),
        x: pad + tw_title + theme::PANEL_VERSION_GAP,
        y: theme::PANEL_ROW_TITLE_Y + theme::PANEL_VERSION_DY,
        pt: theme::PANEL_PT_VERSION,
        px: px(theme::PANEL_PT_VERSION),
        bold: false,
        ink: theme::PANEL_INK_VERSION,
        anchor: TextAnchor::LeftMiddle,
    });
    v.push(TextItem {
        name: "author",
        source: "PanelContent::author",
        text: c.author.clone(),
        x: theme::PANEL_RIGHT,
        y: theme::PANEL_ROW_STATUS_Y,
        pt: theme::PANEL_PT_AUTHOR,
        px: px(theme::PANEL_PT_AUTHOR),
        bold: false,
        ink: theme::PANEL_INK_MUTED,
        anchor: TextAnchor::RightMiddle,
    });
    // 原版这一行的 x 由墨迹左缘归到 P_M 反推（`row_x2`），保证左侧视觉对齐
    v.push(TextItem {
        name: "row-duration",
        source: "PanelContent::duration_row",
        text: c.duration_row.clone(),
        x: pad - ink_left(&c.duration_row, row_pt, false) + theme::PANEL_DUR_LABEL_DX,
        y: theme::PANEL_ROW_DURATION_Y,
        pt: row_pt,
        px: px(row_pt),
        bold: false,
        ink: theme::PANEL_INK_PRIMARY,
        anchor: TextAnchor::LeftMiddle,
    });
    v.push(TextItem {
        name: "row-login",
        source: "PanelContent::login_row",
        text: c.login_row.clone(),
        x: pad - ink_left(&c.login_row, row_pt, false),
        y: theme::PANEL_ROW_LOGIN_Y,
        pt: row_pt,
        px: px(row_pt),
        bold: false,
        ink: theme::PANEL_INK_PRIMARY,
        anchor: TextAnchor::LeftMiddle,
    });
    // 原版 `L["mark_login"]`：星号 x 由行名墨迹右缘 + GAP 反推，y 由行名墨迹顶 + DY 得出
    let login_ink = ink_box(&c.login_row, row_pt, false);
    let login_x = pad - login_ink.left;
    let mark_x = login_x + login_ink.width() + theme::PANEL_MARK_GAP
        - ink_box(&c.mark, theme::PANEL_PT_MARK, false).left;
    let mark_y = theme::PANEL_ROW_LOGIN_Y + login_ink.top + theme::PANEL_MARK_DY;
    v.push(TextItem {
        name: "mark-login",
        source: "PanelContent::mark",
        text: c.mark.clone(),
        x: mark_x,
        y: mark_y,
        pt: theme::PANEL_PT_MARK,
        px: px(theme::PANEL_PT_MARK),
        bold: false,
        ink: theme::PANEL_INK_MARK,
        anchor: TextAnchor::LeftTop,
    });
    v.push(TextItem {
        name: "row-color",
        source: "PanelContent::color_row",
        text: c.color_row.clone(),
        x: pad,
        y: theme::PANEL_ROW_COLOR_Y,
        pt: row_pt,
        px: px(row_pt),
        bold: false,
        ink: theme::PANEL_INK_PRIMARY,
        anchor: TextAnchor::LeftMiddle,
    });
    v.push(TextItem {
        name: "group-system",
        source: "PanelContent::system_group",
        text: c.system_group.clone(),
        x: pad,
        y: theme::PANEL_GROUP_SYSTEM_Y,
        pt: theme::PANEL_PT_GROUP,
        px: px(theme::PANEL_PT_GROUP),
        bold: false,
        ink: theme::PANEL_INK_MUTED,
        anchor: TextAnchor::LeftMiddle,
    });
    v.push(TextItem {
        name: "row-tray",
        source: "PanelContent::tray_row",
        text: c.tray_row.clone(),
        x: pad,
        y: theme::PANEL_ROW_TRAY_Y,
        pt: row_pt,
        px: px(row_pt),
        bold: false,
        ink: theme::PANEL_INK_PRIMARY,
        anchor: TextAnchor::LeftMiddle,
    });
    v.push(TextItem {
        name: "row-boot",
        source: "PanelContent::boot_row",
        text: c.boot_row.clone(),
        x: pad,
        y: theme::PANEL_ROW_BOOT_Y,
        pt: row_pt,
        px: px(row_pt),
        bold: false,
        ink: theme::PANEL_INK_PRIMARY,
        anchor: TextAnchor::LeftMiddle,
    });
    // 底部白色胶囊：宽 = 文字墨迹宽 + 2 × PADX（原版按文字自适应），文字取胶囊中心
    let ghost_w = panel_ghost_width(tr, opts, c);
    v.push(TextItem {
        name: "test-button",
        source: "PanelContent::test_button",
        text: c.test_button.clone(),
        x: theme::PANEL_GHOST_X + ghost_w / 2.0,
        y: theme::PANEL_GHOST_Y + theme::PANEL_GHOST_H / 2.0,
        pt: theme::PANEL_PT_BUTTON,
        px: px(theme::PANEL_PT_BUTTON),
        bold: false,
        ink: theme::PANEL_INK_ON_LIGHT,
        anchor: TextAnchor::CenterMiddle,
    });
    // ---- 控件层文字（与 panel_controls 的底板共用同一坐标口径）----
    // 深色 / 浅色分段控件：两个选项各占半个胶囊，文字居中
    let seg_pill_w = theme::PANEL_SEG_PILL_W;
    v.push(TextItem {
        name: "seg-dark",
        source: "PanelContent::seg_dark",
        text: c.seg_dark.clone(),
        x: theme::PANEL_SEG_X + theme::PANEL_SEG_PAD + seg_pill_w / 2.0,
        y: theme::PANEL_ROW_STATUS_Y + theme::PANEL_SEG_TEXT_DY,
        pt: theme::PANEL_SEG_PT,
        px: px(theme::PANEL_SEG_PT),
        bold: false,
        ink: theme::PANEL_ACCENT_INK,
        anchor: TextAnchor::CenterMiddle,
    });
    v.push(TextItem {
        name: "seg-light",
        source: "PanelContent::seg_light",
        text: c.seg_light.clone(),
        x: theme::PANEL_SEG_X + theme::PANEL_SEG_PAD + seg_pill_w * 1.5,
        y: theme::PANEL_ROW_STATUS_Y + theme::PANEL_SEG_TEXT_DY,
        pt: theme::PANEL_SEG_PT,
        px: px(theme::PANEL_SEG_PT),
        bold: false,
        ink: theme::PANEL_SEG_INK,
        anchor: TextAnchor::CenterMiddle,
    });
    // 停留时间：橙色圆内数值 + 右侧单位
    v.push(TextItem {
        name: "duration-value",
        source: "PanelContent::duration_value",
        text: c.duration_value.clone(),
        x: theme::PANEL_DUR_CAP_X + theme::PANEL_DUR_CAP_W / 2.0,
        y: theme::PANEL_ROW_DURATION_Y + theme::PANEL_DUR_CAP_DY,
        pt: theme::PANEL_DUR_CAP_PT,
        px: px(theme::PANEL_DUR_CAP_PT),
        bold: true,
        ink: theme::PANEL_DUR_CAP_INK,
        anchor: TextAnchor::CenterMiddle,
    });
    v.push(TextItem {
        name: "duration-unit",
        source: "PanelContent::duration_unit",
        text: c.duration_unit.clone(),
        x: theme::PANEL_DUR_CAP_X
            + theme::PANEL_DUR_CAP_W
            + theme::PANEL_DUR_CAP_GAP
            + theme::PANEL_DUR_UNIT_W / 2.0,
        y: theme::PANEL_ROW_DURATION_Y + theme::PANEL_DUR_UNIT_DY,
        pt: theme::PANEL_DUR_UNIT_PT,
        px: px(theme::PANEL_DUR_UNIT_PT),
        bold: false,
        ink: theme::PANEL_DUR_UNIT_INK,
        anchor: TextAnchor::CenterMiddle,
    });
    // 页脚两枚胶囊链接：等分胶囊宽度，中间留 GAP
    let link_w = (ghost_w - theme::PANEL_LINK_GAP) / 2.0;
    let link_cy = theme::PANEL_FOOT_TEXT_Y + theme::PANEL_FOOT_TEXT_DY + theme::PANEL_FOOT_LINK_DY;
    v.push(TextItem {
        name: "foot-left",
        source: "PanelContent::foot_left",
        text: c.foot_left.clone(),
        x: theme::PANEL_GHOST_X + link_w / 2.0,
        y: link_cy,
        pt: theme::PANEL_FOOT_PT,
        px: px(theme::PANEL_FOOT_PT),
        bold: false,
        ink: theme::PANEL_FOOT_INK,
        anchor: TextAnchor::CenterMiddle,
    });
    v.push(TextItem {
        name: "foot-right",
        source: "PanelContent::foot_right",
        text: c.foot_right.clone(),
        x: theme::PANEL_GHOST_X + ghost_w - link_w / 2.0,
        y: link_cy,
        pt: theme::PANEL_FOOT_PT,
        px: px(theme::PANEL_FOOT_PT),
        bold: false,
        ink: theme::PANEL_FOOT_INK,
        anchor: TextAnchor::CenterMiddle,
    });
    v
}

/// 底部主按钮胶囊宽度（逻辑 px）= 文字墨迹宽 + 2 × `PANEL_GHOST_PADX`。
/// 文字层与控件静态层共用同一口径，保证胶囊底板与文案不错位。
pub fn panel_ghost_width(tr: &TextRenderer, opts: &PanelOptions, c: &PanelContent) -> f32 {
    let s = opts.scale.max(1e-6);
    let spec = FontSpec::yahei(px_per_pt(theme::PANEL_PT_BUTTON, s), false);
    tr.ink_width(&c.test_button, &spec) / s + theme::PANEL_GHOST_PADX * 2.0
}

/// 按超采样倍率把条目画到一张 `scale * ss` 尺寸的透明画布上。
/// 文字图层的底：alpha 全 0，但 RGB 预置成白色。
///
/// 参考工程用 Pillow 的直色图层（RGB 为墨色、alpha 为覆盖率）做 6 倍下采样，
/// 透明区的 RGB 也带着墨色，所以 LANCZOS 在边缘不会把颜色往黑里拉。
/// 画布默认 RGB=0 会破坏直色语义，这里补上。
fn canvas_text_bg(w: u32, h: u32) -> Canvas {
    let mut c = Canvas::new(w, h);
    for px in c.data.chunks_exact_mut(4) {
        px[0] = 255;
        px[1] = 255;
        px[2] = 255;
    }
    c
}

fn paint_items(items: &[TextItem], k: f32, ss: u32, w: u32, h: u32) -> Option<Canvas> {
    // 唯一文字光栅栈：FreeType 同源软件光栅（TextRenderer，异常时显式日志回退 ab_glyph）。
    let tr = TextRenderer::new().ok()?;
    let mut canvas = canvas_text_bg(w, h);
    for it in items {
        let spec = FontSpec::yahei(it.px * ss as f32, it.bold);
        let x = (theme::PANEL_X0 + it.x) * k;
        let y = (theme::PANEL_Y0 + it.y) * k;
        let _ = tr.draw_anchor(&mut canvas, &it.text, x, y, &spec, it.ink, it.anchor);
    }
    Some(canvas)
}

/// 区域平均下采样（近似原版 LANCZOS；文字覆盖率差异 < 1 灰阶）。
pub fn downsample_box(src: &Canvas, factor: u32) -> Canvas {
    if factor <= 1 {
        return src.clone();
    }
    let w = src.width / factor;
    let h = src.height / factor;
    let mut out = Canvas::new(w, h);
    let inv = (factor * factor) as f32;
    // 预乘 alpha 面积平均：边缘像素不会因透明区 RGB 被二次衰减。
    for y in 0..h {
        for x in 0..w {
            let (mut r, mut g, mut b, mut a) = (0.0f32, 0.0f32, 0.0f32, 0.0f32);
            for dy in 0..factor {
                for dx in 0..factor {
                    let px = src.pixel(x * factor + dx, y * factor + dy);
                    let af = px.a as f32 / 255.0;
                    r += px.r as f32 * af;
                    g += px.g as f32 * af;
                    b += px.b as f32 * af;
                    a += af;
                }
            }
            let a_out = a / inv;
            if a_out > 1e-6 && a > 1e-6 {
                out.set_pixel(
                    x,
                    y,
                    Rgba::new(
                        (r / a).round().clamp(0.0, 255.0) as u8,
                        (g / a).round().clamp(0.0, 255.0) as u8,
                        (b / a).round().clamp(0.0, 255.0) as u8,
                        (a_out * 255.0).round().clamp(0.0, 255.0) as u8,
                    ),
                );
            }
        }
    }
    out
}

/// Lanczos 核（`a` 为支撑半径，Pillow `Image.LANCZOS` 取 3.0）。
fn lanczos(x: f32, a: f32) -> f32 {
    let ax = x.abs();
    if ax < 1e-6 {
        return 1.0;
    }
    if ax >= a {
        return 0.0;
    }
    let px = std::f32::consts::PI * x;
    a * px.sin() * (px / a).sin() / (px * px)
}

/// 一维 Lanczos 重采样（`factor` 倍缩小，长度 `out_len`），系数归一化。
fn resample_lanczos(src: &[f32], out_len: usize, factor: u32, a: f32) -> Vec<f32> {
    let factor_f = factor as f32;
    let support = a * factor_f;
    let last = src.len().saturating_sub(1) as i32;
    let mut out = vec![0.0f32; out_len];
    for (x, slot) in out.iter_mut().enumerate() {
        let center = (x as f32 + 0.5) * factor_f - 0.5;
        let lo = (center - support).floor().max(0.0) as i32;
        let hi = (center + support).ceil().min(last as f32) as i32;
        let (mut sum, mut wsum) = (0.0f32, 0.0f32);
        for i in lo..=hi {
            let t = (i as f32 - center) / factor_f;
            let w = lanczos(t, a);
            sum += src[i as usize] * w;
            wsum += w;
        }
        *slot = if wsum.abs() > 1e-6 { sum / wsum } else { 0.0 };
    }
    out
}

/// Lanczos 下采样（复刻 Pillow `Image.resize(..., Image.LANCZOS)`：四通道独立、带振铃）。
pub fn downsample_lanczos(src: &Canvas, factor: u32) -> Canvas {
    if factor <= 1 {
        return src.clone();
    }
    const A: f32 = 3.0;
    let sw = src.width as usize;
    let sh = src.height as usize;
    let ow = sw / factor as usize;
    let oh = sh / factor as usize;
    let mut out = Canvas::new(ow as u32, oh as u32);
    let mut row = vec![0.0f32; sw];
    let mut tmp = vec![0.0f32; ow * sh * 4];
    // 水平方向：逐通道逐行
    for y in 0..sh {
        for ch in 0..4 {
            for (x, slot) in row.iter_mut().enumerate() {
                let p = src.pixel(x as u32, y as u32);
                *slot = match ch {
                    0 => p.r as f32,
                    1 => p.g as f32,
                    2 => p.b as f32,
                    _ => p.a as f32,
                };
            }
            let res = resample_lanczos(&row, ow, factor, A);
            // Pillow 的水平 pass 结果落在 UINT8 缓冲区，随后才做垂直 pass。
            // 复刻这一量化点，否则边缘会出现 Pillow 不会有的超范围振铃。
            for (x, v) in res.iter().enumerate() {
                tmp[((y * ow + x) * 4) + ch] = v.round().clamp(0.0, 255.0);
            }
        }
    }
    // 垂直方向：逐通道逐列
    let mut col = vec![0.0f32; sh];
    let mut col_out = vec![0.0f32; oh];
    for x in 0..ow {
        for ch in 0..4 {
            for y in 0..sh {
                col[y] = tmp[((y * ow + x) * 4) + ch];
            }
            col_out.copy_from_slice(&resample_lanczos(&col, oh, factor, A));
            for (y, v) in col_out.iter().enumerate() {
                let px = out.pixel(x as u32, y as u32);
                let val = v.round().clamp(0.0, 255.0) as u8;
                let next = match ch {
                    0 => Rgba::new(val, px.g, px.b, px.a),
                    1 => Rgba::new(px.r, val, px.b, px.a),
                    2 => Rgba::new(px.r, px.g, val, px.a),
                    _ => Rgba::new(px.r, px.g, px.b, val),
                };
                out.set_pixel(x as u32, y as u32, next);
            }
        }
    }
    out
}

/// 原版文字清晰层超采样倍率（`_SS = 6`，v0.3.5beta2 由 4 提到 6）。
pub const TEXT_SS: u32 = 6;

/// 按 `WC_PANEL_DS` 选择下采样核（缺省 `lanczos`，与原版 `_panel_static_layer` 一致；
/// `WC_PANEL_DS=box` 仅作历史对照实验）。
pub fn downsample_by_env(src: &Canvas, factor: u32) -> Canvas {
    match std::env::var("WC_PANEL_DS").as_deref() {
        Ok("box") => downsample_box(src, factor),
        _ => downsample_lanczos(src, factor),
    }
}

/// 只渲染文字层（透明底），尺寸 = 面板画布。
pub fn render_panel_text_layer(opts: &PanelOptions, c: &PanelContent, ss: u32) -> Option<Canvas> {
    let ss = ss.max(1);
    let s = opts.scale;
    let k = s * ss as f32;
    let (w, h) = opts.canvas_size();
    let items = {
        let tr = TextRenderer::new().ok()?;
        panel_text_items(&tr, opts, c)
    };
    let big = paint_items(&items, k, ss, w * ss, h * ss)?;
    // 诊断开关：把超采样原始层落盘，供与 Pillow 4x 层逐像素对照
    if let Some(p) = std::env::var_os("WC_PANEL_SAVE_SS") {
        let _ = big.save_png(std::path::Path::new(&p));
    }
    Some(downsample_by_env(&big, ss))
}

/// 静态层 + 文字层，叠加到给定背景上（用于与 `assets/01-panel.png` diff）。
pub fn render_panel_content_over(
    opts: &PanelOptions,
    bg: &Canvas,
    c: &PanelContent,
    ss: u32,
) -> Option<Canvas> {
    let mut base = render_panel_over(opts, bg)?;
    // 顺序固定：控件底板在下、文字在上，否则白色胶囊会把深色文字盖掉
    let controls = crate::panel_controls::render_panel_controls_layer(opts, c, ss)?;
    base.alpha_composite(&controls);
    let text = render_panel_text_layer(opts, c, ss)?;
    base.alpha_composite(&text);
    Some(base)
}

/// 文字条目 → JSON 数组（写进 meta，含参数化来源说明）。
pub fn text_items_meta_json(items: &[TextItem]) -> String {
    let mut out = String::from("[\n");
    for (i, it) in items.iter().enumerate() {
        let anchor = match it.anchor {
            TextAnchor::LeftMiddle => "lm",
            TextAnchor::RightMiddle => "rm",
            TextAnchor::CenterMiddle => "mm",
            TextAnchor::LeftTop => "lt",
        };
        out.push_str(&format!(
            concat!(
                "    {{\"name\": \"{}\", \"source\": \"{}\", \"text\": \"{}\", ",
                "\"x\": {:.2}, \"y\": {:.2}, \"pt\": {}, \"px\": {}, \"bold\": {}, ",
                "\"anchor\": \"{}\", \"ink\": [{},{},{},{}]}}",
                "{}\n"
            ),
            it.name,
            it.source,
            it.text.replace('"', "\\\""),
            it.x,
            it.y,
            it.pt,
            it.px,
            it.bold,
            anchor,
            it.ink.r,
            it.ink.g,
            it.ink.b,
            it.ink.a,
            if i + 1 == items.len() { "" } else { "," },
        ));
    }
    out.push_str("  ]");
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn px_per_pt_matches_original_rounding() {
        // 原版 _pt2px(13.75, 1) = ceil(18.333) = 19
        assert_eq!(px_per_pt(13.75, 1.0), 19.0);
        assert_eq!(px_per_pt(9.0, 1.0), 12.0);
        assert_eq!(px_per_pt(9.75, 1.0), 13.0);
        assert_eq!(px_per_pt(12.75, 1.0), 17.0);
        assert_eq!(px_per_pt(12.0, 1.0), 16.0);
        assert_eq!(px_per_pt(13.5, 1.0), 18.0);
    }

    #[test]
    fn content_reference_is_not_empty() {
        let c = PanelContent::reference();
        for s in [
            &c.title,
            &c.version,
            &c.author,
            &c.duration_row,
            &c.login_row,
            &c.color_row,
            &c.system_group,
            &c.tray_row,
            &c.boot_row,
            &c.test_button,
            &c.mark,
        ] {
            assert!(!s.is_empty());
        }
    }

    #[test]
    fn downsample_box_averages_uniform_colour() {
        let mut src = Canvas::filled(8, 8, Rgba::new(10, 20, 30, 255));
        src.set_pixel(0, 0, Rgba::new(10, 20, 30, 255));
        let out = downsample_box(&src, 2);
        assert_eq!((out.width, out.height), (4, 4));
        assert_eq!(out.pixel(1, 1), Rgba::new(10, 20, 30, 255));
    }

    #[test]
    fn text_items_cover_all_reference_rows() {
        let Ok(tr) = TextRenderer::new() else {
            return;
        };
        let opts = PanelOptions::default();
        let items = panel_text_items(&tr, &opts, &PanelContent::reference());
        // 前 11 条为按行主文案（自上而下），后 6 条按组件追加（分段开关/时长数值/底部链接）。
        assert_eq!(items.len(), 17, "面板文字条目共 17 条");
        let expected = [
            "title", "version", "author", "row-duration", "row-login", "mark-login",
            "row-color", "group-system", "row-tray", "row-boot", "test-button",
            "seg-dark", "seg-light", "duration-value", "duration-unit", "foot-left", "foot-right",
        ];
        for name in expected {
            assert_eq!(
                items.iter().filter(|it| it.name == name).count(),
                1,
                "条目 {name} 缺失或重复"
            );
        }
        // 11 条主行文案仍按自上而下排布。
        let row_items: Vec<&TextItem> = items
            .iter()
            .filter(|it| expected[..11].contains(&it.name) && it.name != "mark-login")
            .collect();
        let mut last = f32::MIN;
        for it in row_items {
            assert!(it.y >= last, "{} 行位乱序", it.name);
            last = it.y;
        }
    }

    #[test]
    fn version_follows_title_ink_width() {
        let Ok(tr) = TextRenderer::new() else {
            return;
        };
        let opts = PanelOptions::default();
        let items = panel_text_items(&tr, &opts, &PanelContent::reference());
        let title = items.iter().find(|i| i.name == "title").unwrap();
        let ver = items.iter().find(|i| i.name == "version").unwrap();
        assert!(ver.x > title.x + 100.0, "版本号应跟在标题墨迹之后");
        assert_eq!(ver.y, theme::PANEL_ROW_TITLE_Y + theme::PANEL_VERSION_DY);
    }
}
