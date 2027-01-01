//! 主题常量：几何量、配色、描边剖面、外阴影、文字排版。
//!
//! 所有数值均来自参考图 `assets/02-toast.png`（426x162，scale=1）的逐像素实测
//! 与反解（见 stage-1 报告），渲染代码只允许引用本模块常量，不得内联魔法数，
//! 以便后续面板 / 控制面板 / 更新弹窗复用同一套视觉参数。
//!
//! 反解口径（重要）：
//! - 参考图是 **RGB 无 alpha** 的截图，等价于「RGBA 合成到纯黑背景」后的结果，
//!   因此本模块里所有透明度都能用 `over_black = a * C + (1 - a) * 底色` 反算。
//! - 底色 flat fill = (17,21,30) alpha 241，over black 恰好是 (16,20,28)。
//! - 描边覆盖率按「1px 一路」的阶梯表示（depth∈[k,k+1) 取第 k 个 tap），
//!   阶梯值由实测 RGB 用 `tap = (实测 - 16.07) / (232 - 16.07)` 反解得到。

use crate::color::Rgba;

// ===================== 画布 =====================

/// 画布宽（与参考图一致）。
pub const CANVAS_W: u32 = 426;
/// 画布高（与参考图一致）。
pub const CANVAS_H: u32 = 162;

// ===================== 玻璃区几何（外沿，含 1px 纯黑过渡带）=====================

/// 玻璃区左外沿 x。参考图实测 x=24 为 (0,0,0) 过渡带，x=25 起进入描边。
pub const GLASS_X0: f32 = 24.0;
/// 玻璃区上外沿 y（y=24 同样是 (0,0,0) 过渡带）。
pub const GLASS_Y0: f32 = 24.0;
/// 玻璃区右外沿 x（x=407 为 (0,0,0)，x=406 为中间调）。
pub const GLASS_X1: f32 = 408.0;
/// 玻璃区下外沿 y（y=137 为 (0,0,0)，y=136 为中间调）。
pub const GLASS_Y1: f32 = 138.0;
/// 圆角半径。对四角 42x42 区域做径向半径扫描（24 组），r=30.0 误差最小。
pub const GLASS_RADIUS: f32 = 30.0;

// ===================== 配色 =====================

/// 玻璃底色（flat fill，无顶部渐变）。
pub const GLASS_FILL: Rgba = Rgba::new(17, 21, 30, 241);
/// 描边主色。实测高光峰值 (207,210,215) 由它在覆盖率 0.884 时合成得到。
pub const GLASS_BORDER: Rgba = Rgba::new(232, 234, 238, 255);

/// 边缘衰减圈数（0 = 不做 fade；参考图四角为硬边）。
pub const GLASS_FADE: u32 = 0;

// ===================== 描边剖面（覆盖率的 1px 阶梯）=====================
//
// 下标 = depth.floor()，depth 为到玻璃区外沿的内向距离（px）。
// [0] 过渡带（不用，见 FRAME_GAP_*），[1] 中间调（1px），[2] 高光峰值（1px，
// 峰值 210 由 GLASS_BORDER 在该覆盖率下合成得到），[3] 衰减第 1 路，
// [4] 衰减第 2 路；depth ≥ 5 起为纯底色。

/// 左侧描边覆盖率阶梯：实测直边（y 56..104）灰阶 x=24..29 → (0/117.2/207.0/80.1/35.0/16.0)，
/// 用逐通道 `tap = (实测 - fill) / (border - fill)` 反解后取三通道均值。
pub const FRAME_TAPS_LEFT: [f32; 5] = [0.0000, 0.4694, 0.8863, 0.2960, 0.0863];
/// 右侧：实测 x=407..402 灰阶 (0/120.1/206.3/60.6/24.9/16.0)。
pub const FRAME_TAPS_RIGHT: [f32; 5] = [0.0000, 0.4826, 0.8811, 0.2057, 0.0405];
/// 上侧：实测 y=24..29 灰阶 (0/126.0/207.3/80.3/35.1/16.0)。
pub const FRAME_TAPS_TOP: [f32; 5] = [0.0000, 0.5093, 0.8861, 0.2963, 0.0867];
/// 下侧：实测 y=137..132 灰阶 (0/117.0/206.6/60.7/25.2/16.3)。
pub const FRAME_TAPS_BOTTOM: [f32; 5] = [0.0000, 0.4630, 0.8810, 0.2063, 0.0416];

/// 最外 1px（0 ≤ depth < 1）在参考图里四面都是纯黑 (0,0,0)，即无残留。
/// 单独留出这组常量是为了将来给其它弹窗复用时能表达「过渡带残留」。
pub const FRAME_GAP_LEFT: f32 = 0.0000;
/// 右侧过渡带残留 alpha（同左侧，实测 6 灰阶）。
pub const FRAME_GAP_RIGHT: f32 = 0.0000;
/// 上侧过渡带残留 alpha（实测 (0,0,0)）。
pub const FRAME_GAP_TOP: f32 = 0.0000;
/// 下侧过渡带残留 alpha（实测 (0,0,0)）。
pub const FRAME_GAP_BOTTOM: f32 = 0.0000;

