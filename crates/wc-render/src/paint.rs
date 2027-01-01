//! 填充与光效图元：实心填充、线性/径向渐变、描边、内发光/外发光、投影。

use crate::canvas::Canvas;
use crate::color::Rgba;
use crate::geom::RoundedRect;

/// 填充方式。
#[derive(Clone, Debug)]
pub enum Fill {
    Solid(Rgba),
    /// 线性渐变：沿 (x0,y0)→(x1,y1) 由 `from` 过渡到 `to`，超出端点按端值夹取。
    Linear {
        x0: f32,
        y0: f32,
        x1: f32,
        y1: f32,
        from: Rgba,
        to: Rgba,
    },
    /// 径向渐变：以 (cx,cy) 为心，0→radius 由 `inner` 过渡到 `outer`。
    Radial {
        cx: f32,
        cy: f32,
        radius: f32,
        inner: Rgba,
        outer: Rgba,
    },
}

fn lerp_u8(a: u8, b: u8, t: f32) -> u8 {
    let v = a as f32 + (b as f32 - a as f32) * t;
    v.round().clamp(0.0, 255.0) as u8
}

impl Fill {
    /// 在连续坐标 (x, y) 处取色。
    pub fn sample(&self, x: f32, y: f32) -> Rgba {
        match self {
            Fill::Solid(c) => *c,
            Fill::Linear {
                x0,
                y0,
                x1,
                y1,
                from,
                to,
            } => {
                let dx = x1 - x0;
                let dy = y1 - y0;
                let len2 = dx * dx + dy * dy;
                let t = if len2 <= f32::EPSILON {
                    0.0
                } else {
                    (((x - x0) * dx + (y - y0) * dy) / len2).clamp(0.0, 1.0)
                };
                Rgba::new(
                    lerp_u8(from.r, to.r, t),
                    lerp_u8(from.g, to.g, t),
                    lerp_u8(from.b, to.b, t),
                    lerp_u8(from.a, to.a, t),
                )
            }
            Fill::Radial {
                cx,
                cy,
                radius,
                inner,
                outer,
            } => {
                let d = ((x - cx).powi(2) + (y - cy).powi(2)).sqrt();
                let t = if *radius <= f32::EPSILON {
                    1.0
                } else {
                    (d / radius).clamp(0.0, 1.0)
                };
                Rgba::new(
                    lerp_u8(inner.r, outer.r, t),
                    lerp_u8(inner.g, outer.g, t),
                    lerp_u8(inner.b, outer.b, t),
                    lerp_u8(inner.a, outer.a, t),
                )
            }
        }
    }
}

/// 按覆盖率把某种填充叠到画布上（每个像素取该像素中心的填充色）。
pub fn fill_coverage(canvas: &mut Canvas, coverage: &[f32], fill: &Fill) {
    let w = canvas.width;
    let n = canvas.pixel_count().min(coverage.len());
    match fill {
        Fill::Solid(c) => canvas.blend_coverage(coverage, *c),
        _ => {
            for i in 0..n {
                let cov = coverage[i];
                if cov <= 0.0 {
                    continue;
                }
                let x = (i as u32 % w) as f32 + 0.5;
                let y = (i as u32 / w) as f32 + 0.5;
                let c = fill.sample(x, y);
                let a = (c.a as f32 * cov).round().clamp(0.0, 255.0) as u8;
                if a == 0 {
                    continue;
                }
                canvas.blend_pixel(i * 4, c.with_alpha(a));
            }
        }
    }
}

/// 实心/渐变填充一个圆角矩形。
pub fn fill_shape(canvas: &mut Canvas, shape: &RoundedRect, fill: &Fill) {
    let cov = shape.coverage_map(canvas.width, canvas.height);
    fill_coverage(canvas, &cov, fill);
}

/// 描边：沿形状边界向内 `stroke_width` 像素。
pub fn stroke_shape(canvas: &mut Canvas, shape: &RoundedRect, stroke_width: f32, color: Rgba) {
    let cov = shape.stroke_coverage(canvas.width, canvas.height, stroke_width);
    canvas.blend_coverage(&cov, color);
}

/// 外发光：形状外扩 `width` 的环带，模糊后叠加（模拟柔光带）。
pub fn outer_glow(
    canvas: &mut Canvas,
    shape: &RoundedRect,
    width: f32,
    blur_sigma: f32,
    color: Rgba,
) {
    let expanded = RoundedRect::new(
        shape.x0 - width,
        shape.y0 - width,
        shape.x1 + width,
        shape.y1 + width,
        shape.radius + width,
    );
    let out_cov = expanded.coverage_map(canvas.width, canvas.height);
    let in_cov = shape.coverage_map(canvas.width, canvas.height);
    let mut ring = Vec::with_capacity(out_cov.len());
    for i in 0..out_cov.len() {
        ring.push((out_cov[i] - in_cov[i]).max(0.0));
    }
    let tmp = color_layer(canvas.width, canvas.height, &ring, color);
    let blurred = blur_canvas(&tmp, blur_sigma);
    canvas.alpha_composite(&blurred);
}

