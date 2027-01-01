//! 玻璃面板静态层：底色填充 + 描边剖面 + 外侧 1px 亮环 + 外阴影。
//!
//! 与参考图对齐的核心是**描边剖面**：参考图的边框不是一条均匀 stroke，
//! 而是「1px 纯黑过渡带 → 1px 中间调 → 1px 高光峰 → 2px 快速衰减 → 底色」的
//! 5 路阶梯。这里把它建模成 `FrameProfile`（每个方向一份 5 元覆盖率数组），
//! 用有符号距离场 + 8x8 子采样求每像素的覆盖率，直边天然还原阶梯，
//! 圆角处按法线方向在四个方向的剖面之间插值，从而保持 1px 亮环连续。

use crate::canvas::Canvas;
use crate::color::Rgba;
use crate::geom::RoundedRect;
use crate::paint::Fill;

/// 每像素子采样边长（8 ⇒ 64 子样本）。
pub const SS: u32 = 8;

/// 描边剖面：每个方向一条「1px 一路」的覆盖率阶梯。
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct FrameProfile {
    /// 描边主色。
    pub border: Rgba,
    /// 左侧阶梯（下标 = depth.floor()）。
    pub left: [f32; 5],
    /// 右侧阶梯。
    pub right: [f32; 5],
    /// 上侧阶梯。
    pub top: [f32; 5],
    /// 下侧阶梯。
    pub bottom: [f32; 5],
    /// 最外 1px 过渡带残留 alpha（左 / 右 / 上 / 下）。
    pub gap: [f32; 4],
}

impl FrameProfile {
    /// 参考图实测剖面（toast 用的这套）。
    pub fn toast() -> Self {
        Self {
            border: crate::theme::GLASS_BORDER,
            left: crate::theme::FRAME_TAPS_LEFT,
            right: crate::theme::FRAME_TAPS_RIGHT,
            top: crate::theme::FRAME_TAPS_TOP,
            bottom: crate::theme::FRAME_TAPS_BOTTOM,
            gap: [
                crate::theme::FRAME_GAP_LEFT,
                crate::theme::FRAME_GAP_RIGHT,
                crate::theme::FRAME_GAP_TOP,
                crate::theme::FRAME_GAP_BOTTOM,
            ],
        }
    }

    /// 过渡带残留 alpha（按外法线插值）。
    fn gap_alpha(&self, nx: f32, ny: f32) -> f32 {
        let (wl, wr, wt, wb) = side_weights(nx, ny);
        let sum = wl + wr + wt + wb;
        if sum <= 1e-6 {
            return self.gap[0];
        }
        (wl * self.gap[0] + wr * self.gap[1] + wt * self.gap[2] + wb * self.gap[3]) / sum
    }

    /// 按外法线方向插值出任一路的覆盖率。
    fn tap(&self, band: usize, nx: f32, ny: f32) -> f32 {
        let (wl, wr, wt, wb) = side_weights(nx, ny);
        let sum = wl + wr + wt + wb;
        if sum <= 1e-6 {
            return self.left[band];
        }
        (wl * self.left[band] + wr * self.right[band] + wt * self.top[band] + wb * self.bottom[band])
            / sum
    }
}

/// 外法线到四个方向的权重（左 / 右 / 上 / 下）。
fn side_weights(nx: f32, ny: f32) -> (f32, f32, f32, f32) {
    ((-nx).max(0.0), nx.max(0.0), (-ny).max(0.0), ny.max(0.0))
}

/// 外侧 1px 亮环剖面（方向性 alpha）。
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct HaloProfile {
    /// 亮环颜色。
    pub color: Rgba,
    /// 左侧 alpha。
    pub left: f32,
    /// 右侧 alpha。
    pub right: f32,
    /// 向上方向 alpha。
    pub top: f32,
    /// 向下方向 alpha。
    pub bottom: f32,
}

impl HaloProfile {
    /// 参考图实测亮环（左 33、右 6、上 68、下 27 灰阶）。
    pub fn toast() -> Self {
        Self {
            color: crate::theme::HALO_COLOR,
            left: crate::theme::HALO_ALPHA_LEFT,
            right: crate::theme::HALO_ALPHA_RIGHT,
            top: crate::theme::HALO_ALPHA_TOP,
            bottom: crate::theme::HALO_ALPHA_BOTTOM,
        }
    }

    /// 按外法线插值 alpha。
    fn alpha(&self, nx: f32, ny: f32) -> f32 {
        let (wl, wr, wt, wb) = side_weights(nx, ny);
        let sum = wl + wr + wt + wb;
        if sum <= 1e-6 {
            return self.left;
        }
        (wl * self.left + wr * self.right + wt * self.top + wb * self.bottom) / sum
    }
}