// ===================== 外侧 1px 亮环 =====================
//
// 玻璃区外 1px 实测（直边区间内）：左 (39.2,39.3,41.3)、右 (39.2,39.3,41.3)、
// 上 (68,69,71)、下 (27,27,28)。四向分别反解 alpha，圆角处按外法线加权插值。

/// 亮环颜色（合成到黑底即为灰阶本身）。
pub const HALO_COLOR: Rgba = Rgba::new(232, 234, 238, 255);
/// 左侧亮环 alpha（实测 39.2/232）。
pub const HALO_ALPHA_LEFT: f32 = 0.1700;
/// 右侧亮环 alpha（实测 39.2/232，与左侧一致）。
pub const HALO_ALPHA_RIGHT: f32 = 0.1700;
/// 向上方向亮环 alpha（68/234）。
pub const HALO_ALPHA_TOP: f32 = 0.2950;
/// 向下方向亮环 alpha（27/234）。
pub const HALO_ALPHA_BOTTOM: f32 = 0.1165;

// ===================== 外阴影 =====================
//
// 反向拟合结论：参考图**没有**外阴影。
// 实测扫描 (x<23 || x>408 || y<23 || y>138) && y<157 的 6350 个像素，非零像素数为 0，
// 全部为 (0,0,0)；唯一可见的外扩来自紧贴描边的 1px 亮环（side 39 / top 68 / bottom 27）。
// 即 alpha·G(σ) 在 1px 之外已经低于 1/255 量化阈值：若硬套 σ=7.5、alpha=0.35，
// 2.95σ≈22px 处仍有 0.35·exp(-11)=5e-6·255≈0，但 3px 处会给出 alpha≈0.09 → 灰阶 23，
// 与实测 (0,0,0) 矛盾。故拟合结果为 alpha=0（阴影层不参与 toast 合成）。
// paint_shadow 保留实现与参数，供有壁纸底的真实桌面合成使用。

/// 外阴影高斯 sigma（参考图未观测到阴影，仅作为真实桌面合成时的预览参量）。
pub const SHADOW_SIGMA: f32 = 0.0;
/// 盒式模糊层数（0 = 关闭阴影层）。
pub const SHADOW_LAYERS: u32 = 0;
/// 外阴影峰值 alpha（反向拟合结果：0，参考图玻璃区外全黑）。
pub const SHADOW_ALPHA: f32 = 0.0;
/// 外阴影颜色。
pub const SHADOW_COLOR: Rgba = Rgba::new(0, 0, 0, 255);
/// 外阴影垂直偏移（参考图上下对称，取 0）。
pub const SHADOW_OFFSET_Y: f32 = 0.0;

// ===================== 文字 =====================

/// 字体族。
pub const FONT_FAMILY: &str = "Microsoft YaHei";

/// tag 行字号（px）。实测「微信」两字宽 24px ⇒ 12px/字。
pub const FONT_PX_TAG: f32 = 12.0;
/// title 行字号（px）。「WeChatNotifier」实测宽 127px。
pub const FONT_PX_TITLE: f32 = 16.0;
/// body 行字号（px）。「这是一条测试弹窗」8 字实测宽 112px ⇒ 14px/字。
pub const FONT_PX_BODY: f32 = 14.0;

/// tag 是否加粗。
pub const FONT_BOLD_TAG: bool = false;
/// title 是否加粗（参考图 title 出现纯 255 白峰，为常规 bold 渲染）。
pub const FONT_BOLD_TITLE: bool = true;
/// body 是否加粗。
pub const FONT_BOLD_BODY: bool = false;

/// tag 文字色：峰值实测 (174,172,169)，反解得 (242,237,228) @ alpha 179。
pub const TEXT_COLOR_TAG: Rgba = Rgba::new(242, 237, 228, 179);
/// title 文字色：峰值实测 (255,255,255)。
pub const TEXT_COLOR_TITLE: Rgba = Rgba::new(255, 255, 255, 255);
/// body 文字色：峰值实测 (221,217,209)，反解得 (242,237,228) @ alpha 231。
pub const TEXT_COLOR_BODY: Rgba = Rgba::new(242, 237, 228, 231);

/// 文字左边界相对玻璃区外沿的缩进（18 ⇒ content_x = 42，与实测一致）。
pub const TEXT_INSET_X: f32 = 18.0;
/// 文字右边界相对玻璃区外沿的缩进（用于省略号截断）。
pub const TEXT_INSET_RIGHT: f32 = 12.0;

/// tag 行行顶 y（相对玻璃区外沿）。实测 tag 墨迹 y=40..51。
pub const ROW_TAG_Y: f32 = 13.8;
/// title 行行顶 y（相对玻璃区外沿）。实测 title 墨迹 y=64..77。
pub const ROW_TITLE_Y: f32 = 36.1;
/// body 行行顶 y（相对玻璃区外沿）。实测 body 墨迹 y=85..98。
pub const ROW_BODY_Y: f32 = 58.2;

// ===================== 面板静态层（阶段二）=====================
//
// 口径与 toast 不同：`assets/01-panel.png` 不是合到纯黑底，而是桌面壁纸透出来的
// 真实截图，因此面板底色按「不透明底色 over 壁纸」建模：
//   out = PANEL_FILL * (240/255) + B * (1 - 240/255)
// 在 65% 的纯底板像素上用 B 反解求得的残差 MAE = 0.66，说明模型成立（见 stage-2 报告）。