/// 内发光：形状内侧 `width` 的环带，模糊后叠加。
pub fn inner_glow(
    canvas: &mut Canvas,
    shape: &RoundedRect,
    width: f32,
    blur_sigma: f32,
    color: Rgba,
) {
    let inner = RoundedRect::new(
        shape.x0 + width,
        shape.y0 + width,
        shape.x1 - width,
        shape.y1 - width,
        (shape.radius - width).max(0.0),
    );
    let outer_cov = shape.coverage_map(canvas.width, canvas.height);
    let inner_cov = inner.coverage_map(canvas.width, canvas.height);
    let mut band = Vec::with_capacity(outer_cov.len());
    for i in 0..outer_cov.len() {
        band.push((outer_cov[i] - inner_cov[i]).max(0.0));
    }
    let tmp = color_layer(canvas.width, canvas.height, &band, color);
    let blurred = blur_canvas(&tmp, blur_sigma);
    // 内发光必须被裁在形状内部，避免外溢
    let clipped = clip_to_mask(&blurred, &outer_cov);
    canvas.alpha_composite(&clipped);
}

/// 投影：形状外扩后整体模糊，再按其自身 alpha 叠到画布上。
pub fn cast_shadow(
    canvas: &mut Canvas,
    shape: &RoundedRect,
    offset_y: f32,
    blur_sigma: f32,
    color: Rgba,
) {
    let moved = RoundedRect::new(shape.x0, shape.y0 + offset_y, shape.x1, shape.y1 + offset_y, shape.radius);
    let cov = moved.coverage_map(canvas.width, canvas.height);
    let layer = color_layer(canvas.width, canvas.height, &cov, color);
    let blurred = blur_canvas(&layer, blur_sigma);
    canvas.alpha_composite(&blurred);
}

/// 由覆盖率 + 颜色生成一张独立图层。
pub fn color_layer(width: u32, height: u32, coverage: &[f32], color: Rgba) -> Canvas {
    let mut layer = Canvas::new(width, height);
    layer.blend_coverage(coverage, color);
    layer
}

/// 复制后高斯模糊。
pub fn blur_canvas(canvas: &Canvas, sigma: f32) -> Canvas {
    let mut out = canvas.clone();
    out.blur(sigma);
    out
}

/// 按覆盖率裁掉图层中形状外的部分（返回被裁剪的副本）。
pub fn clip_to_mask(canvas: &Canvas, coverage: &[f32]) -> Canvas {
    let mut out = canvas.clone();
    let n = out.pixel_count().min(coverage.len());
    for i in 0..n {
        let idx = i * 4;
        let cov = coverage[i].clamp(0.0, 1.0);
        let a = (out.data[idx + 3] as f32 * cov).round().clamp(0.0, 255.0) as u8;
        out.data[idx + 3] = a;
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn linear_gradient_endpoints() {
        let f = Fill::Linear {
            x0: 0.0,
            y0: 0.0,
            x1: 10.0,
            y1: 0.0,
            from: Rgba::new(0, 0, 0, 255),
            to: Rgba::new(255, 255, 255, 255),
        };
        assert_eq!(f.sample(0.0, 0.0).r, 0);
        assert_eq!(f.sample(10.0, 0.0).r, 255);
        assert!((f.sample(5.0, 0.0).r as i32 - 128).abs() <= 2);
        // 超出端点夹取
        assert_eq!(f.sample(-5.0, 0.0).r, 0);
        assert_eq!(f.sample(50.0, 0.0).r, 255);
    }

    #[test]
    fn radial_gradient_center_and_edge() {
        let f = Fill::Radial {
            cx: 10.0,
            cy: 10.0,
            radius: 10.0,
            inner: Rgba::new(255, 0, 0, 255),
            outer: Rgba::new(0, 0, 255, 255),
        };
        assert_eq!(f.sample(10.0, 10.0).r, 255);
        assert_eq!(f.sample(20.0, 10.0).b, 255);
        assert_eq!(f.sample(50.0, 50.0).b, 255, "半径外夹取到外色");
    }

    #[test]
    fn fill_shape_only_touches_inside() {
        let mut c = Canvas::new(40, 40);
        let r = RoundedRect::new(10.0, 10.0, 30.0, 30.0, 0.0);
        fill_shape(&mut c, &r, &Fill::Solid(Rgba::WHITE));
        assert_eq!(c.pixel(20, 20).a, 255);
        assert_eq!(c.pixel(5, 5).a, 0);
        assert_eq!(c.pixel(30, 30).a, 0);
    }

    #[test]
    fn outer_glow_does_not_leak_far_away() {
        let mut c = Canvas::new(120, 120);
        let r = RoundedRect::new(40.0, 40.0, 80.0, 80.0, 2.0);
        outer_glow(&mut c, &r, 4.0, 3.0, Rgba::new(255, 255, 255, 128));
        assert!(c.pixel(0, 0).a < 8, "远处不应有光");
        // 形状外一圈应有较明显光
        let near = (36..40)
            .map(|x| c.pixel(x, 60).a as u32)
            .max()
            .unwrap_or(0);
        assert!(near > 10, "外圈光强不足 {near}");
        assert_eq!(c.pixel(60, 60).a, 0, "外发光不填充本体");
    }

    #[test]
    fn shadow_is_offset_downward() {
        let mut c = Canvas::new(120, 120);
        let r = RoundedRect::new(30.0, 30.0, 90.0, 70.0, 4.0);
        cast_shadow(&mut c, &r, 6.0, 10.0, Rgba::new(0, 0, 0, 12));
        // 上方（形状本体之上）没有阴影
        assert_eq!(c.pixel(60, 20).a, 0);
        // 下方有阴影
        assert!(c.pixel(60, 76).a > 0, "下方应有投影");
    }
}
