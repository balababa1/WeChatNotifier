//! 圆角矩形几何与逐像素覆盖率抗锯齿。
//!
//! 原版用 `ImageDraw.rounded_rectangle` 在 6 倍超采样画布上画硬边、再 BOX 降采样得到
//! 抗锯齿边缘。这里改成连续几何 + 子采样覆盖率：等价于把超采样从"整图 6 倍"降到
//! "仅在边缘像素内做 32×32 子采样"，几何位置严格一致（连续坐标），内存与耗时都低。

/// 连续坐标下的圆角矩形：覆盖 `[x0, x1) × [y0, y1)`，四角半径 `radius`。
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct RoundedRect {
    pub x0: f32,
    pub y0: f32,
    pub x1: f32,
    pub y1: f32,
    pub radius: f32,
}

impl RoundedRect {
    pub fn new(x0: f32, y0: f32, x1: f32, y1: f32, radius: f32) -> Self {
        let half = (0.5 * (x1 - x0)).min(0.5 * (y1 - y0)).max(0.0);
        Self {
            x0,
            y0,
            x1,
            y1,
            radius: radius.max(0.0).min(half),
        }
    }

    pub fn width(&self) -> f32 {
        self.x1 - self.x0
    }

    pub fn height(&self) -> f32 {
        self.y1 - self.y0
    }

    /// 有符号距离场：内部为负、边界为 0、外部为正（单位：像素）。
    pub fn sdf(&self, x: f32, y: f32) -> f32 {
        let cx = 0.5 * (self.x0 + self.x1);
        let cy = 0.5 * (self.y0 + self.y1);
        let hx = (0.5 * (self.x1 - self.x0) - self.radius).max(0.0);
        let hy = (0.5 * (self.y1 - self.y0) - self.radius).max(0.0);
        let qx = (x - cx).abs() - hx;
        let qy = (y - cy).abs() - hy;
        let ox = qx.max(0.0);
        let oy = qy.max(0.0);
        (ox * ox + oy * oy).sqrt() + qx.max(qy).min(0.0) - self.radius
    }

    /// 逐像素覆盖率（0..1）。整格在内部直接返回 1，远离边界直接返回 0，
    /// 其余在格内做 32×32 子采样求面积占比。
    pub fn coverage_map(&self, width: u32, height: u32) -> Vec<f32> {
        const SS: u32 = 32;
        const INV: f32 = 1.0 / SS as f32;
        const INV_CNT: f32 = 1.0 / (SS * SS) as f32;

        let mut out = vec![0.0f32; (width * height) as usize];
        if self.x1 <= self.x0 || self.y1 <= self.y0 || width == 0 || height == 0 {
            return out;
        }
        let ix0 = self.x0.floor().max(0.0) as u32;
        let iy0 = self.y0.floor().max(0.0) as u32;
        let ix1 = (self.x1.ceil().min(width as f32)).max(0.0) as u32;
        let iy1 = (self.y1.ceil().min(height as f32)).max(0.0) as u32;

        for y in iy0..iy1 {
            let fy = y as f32;
            for x in ix0..ix1 {
                let fx = x as f32;
                let d00 = self.sdf(fx, fy);
                let d10 = self.sdf(fx + 1.0, fy);
                let d01 = self.sdf(fx, fy + 1.0);
                let d11 = self.sdf(fx + 1.0, fy + 1.0);
                // 圆角矩形是凸的：四角全在内部 ⇒ 整格在内部。
                if d00 <= 0.0 && d10 <= 0.0 && d01 <= 0.0 && d11 <= 0.0 {
                    out[(y * width + x) as usize] = 1.0;
                    continue;
                }
                // SDF 是 1-Lipschitz，格内任一点到角点距离 < 0.71，全部 > 1.5 必然是外部。
                if d00 > 1.5 && d10 > 1.5 && d01 > 1.5 && d11 > 1.5 {
                    continue;
                }
                let mut hit = 0u32;
                for sy in 0..SS {
                    let py = fy + (sy as f32 + 0.5) * INV;
                    for sx in 0..SS {
                        let px = fx + (sx as f32 + 0.5) * INV;
                        if self.sdf(px, py) <= 0.0 {
                            hit += 1;
                        }
                    }
                }
                out[(y * width + x) as usize] = hit as f32 * INV_CNT;
            }
        }
        out
    }