/// 面板画布宽（截图画布，含四周 26px 阴影外扩）。
pub const PANEL_CANVAS_W: u32 = 492;
/// 面板画布高。
pub const PANEL_CANVAS_H: u32 = 584;

/// 面板玻璃区左外沿（x=26 为 1px 描边高光峰）。
pub const PANEL_X0: f32 = 26.0;
/// 面板玻璃区上外沿（y=26 为描边高光峰）。
pub const PANEL_Y0: f32 = 26.0;
/// 面板玻璃区右外沿（右外沿 open 区间，x=465 为描边高光峰）。
pub const PANEL_X1: f32 = 466.0;
/// 面板玻璃区下外沿（y=557 为描边高光峰）。
pub const PANEL_Y1: f32 = 558.0;
/// 圆角半径（原版 `GS_RADIUS = 28`）。
pub const PANEL_RADIUS: f32 = 28.0;

/// 面板底色（原版 `PANEL_DARK_FILL`，alpha 240）。
pub const PANEL_FILL: Rgba = Rgba::new(20, 20, 22, 240);
/// 面板描边色（原版 `GS_LINE`，实测 1px 高光峰 (232,234,238)）。
pub const PANEL_BORDER: Rgba = Rgba::new(232, 234, 238, 255);
/// 描边宽度（px）。
pub const PANEL_BORDER_W: f32 = 1.0;

/// 内高光：原版 `GS_HW = 1.5`、`GS_HA = 56`，内缩 1px 后向内描边 1.5px。
pub const PANEL_HL_WIDTH: f32 = 1.5;
/// 内高光峰值 alpha（0..255 口径 56 ⇒ 0.2196）。
pub const PANEL_HL_ALPHA: f32 = 56.0 / 255.0;
/// 内高光的对角衰减种子（原版 `_diag_mask` 的 2x2 种子，左上最亮）。
pub const PANEL_HL_DIAG_TL: f32 = 255.0;
/// 内高光对角衰减种子：右上。
pub const PANEL_HL_DIAG_TR: f32 = 200.0;
/// 内高光对角衰减种子：左下。
pub const PANEL_HL_DIAG_BL: f32 = 200.0;
/// 内高光对角衰减种子：右下（最暗）。
pub const PANEL_HL_DIAG_BR: f32 = 66.0;

/// 外阴影垂直偏移（原版 `GS_DY = 6`）。
pub const PANEL_SHADOW_OFFSET_Y: f32 = 6.0;
/// 外阴影高斯 sigma（原版 `GS_SBLUR = 10`）。
pub const PANEL_SHADOW_SIGMA: f32 = 10.0;
/// 外阴影峰值 alpha。
///
/// 原版玻璃壳通用常量为 `GS_SA = 0.05`，但阶段二实测 `assets/01-panel.png`
/// 面板外侧（上边 y=24、右边 x=467+、下边 y=559+）与桌面壁纸逐像素同值，
/// 不存在 blur 宽阴影，故面板渲染默认关闭宽阴影，只保留常量口径不启用。
pub const PANEL_SHADOW_ALPHA: f32 = 0.0;

/// 面板外缘 1px 暗环 alpha（0.3843 = 98/255）。
///
/// 实测：紧贴玻璃区外沿的 1px 上，壁纸被压暗的固定比例 ——
/// 上 (236,244,244)→(145,149,151) 0.386/0.389/0.381、
/// 右 (222,234,237)→(136,143,146) 0.387/0.389/0.384、
/// 下 (202,219,224)→(126,135,140) 0.376/0.384/0.375，取均值 0.3843。
/// 原版成因是 4 倍超采样贴图 LANCZOS 缩回时非预乘 alpha 产生的边缘压暗，
/// 复刻时按 1px 半透明黑环绘制。
pub const PANEL_EDGE_RING_ALPHA: f32 = 98.0 / 255.0;

/// 面板外缘 1px 暗环的宽度（px）。
pub const PANEL_EDGE_RING_W: f32 = 1.0;

/// 圆角弧段的边缘压暗峰值 alpha（0.478 = 122/255）。
///
/// 实测：直边外侧 1px 的压暗是 0.386，圆角弧段的压暗不是常数而是随像素中心到
/// 圆弧的距离（sdf，px）线性衰减——越贴近弧线越暗：
///
/// | sdf | 实测压暗比例 |
/// | --- | --- |
/// | 0.29 | 0.478 |
/// | 0.40 | 0.412 |
/// | 0.50 | 0.371 |
/// | 0.71 | 0.118 |
/// | 0.89 | 0.000 |
///
/// 拟合 `a(d) = A0 - K * d`，见 [`PANEL_EDGE_RING_CORNER_A0`] /
/// [`PANEL_EDGE_RING_CORNER_K`]。早期用常数 26/255 近似时弧带 MAE 7.8、
/// 弧向单点最大差 64。
pub const PANEL_EDGE_RING_CORNER_ALPHA: f32 = 122.0 / 255.0;

/// 弧带压暗拟合直线的截距 `A0`（见 [`PANEL_EDGE_RING_CORNER_ALPHA`]）。
pub const PANEL_EDGE_RING_CORNER_A0: f32 = 0.709;