/// 到圆角矩形外沿的**内向距离**（内部 > 0，外部 < 0）与**外法线**。
pub fn depth_normal(shape: &RoundedRect, x: f32, y: f32) -> (f32, f32, f32) {
    let r = shape.radius.max(0.0);
    let px = x.clamp(shape.x0 + r, shape.x1 - r);
    let py = y.clamp(shape.y0 + r, shape.y1 - r);
    let dx = x - px;
    let dy = y - py;
    let len = (dx * dx + dy * dy).sqrt();
    if len <= 1e-6 {
        // 远离边界的内部：给一个足够大的深度，法线无意义。
        return (1.0e6, 0.0, 0.0);
    }
    (r - len, dx / len, dy / len)
}

/// 单次子样本最终颜色与 alpha（0..1），alpha 已含描边覆盖率。
fn sample_tap(
    fill: &Fill,
    prof: &FrameProfile,
    halo: Option<&HaloProfile>,
    px: f32,
    py: f32,
    depth: f32,
    nx: f32,
    ny: f32,
) -> (Rgba, f32) {
    if depth >= 0.0 {
        let band_f = depth.floor();
        // band 0（0 ≤ depth < 1）是参考图的「过渡带」：实测左右各 6 灰阶、
        // 上下 0 灰阶，比底色 (16,20,28) 更暗，用极低 alpha 的亮色表达。
        if band_f == 0.0 {
            let g = prof.gap_alpha(nx, ny).clamp(0.0, 1.0);
            if g <= 0.0 {
                return (Rgba::TRANSPARENT, 0.0);
            }
            return (prof.border, (prof.border.a as f32 / 255.0) * g);
        }
        // 5 路阶梯以外（depth ≥ 5）已经没有描边覆盖，直接铺底色。
        if band_f >= 5.0 {
            let f = fill.sample(px, py);
            return (f, f.a as f32 / 255.0);
        }
        let band = band_f as usize;
        let cov = prof.tap(band, nx, ny).clamp(0.0, 1.0);
        let f = fill.sample(px, py);
        let fa = f.a as f32 / 255.0;
        if cov <= 0.0 {
            return (f, fa);
        }
        let ba = (prof.border.a as f32 / 255.0) * cov;
        let oa = ba + fa * (1.0 - ba);
        if oa <= 0.0 {
            return (Rgba::TRANSPARENT, 0.0);
        }
        let mix = |b: u8, fv: u8| -> u8 {
            (((b as f32) * ba + (fv as f32) * fa * (1.0 - ba)) / oa)
                .round()
                .clamp(0.0, 255.0) as u8
        };
        (
            Rgba::new(
                mix(prof.border.r, f.r),
                mix(prof.border.g, f.g),
                mix(prof.border.b, f.b),
                255,
            ),
            oa,
        )
    } else if let Some(h) = halo {
        if depth > -1.0 {
            let a = (h.alpha(nx, ny) * (h.color.a as f32 / 255.0)).clamp(0.0, 1.0);
            (h.color, a)
        } else {
            (Rgba::TRANSPARENT, 0.0)
        }
    } else {
        (Rgba::TRANSPARENT, 0.0)
    }
}

/// 画玻璃面板（底色 + 描边剖面 + 亮环）。文字不在这里画。
pub fn paint_glass(
    canvas: &mut Canvas,
    shape: &RoundedRect,
    fill: &Fill,
    prof: &FrameProfile,
    halo: Option<&HaloProfile>,
) {
    // 循环范围必须含外沿 1px 亮环（depth ∈ (-1, 0)），故左右上下各外扩 2px。
    let x0 = (shape.x0.floor() - 2.0).max(0.0) as u32;
    let y0 = (shape.y0.floor() - 2.0).max(0.0) as u32;
    let x1 = (shape.x1.ceil() + 2.0).min(canvas.width as f32).max(0.0) as u32;
    let y1 = (shape.y1.ceil() + 2.0).min(canvas.height as f32).max(0.0) as u32;
    let n = (SS * SS) as f64;

    for y in y0..y1 {
        for x in x0..x1 {
            let cx = x as f32 + 0.5;
            let cy = y as f32 + 0.5;
            let (dc, _, _) = depth_normal(shape, cx, cy);
            let Some(idx) = canvas.index(x, y) else { continue };

            // 快路径：远离描边与亮环，直接铺底色。
            if dc >= 6.0 {
                canvas.blend_pixel(idx, fill.sample(cx, cy));
                continue;
            }

            let mut acc_r = 0.0f64;
            let mut acc_g = 0.0f64;
            let mut acc_b = 0.0f64;
            let mut acc_a = 0.0f64;
            for sy in 0..SS {
                for sx in 0..SS {
                    let px = x as f32 + (sx as f32 + 0.5) / SS as f32;
                    let py = y as f32 + (sy as f32 + 0.5) / SS as f32;
                    let (d, nx, ny) = depth_normal(shape, px, py);
                    let (c, a) = sample_tap(fill, prof, halo, px, py, d, nx, ny);
                    if a <= 0.0 {
                        continue;
                    }
                    acc_r += c.r as f64 * a as f64;
                    acc_g += c.g as f64 * a as f64;
                    acc_b += c.b as f64 * a as f64;
                    acc_a += a as f64;
                }
            }
            if acc_a <= 0.0 {
                continue;
            }
            let out_a = acc_a / n;
            let to_u8 = |v: f64| -> u8 { (v / acc_a).round().clamp(0.0, 255.0) as u8 };
            let src = Rgba::new(
                to_u8(acc_r),
                to_u8(acc_g),
                to_u8(acc_b),
                (out_a * 255.0).round().clamp(0.0, 255.0) as u8,
            );
            canvas.blend_pixel(idx, src);
        }
    }
}