    /// 环带覆盖率（描边）：外框覆盖率减内缩框覆盖率，负值截断为 0。
    pub fn stroke_coverage(&self, width: u32, height: u32, stroke_width: f32) -> Vec<f32> {
        let outer = self.coverage_map(width, height);
        let inner_rect = RoundedRect::new(
            self.x0 + stroke_width,
            self.y0 + stroke_width,
            self.x1 - stroke_width,
            self.y1 - stroke_width,
            (self.radius - stroke_width).max(0.0),
        );
        let inner = inner_rect.coverage_map(width, height);
        outer
            .into_iter()
            .zip(inner.into_iter())
            .map(|(o, i)| (o - i).max(0.0))
            .collect()
    }
}

/// `_diag_mask` 的 1 倍等价实现：2×2 种子 (255, 200, 200, 66) 双线性放大到整幅画布。
///
/// 原版在 6 倍画布上生成该渐变再直接使用；6 倍画布上同一物理像素覆盖的 36 个子像素
/// 取值平均后即等价于 1 倍坐标下的双线性取值，故这里直接在 1 倍算。
pub fn diag_mask(width: u32, height: u32) -> Vec<f32> {
    let mut out = vec![255.0f32; (width * height) as usize];
    if width == 0 || height == 0 {
        return out;
    }
    let wf = width as f32;
    let hf = height as f32;
    for y in 0..height {
        let v = ((y as f32 + 0.5) * 2.0 / hf - 0.5).clamp(0.0, 1.0);
        let bot = 200.0 + (66.0 - 200.0) * v;
        let top = 255.0 + (200.0 - 255.0) * v;
        for x in 0..width {
            let u = ((x as f32 + 0.5) * 2.0 / wf - 0.5).clamp(0.0, 1.0);
            out[(y * width + x) as usize] = top + (bot - top) * u;
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    fn at(map: &[f32], w: u32, x: u32, y: u32) -> f32 {
        map[(y * w + x) as usize]
    }

    #[test]
    fn rect_axis_aligned_edges_are_exact() {
        // [10, 110) × [10, 60)，半径 0：边缘像素要么全内要么全外
        let r = RoundedRect::new(10.0, 10.0, 110.0, 60.0, 0.0);
        let m = r.coverage_map(120, 70);
        assert_eq!(at(&m, 120, 10, 10), 1.0);
        assert_eq!(at(&m, 120, 109, 59), 1.0);
        assert_eq!(at(&m, 120, 9, 10), 0.0);
        assert_eq!(at(&m, 120, 110, 59), 0.0);
    }

    #[test]
    fn half_pixel_offset_gives_half_coverage() {
        // 竖直边界落在 x = 50.5：像素 50 恰被覆盖一半
        let r = RoundedRect::new(50.5, 0.0, 100.0, 20.0, 0.0);
        let m = r.coverage_map(120, 30);
        let c = at(&m, 120, 50, 10);
        assert!((c - 0.5).abs() < 0.02, "coverage={c}");
        assert_eq!(at(&m, 120, 51, 10), 1.0);
        assert_eq!(at(&m, 120, 49, 10), 0.0);
    }

    #[test]
    fn corners_are_rounded_away() {
        let r = RoundedRect::new(0.0, 0.0, 40.0, 40.0, 12.0);
        let m = r.coverage_map(40, 40);
        assert_eq!(at(&m, 40, 0, 0), 0.0, "圆角外角必须被裁掉");
        assert_eq!(at(&m, 40, 20, 20), 1.0);
        // 边上中点仍是实心
        assert_eq!(at(&m, 40, 20, 0), 1.0);
    }

    #[test]
    fn radius_is_clamped_to_half_size() {
        let r = RoundedRect::new(0.0, 0.0, 20.0, 10.0, 999.0);
        assert!((r.radius - 5.0).abs() < 1e-6);
    }

    #[test]
    fn stroke_matches_one_pixel_band() {
        let outer = RoundedRect::new(10.0, 10.0, 110.0, 60.0, 0.0);
        let cov = outer.stroke_coverage(120, 70, 1.0);
        // 竖直边：x=10 恰好 1px 宽
        assert!((at(&cov, 120, 10, 30) - 1.0).abs() < 0.05);
        assert_eq!(at(&cov, 120, 11, 30), 0.0);
        // 内部不产生描边
        assert_eq!(at(&cov, 120, 60, 30), 0.0);
        // 外部不产生描边
        assert_eq!(at(&cov, 120, 9, 30), 0.0);
    }

    #[test]
    fn diag_mask_endpoints() {
        let m = diag_mask(64, 64);
        assert!((m[0] - 255.0).abs() < 1.0);
        assert!((m[m.len() - 1] - 66.0).abs() < 3.0);
        // 左上角始终不暗于右下角
        assert!(m[0] >= m[m.len() - 1]);
    }
}