/// 弧带压暗拟合直线的斜率 `K`（每 px sdf 衰减量）。
pub const PANEL_EDGE_RING_CORNER_K: f32 = 0.797;

/// 面板纯色底的旧别名（保持阶段一导出，等价于 [`PANEL_FILL`]）。
pub const PANEL_SOLID: Rgba = PANEL_FILL;

// ─────────────────────────────────────────────────────────────────────────────
// 面板内容层（阶段三）：文字与控件
//
// 坐标口径：内容区以玻璃区内沿左上角 (PANEL_X0, PANEL_Y0) 为原点，尺寸 440x532
// （= 原版 PANEL_W / PANEL_H）。下列 *_X / *_Y 全部是**内容区坐标**，渲染时统一
// 加 PANEL_X0 / PANEL_Y0 平移到画布。
// 字号口径：原版 P_FONT 用 pt，本模块照抄 pt，渲染时按 `ceil(pt * s * 96 / 72)`
// 折成像素字号（与原版 `_pt2px` 一致）。
// ─────────────────────────────────────────────────────────────────────────────

/// 内容区宽度（原版 PANEL_W）。
pub const PANEL_CONTENT_W: f32 = 440.0;
/// 内容区高度（原版 PANEL_H）。
pub const PANEL_CONTENT_H: f32 = 532.0;
/// 内容左右边距（原版 P_M）。
pub const PANEL_PAD_X: f32 = 26.0;
/// 内容右缘 x（= W - PAD_X，原版 right）。
pub const PANEL_RIGHT: f32 = PANEL_CONTENT_W - PANEL_PAD_X;

// ── 文字配色：按「样式角色」命名，供界面其它弹窗复用 ──
/// 一级文字（标题、行名，原版 P_CREAM）。
pub const PANEL_INK_PRIMARY: Rgba = Rgba::new(242, 237, 228, 255);
/// 二级文字（版本号、署名、分组标签，原版 P_C3）。
pub const PANEL_INK_MUTED: Rgba = Rgba::new(242, 237, 228, 96);
/// 必填星号（原版半透明奶油白）。
pub const PANEL_INK_MARK: Rgba = Rgba::new(242, 237, 228, 150);
/// 白底胶囊上的深色字（原版 (26,26,28)）。
pub const PANEL_INK_ON_LIGHT: Rgba = Rgba::new(26, 26, 28, 255);
/// 标题 / 停留时间行名 / 时长单位墨色：参考图实测文字 core 为纯白（255/255/255）
pub const PANEL_INK_BRIGHT: Rgba = Rgba::new(255, 255, 255, 255);
/// 面板标题墨色（实拍墨心 245,242,234，比 PRIMARY 略亮）。
pub const PANEL_INK_TITLE: Rgba = Rgba::new(245, 242, 234, 255);
/// 版本号墨色：与 MUTED 同透明度、色值提至纯白（参考图 core 实测 255）
pub const PANEL_INK_VERSION: Rgba = Rgba::new(255, 255, 255, 96);
/// 标题行亚像素位移（对齐参考图墨迹重心）
pub const PANEL_TITLE_DX: f32 = -0.1;
pub const PANEL_TITLE_DY: f32 = 0.1;
/// 停留时间行名亚像素位移
pub const PANEL_DUR_LABEL_DX: f32 = -0.2;
/// 时长单位亚像素位移
pub const PANEL_DUR_UNIT_DY: f32 = 0.2;
/// 页脚链接亚像素位移
pub const PANEL_FOOT_LINK_DY: f32 = 0.1;

// ── 字号（pt，原版 P_FONT）──
/// 标题。
pub const PANEL_PT_TITLE: f32 = 13.75;
/// 版本号。
pub const PANEL_PT_VERSION: f32 = 9.0;
/// 署名。
pub const PANEL_PT_AUTHOR: f32 = 9.0;
/// 分组标签。
pub const PANEL_PT_GROUP: f32 = 9.75;
/// 列表行。
pub const PANEL_PT_ROW: f32 = 12.75;
/// 按钮文字。
pub const PANEL_PT_BUTTON: f32 = 12.0;
/// 必填星号。
pub const PANEL_PT_MARK: f32 = 13.5;

// ── 行位置（内容区坐标；文字用 lm / mm 锚点，故 y 为行中线）──
/// 标题行。
pub const PANEL_ROW_TITLE_Y: f32 = 36.0;
/// 状态行（署名右对齐）。
pub const PANEL_ROW_STATUS_Y: f32 = 74.0;
/// 「弹窗停留时间」行。
pub const PANEL_ROW_DURATION_Y: f32 = 148.0;
/// 「微信自动登录」行。
pub const PANEL_ROW_LOGIN_Y: f32 = 196.0;
/// 「修改弹窗颜色」行。
pub const PANEL_ROW_COLOR_Y: f32 = 244.0;
/// 「系统」分组标签行。
pub const PANEL_GROUP_SYSTEM_Y: f32 = 292.0;
/// 「托盘图标」行。
pub const PANEL_ROW_TRAY_Y: f32 = 320.0;
/// 「开机自启」行。
pub const PANEL_ROW_BOOT_Y: f32 = 368.0;