/// 画外阴影：圆角矩形掩膜 → 高斯模糊 → 以暗色 alpha 合成到画布。
///
/// 参考图为 RGB 截图，暗色阴影合成到纯黑后不可观测，因此本函数不参与
/// 与参考图的像素 diff；它的参数供真实桌面合成（有壁纸底）时使用。
pub fn paint_shadow(
    canvas: &mut Canvas,
    shape: &RoundedRect,
    color: Rgba,
    alpha: f32,
    sigma: f32,
    offset_y: f32,
) {
    if alpha <= 0.0 || sigma <= 0.0 {
        return;
    }
    let moved = RoundedRect::new(
        shape.x0,
        shape.y0 + offset_y,
        shape.x1,
        shape.y1 + offset_y,
        shape.radius,
    );
    let cov = moved.coverage_map(canvas.width, canvas.height);
    let mut mask = Canvas::new(canvas.width, canvas.height);
    for (i, c) in cov.iter().enumerate() {
        if *c <= 0.0 {
            continue;
        }
        let a = (c * alpha * 255.0).round().clamp(0.0, 255.0) as u8;
        let idx = i * 4;
        mask.data[idx] = color.r;
        mask.data[idx + 1] = color.g;
        mask.data[idx + 2] = color.b;
        mask.data[idx + 3] = a;
    }
    mask.blur(sigma);
    canvas.alpha_composite(&mask);
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::theme;

    fn toast_shape() -> RoundedRect {
        RoundedRect::new(
            theme::GLASS_X0,
            theme::GLASS_Y0,
            theme::GLASS_X1,
            theme::GLASS_Y1,
            theme::GLASS_RADIUS,
        )
    }

    /// 直边上深度与法线必须精确：左边缘 x=25 的深度是 1，法线指向 -x。
    #[test]
    fn straight_edge_depth_and_normal_are_exact() {
        let s = toast_shape();
        let (d, nx, ny) = depth_normal(&s, 25.5, 70.0);
        assert!((d - 1.5).abs() < 1e-4, "depth={d}");
        assert!((nx + 1.0).abs() < 1e-4 && ny.abs() < 1e-4, "n=({nx},{ny})");
        let (d, _, _) = depth_normal(&s, 200.0, 70.0);
        assert!(d > 1.0e5, "内部深处深度应极大：{d}");
    }

    /// 剖面在直边上必须还原实测灰阶（左 25/26/27/28 → 117/207/80/35）。
    #[test]
    fn straight_edge_profile_matches_measured_greys() {
        let fill = Fill::Solid(theme::GLASS_FILL);
        let prof = FrameProfile::toast();
        let mut c = Canvas::new(theme::CANVAS_W, theme::CANVAS_H);
        paint_glass(&mut c, &toast_shape(), &fill, &prof, None);
        let over = |x: u32| -> [u8; 3] {
            let p = c.pixel(x, 70);
            let a = p.a as f32 / 255.0;
            [
                (p.r as f32 * a).round() as u8,
                (p.g as f32 * a).round() as u8,
                (p.b as f32 * a).round() as u8,
            ]
        };
        let want = [(25u32, 117u8), (26, 207), (27, 80), (28, 35)];
        for (x, v) in want {
            let got = over(x)[0];
            assert!((got as i32 - v as i32).abs() <= 5, "x={x} 得 {got}，期望 {v}");
        }
        // 远离描边的内部必须是底色 (16,20,28)
        let inner = over(200);
        assert_eq!(inner, [16, 20, 28]);
    }

    /// 过渡带 1px 只能是极低 alpha 残留（参考图左右各 6 灰阶，即 alpha≈6/255）。
    #[test]
    fn outer_rim_pixel_is_almost_transparent() {
        let fill = Fill::Solid(theme::GLASS_FILL);
        let prof = FrameProfile::toast();
        let mut c = Canvas::new(theme::CANVAS_W, theme::CANVAS_H);
        paint_glass(&mut c, &toast_shape(), &fill, &prof, None);
        let l = c.pixel(24, 70).a;
        let r = c.pixel(407, 70).a;
        assert!(l <= 8, "x=24 应为极低 alpha 过渡带，实得 {l}");
        assert!(r <= 8, "x=407 应为极低 alpha 过渡带，实得 {r}");
        assert_eq!(c.pixel(200, 22).a, 0, "上侧过渡带外应为全透明");
    }

    /// 亮环 alpha 由方向决定：上 > 左右 > 下。
    #[test]
    fn halo_alpha_is_directional() {
        let h = HaloProfile::toast();
        assert!(h.alpha(0.0, -1.0) > h.alpha(-1.0, 0.0));
        assert!(h.alpha(-1.0, 0.0) > h.alpha(0.0, 1.0));
    }
}