/// 标题与版本号之间的水平间距（原版 `P_M + tw_title + 10`）。
pub const PANEL_VERSION_GAP: f32 = 9.2;
/// 版本号相对标题行中线的下移量（原版 `P_Y_TITLE + 1`）。
pub const PANEL_VERSION_DY: f32 = 0.9;

/// 底部白色胶囊左边（原版 `L["ghost"]` 的 x）。
pub const PANEL_GHOST_X: f32 = 26.0;
/// 底部白色胶囊上边（原版 `P_Y_GHOST`）。
pub const PANEL_GHOST_Y: f32 = 430.0;
/// 底部白色胶囊高度（原版 `P_GHOST_H`）。
pub const PANEL_GHOST_H: f32 = 48.0;
/// 胶囊左右留白（原版 `P_GHOST_PADX`；宽 = 文字墨迹宽 + 2 × 本值）。
pub const PANEL_GHOST_PADX: f32 = 24.0;

/// 必填星号与行名墨迹右缘的水平间距（原版 `P_MARK_GAP`）。
pub const PANEL_MARK_GAP: f32 = 4.0;
/// 必填星号相对行名墨迹顶部的下移量（原版 `P_MARK_DY = -1`；
/// 换用同源 FreeType `lt` 后实测参考图星号墨迹顶为 y=213、`-1` 时落 214，取 `-2` 精确对齐）。
pub const PANEL_MARK_DY: f32 = -2.0;

// ─────────────────────────────────────────────────────────────────────────────
// 控制面板控件层（阶段三 · 第二步：`panel_controls`）
//
// 逐条对照原版 `_panel_render_controls`（wechat_notifier.py L5992-6275）、
// `_sw_draw`（L5846）与 `_panel_layout`（L5527-5666）。坐标一律是**内容区坐标**
// （原点 = 玻璃区内沿左上角 = 画布 (26,26)），命名按「样式角色」而非控件实例名。
// ─────────────────────────────────────────────────────────────────────────────

/// 强调橙 `P_ACC`：开态开关轨道、停留时间圆胶囊、分段控件选中格、退出圆钮。
pub const PANEL_ACCENT: Rgba = Rgba::new(232, 168, 92, 255);
/// 强调橙上的墨色 `P_ACC_INK`（电源符号、分段控件选中格文字）。
pub const PANEL_ACCENT_INK: Rgba = Rgba::new(24, 18, 10, 255);
/// 次要墨色 `P_C2`（颜色胶囊的展开箭头）。
pub const PANEL_INK_SECONDARY: Rgba = Rgba::new(242, 237, 228, 170);

// ── 果冻开关 `_sw_draw` ──
/// 开关轨道宽 `P_SW_W`。
pub const PANEL_SW_W: f32 = 52.0;
/// 开关轨道高 `P_SW_H`。
pub const PANEL_SW_H: f32 = 30.0;
/// 关态轨道底色 `_SW_TRACK_OFF`（开态与 [`PANEL_ACCENT`] 按开度线性插值）。
pub const PANEL_SW_TRACK_OFF: Rgba = Rgba::new(255, 255, 255, 34);
/// 旋钮底色 `_SW_KNOB`。
pub const PANEL_SW_KNOB: Rgba = Rgba::new(250, 247, 241, 255);
/// 旋钮直径相对轨道高的内缩量（原版 `knob0 = th - 8`）。
pub const PANEL_SW_KNOB_INSET: f32 = 8.0;
/// 关态旋钮左沿离轨道左沿的距离（原版 `cx = x + 4 + knob0/2`）。
pub const PANEL_SW_KNOB_PAD: f32 = 4.0;

// ── 停留时间圆胶囊 ──
/// 圆胶囊直径 `P_DUR_CAP_W`（= 开关高）。
pub const PANEL_DUR_CAP_W: f32 = 30.0;
/// 圆胶囊数字字体族（原版 `P_DUR_CAP_FONTS` 首选 Arial Rounded MT Bold）。
pub const PANEL_DUR_CAP_FAMILY: &str = "Arial Rounded MT Bold";
/// 圆胶囊数字字号 `P_DUR_CAP_PT`。
pub const PANEL_DUR_CAP_PT: f32 = 13.0;
/// 圆胶囊数字墨色 `P_DUR_CAP_INK`。
pub const PANEL_DUR_CAP_INK: Rgba = Rgba::new(255, 255, 255, 255);
/// 圆胶囊数字基线微调 `P_DUR_CAP_DY`。
pub const PANEL_DUR_CAP_DY: f32 = 0.3;
/// 圆胶囊描边（常态白 46，悬停白 86）。
pub const PANEL_DUR_CAP_LINE: Rgba = Rgba::new(255, 255, 255, 46);
/// 「秒」字列宽 `P_UNIT_W`。
pub const PANEL_UNIT_W: f32 = 18.0;
/// 「秒」字列与胶囊的水平间距 `P_UNIT_GAP`。
pub const PANEL_UNIT_GAP: f32 = 6.0;
/// 「秒」字字号 `P_DUR_UNIT_PT`。
pub const PANEL_DUR_UNIT_PT: f32 = 12.75;
/// 「秒」字墨色 `P_DUR_UNIT_INK`。
pub const PANEL_DUR_UNIT_INK: Rgba = Rgba::new(255, 255, 255, 255);

// ── 关闭胶囊（正圆 32×32）──
/// 关闭胶囊外框边长 `P_CTRL_CELL_W × P_CTRL_H`。
pub const PANEL_CTRL_SIZE: f32 = 32.0;
/// 关闭胶囊底色 `P_CLOSE_FILL`。
pub const PANEL_CLOSE_FILL: Rgba = Rgba::new(255, 255, 255, 26);
/// 关闭胶囊描边 `P_CLOSE_LINE`。
pub const PANEL_CLOSE_LINE: Rgba = Rgba::new(255, 255, 255, 66);
/// 关闭 × 墨色 `P_CLOSE_INK`。
pub const PANEL_CLOSE_INK: Rgba = Rgba::new(242, 237, 228, 235);
/// 关闭 × 半对角线长 `P_CTRL_GLYPH`。
pub const PANEL_CLOSE_GLYPH: f32 = 6.2;
/// 关闭 × 与电源圆环的描边宽 `P_CTRL_GLYPH_W`。
pub const PANEL_GLYPH_W: f32 = 1.5;

// ── 深色｜浅色分段控件 ──
/// 分段控件外框宽 `P_SEG_W`。
pub const PANEL_SEG_W: f32 = 88.0;
/// 分段控件外框高 `P_SEG_H`。
pub const PANEL_SEG_H: f32 = 20.0;
/// 选中格相对外框的内缩 `P_SEG_PAD`。
pub const PANEL_SEG_PAD: f32 = 2.0;
/// 分段控件轨道底色 `P_SEG_TRACK`。
pub const PANEL_SEG_TRACK: Rgba = Rgba::new(255, 255, 255, 18);
/// 分段控件未选中文字色 `P_SEG_INK`。
pub const PANEL_SEG_INK: Rgba = Rgba::new(242, 237, 228, 170);
/// 分段控件文字字号 `P_SEG_PT`。
pub const PANEL_SEG_PT: f32 = 8.25;
/// 分段控件文字基线微调（原版 `+0.3`）。
pub const PANEL_SEG_TEXT_DY: f32 = 0.3;

// ── 颜色胶囊（与开关同尺寸的 52×30 胶囊）──
/// 颜色胶囊旋钮底色（= 当前弹窗底色，参数化）。
pub const PANEL_RGB_KNOB: Rgba = Rgba::new(20, 20, 22, 255);
/// 颜色胶囊旋钮第一层描边（黑 92）。
pub const PANEL_RGB_KNOB_LINE: Rgba = Rgba::new(0, 0, 0, 92);
/// 颜色胶囊旋钮第二层描边（白 205）。
pub const PANEL_RGB_KNOB_LINE2: Rgba = Rgba::new(255, 255, 255, 205);
/// 颜色胶囊展开箭头半宽。
pub const PANEL_RGB_CHEVRON_W: f32 = 3.6;
/// 颜色胶囊展开箭头半高。
pub const PANEL_RGB_CHEVRON_H: f32 = 2.2;
/// 颜色胶囊展开箭头距右沿的距离。
pub const PANEL_RGB_CHEVRON_RIGHT: f32 = 9.0;
/// 颜色胶囊展开箭头垂直微调（原版 `-0.4`）。
pub const PANEL_RGB_CHEVRON_DY: f32 = -0.4;

// ── 底栏：测试弹窗白胶囊 + 两枚链接胶囊 + 退出圆钮 ──
/// 测试弹窗胶囊填充（恒定纯白）。
pub const PANEL_GHOST_FILL: Rgba = Rgba::new(255, 255, 255, 255);
/// 测试弹窗胶囊描边（黑 26）。
pub const PANEL_GHOST_LINE: Rgba = Rgba::new(0, 0, 0, 26);
/// 链接胶囊填充 `P_FOOT_FILL`。
pub const PANEL_FOOT_FILL: Rgba = Rgba::new(255, 255, 255, 26);
/// 链接胶囊描边 `P_FOOT_LINE`。
pub const PANEL_FOOT_LINE: Rgba = Rgba::new(255, 255, 255, 66);
/// 链接胶囊文字墨色 `P_FOOT_INK`。
pub const PANEL_FOOT_INK: Rgba = Rgba::new(242, 237, 228, 200);
/// 链接胶囊字号 `P_FOOT_PT`。
pub const PANEL_FOOT_PT: f32 = 8.25;
/// 链接胶囊高 `P_LINK_H`。
pub const PANEL_LINK_H: f32 = 24.0;
/// 底栏两行之间（测试胶囊底 → 链接行顶）的间距 `P_FOOT_GAP`。
pub const PANEL_FOOT_GAP: f32 = 8.0;
/// 底栏两枚链接胶囊的水平间距 `P_FOOT_GAP` 同值（原版 `_ln_gap = 8.0`）。
pub const PANEL_LINK_GAP: f32 = 8.0;
/// 链接胶囊文字基线微调（原版 `+0.4`）。
pub const PANEL_FOOT_TEXT_DY: f32 = 0.4;
/// 「GitHub」文案（`P_FOOT_GH_TXT`）。
pub const PANEL_FOOT_GH_TXT: &str = "GitHub";
/// 「检测更新」文案（`P_FOOT_UPD_TXT`）。
pub const PANEL_FOOT_UPD_TXT: &str = "检测更新";
/// 深色｜浅色两段文案（`P_SEG_OPTS`）。
pub const PANEL_SEG_LABEL_DARK: &str = "深色";
/// 分段控件浅色文案。
pub const PANEL_SEG_LABEL_LIGHT: &str = "浅色";

// ── 退出圆钮里的电源符号 ──
/// 电源圆环半径基准（48px 基准；实拍圆环外径 22px ⇒ 描边中心线半径 10px，按 72/48 缩放后 6.7）。
pub const PANEL_POWER_RING_R: f32 = 6.7;
/// 电源符号缩放基准直径（原版 `_prim_d` 即 72）。
pub const PANEL_POWER_BASE: f32 = 48.0;
/// 电源圆环缺口起始角（PIL 口径：0° = 3 点钟、顺时针）。
pub const PANEL_POWER_ARC_START: f32 = -59.3;
/// 电源圆环缺口结束角。
pub const PANEL_POWER_ARC_END: f32 = 239.3;
/// 电源竖笔长度基准（实拍 11px，按 72/48 缩放后 7.33）。
pub const PANEL_POWER_STEM_LEN: f32 = 7.33;
/// 电源竖笔顶端相对圆环顶部的上探量基准（实拍 1px，缩放后 0.67）。
pub const PANEL_POWER_STEM_TOP_PAD: f32 = 0.67;

#[cfg(test)]
mod tests {
    use super::*;

    /// 画布必须与参考图同尺寸。
    #[test]
    fn canvas_matches_reference_size() {
        assert_eq!((CANVAS_W, CANVAS_H), (426, 162));
    }

    /// 玻璃区必须落在参考图实测外沿上，且阴影左右上下留白与实测一致。
    #[test]
    fn glass_rect_matches_measured_bbox() {
        assert_eq!((GLASS_X0, GLASS_Y0, GLASS_X1, GLASS_Y1), (24.0, 24.0, 408.0, 138.0));
        assert_eq!(GLASS_X1 - GLASS_X0, 384.0);
        assert_eq!(GLASS_Y1 - GLASS_Y0, 114.0);
        // 左边距 24、右边距 18、上边距 24、下边距 24（含 1px 亮环）
        assert_eq!(CANVAS_W as f32 - GLASS_X1, 18.0);
        assert_eq!(CANVAS_H as f32 - GLASS_Y1, 24.0);
    }

    /// 底色 over black 必须是实测的 (16,20,28)。
    #[test]
    fn fill_over_black_is_measured_value() {
        let a = GLASS_FILL.a as f32 / 255.0;
        let r = (GLASS_FILL.r as f32 * a).round() as i32;
        let g = (GLASS_FILL.g as f32 * a).round() as i32;
        let b = (GLASS_FILL.b as f32 * a).round() as i32;
        assert!((r - 16).abs() <= 1 && (g - 20).abs() <= 1 && (b - 28).abs() <= 1, "{} {} {}", r, g, b);
    }

    /// 描边剖面的峰值必须落在 1px 通路内且亮度由实测 ~207 灰阶定。
    #[test]
    fn frame_peak_tap_reproduces_peak_grey() {
        for taps in [FRAME_TAPS_LEFT, FRAME_TAPS_RIGHT, FRAME_TAPS_TOP, FRAME_TAPS_BOTTOM] {
            let peak = taps[2];
            let v = peak * GLASS_BORDER.r as f32 + (1.0 - peak) * 16.07;
            assert!((v - 207.0).abs() <= 8.0, "peak over black = {v}");
            assert_eq!(taps[0], 0.0, "下标 0 不参与描边（过渡带另由 FRAME_GAP_* 控制）");
            assert!(taps[1] < taps[2], "中间调必须暗于高光峰");
            assert!(taps[2] > taps[3] && taps[3] > taps[4], "峰值后必须单调衰减");
        }
    }

    /// 行距必须单调递增且字号递减（tag < title，title > body）。
    #[test]
    fn text_rows_increase_and_sizes_are_ordered() {
        assert!(ROW_TAG_Y < ROW_TITLE_Y && ROW_TITLE_Y < ROW_BODY_Y);
        assert!(FONT_PX_TAG < FONT_PX_TITLE);
        assert!(FONT_PX_BODY > FONT_PX_TAG);
    }
}

// ---------------------------------------------------------------------------
// 控件静态层几何（内容区坐标，对齐 assets/01-panel.png；原版 `_panel_render_controls` 口径）
// ---------------------------------------------------------------------------

/// 胶囊 / 圆钮 / 圆形色块的描边宽度（逻辑 px，参考图统一 1px 内描边）。
pub const PANEL_LINE_W: f32 = 1.0;
/// 开关左边界：内容区右边界内退一个开关宽。
pub const PANEL_SW_X: f32 = PANEL_RIGHT - PANEL_SW_W;
/// 开关滑块直径 = 轨道高 - 内缩。
pub const PANEL_SW_KNOB_D: f32 = PANEL_SW_H - PANEL_SW_KNOB_INSET;
/// 开关滑块描边（关闭态用于把滑块从轨道里分离出来）。
pub const PANEL_SW_KNOB_LINE: Rgba = Rgba::new(0, 0, 0, 26);

/// 底部主圆钮直径 = 胶囊行高 + 链接行高（48 + 24 = 72）。
pub const PANEL_PRIMARY_D: f32 = PANEL_GHOST_H + PANEL_LINK_H;
/// 底部主圆钮左边界：内容区右边界内退一个直径。
pub const PANEL_PRIMARY_X: f32 = PANEL_RIGHT - (PANEL_GHOST_H + PANEL_LINK_H);
/// 底部主圆钮上边界：与「胶囊 + 链接」整块垂直居中（430 + 4 = 434）。
pub const PANEL_PRIMARY_Y: f32 = PANEL_GHOST_Y + 4.0;
/// 主圆钮内电源符号的描边宽度（基准 48px 口径，绘制时按直径缩放）。
/// 电源符号描边宽度基准（实拍 2px，按 72/48 缩放后 1.33）。
pub const PANEL_POWER_STROKE: f32 = 1.33;
/// 页脚链接胶囊描边宽度（实拍仅 1 个像素行参与，需比 PANEL_LINE_W 更细）。
pub const PANEL_FOOT_LINE_W: f32 = 0.62;
/// RGB 色钮亮环描边宽度（实拍 1px 环）。
pub const PANEL_RGB_KNOB_RING_W: f32 = 0.75;

/// 停留时间：色块与单位之间的间距。
pub const PANEL_DUR_CAP_GAP: f32 = 6.0;
/// 停留时间：「秒」字占位宽（右对齐用于反推色块位置）。
pub const PANEL_DUR_UNIT_W: f32 = 18.0;
/// 停留时间整块宽度 = 色块 + 间距 + 单位。
pub const PANEL_DUR_FIELD_W: f32 = PANEL_DUR_CAP_W + PANEL_DUR_CAP_GAP + PANEL_DUR_UNIT_W;
/// 停留时间色块左边界（整块右对齐到内容区右边界）。
pub const PANEL_DUR_CAP_X: f32 =
    PANEL_RIGHT - (PANEL_DUR_CAP_W + PANEL_DUR_CAP_GAP + PANEL_DUR_UNIT_W);

/// 深色 / 浅色分段控件左边界。
pub const PANEL_SEG_X: f32 = PANEL_PAD_X;
/// 分段控件上边界：与状态行垂直居中（74 - 20/2 = 64）。
pub const PANEL_SEG_Y: f32 = PANEL_ROW_STATUS_Y - 10.0;
/// 分段控件单个选项（选中胶囊）宽度 = (总宽 - 2 × 内边距) / 2。
pub const PANEL_SEG_PILL_W: f32 = (PANEL_SEG_W - 4.0) / 2.0;

/// 颜色胶囊宽 / 高（与开关同尺寸）。
pub const PANEL_RGB_W: f32 = PANEL_SW_W;
pub const PANEL_RGB_H: f32 = PANEL_SW_H;
/// 颜色胶囊左边界。
pub const PANEL_RGB_X: f32 = PANEL_RIGHT - PANEL_SW_W;
/// 颜色胶囊左侧圆形色块直径。
pub const PANEL_RGB_KNOB_D: f32 = PANEL_SW_H - PANEL_SW_KNOB_INSET;
/// 颜色胶囊左侧色块的内缩。
pub const PANEL_RGB_KNOB_INSET: f32 = PANEL_SW_KNOB_PAD;
/// 颜色胶囊右侧下拉箭头描边宽度。
pub const PANEL_CHEVRON_STROKE: f32 = 1.5;
/// 颜色胶囊底板填充：实拍该底板为不透光中性灰 (64,64,66)，不做半透叠加。
pub const PANEL_RGB_FILL: Rgba = Rgba::new(64, 64, 66, 255);

/// 关闭按钮边长（圆形）。
pub const PANEL_CLOSE_SIZE: f32 = 32.0;
/// 关闭按钮左边界 / 上边界（标题行垂直居中：36 - 16 = 20）。
pub const PANEL_CLOSE_X: f32 = PANEL_RIGHT - PANEL_CLOSE_SIZE;
pub const PANEL_CLOSE_Y: f32 = PANEL_ROW_TITLE_Y - 16.0;
/// 关闭按钮叉号描边宽度。
pub const PANEL_CLOSE_STROKE: f32 = 1.5;

/// 页脚链接行文字基线中心（486 + 24/2 = 498）。
pub const PANEL_FOOT_TEXT_Y: f32 =
    PANEL_GHOST_Y + PANEL_GHOST_H + PANEL_FOOT_GAP + PANEL_LINK_H / 2.0;

/// 电源符号圆环相对按钮中心的垂直偏移（0 = 同心）。
pub const PANEL_POWER_RING_DY: f32 = 0.0;
/// 分段控件轨道描边。
pub const PANEL_SEG_LINE: Rgba = Rgba::new(242, 237, 228, 40);
/// 开关轨道描边（关闭态用来压住浅色轨道边缘）。
pub const PANEL_SW_TRACK_LINE: Rgba = Rgba::new(0, 0, 0, 18);
