//! 离屏画布：非预乘 RGBA8888 位图 + alpha 混合 + 覆盖率合成 + PNG 输出。
//!
//! 通道顺序与 PIL `RGBA` 内存布局一致，便于与原版逐像素对比。
//! 输出 PNG 用 `png` crate（纯 Rust），同时提供"预乘后铺到黑底"的 BGRA 缓冲，
//! 与分层窗口 `UpdateLayeredWindow` 需要的 DIB 位图格式一致。

use std::fs::File;
use std::io::{self, BufWriter};
use std::path::Path;

use crate::blur::gaussian_blur_rgba;
use crate::color::Rgba;

/// 非预乘 RGBA8888 画布，行优先。
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Canvas {
    pub width: u32,
    pub height: u32,
    /// 长度 = width * height * 4，顺序 R,G,B,A。
    pub data: Vec<u8>,
}

impl Canvas {
    /// 全透明画布。
    pub fn new(width: u32, height: u32) -> Self {
        Self {
            width,
            height,
            data: vec![0u8; (width as usize) * (height as usize) * 4],
        }
    }

    /// 纯色画布（含 alpha）。
    pub fn filled(width: u32, height: u32, color: Rgba) -> Self {
        let mut c = Self::new(width, height);
        for px in c.data.chunks_exact_mut(4) {
            px.copy_from_slice(&color.to_array());
        }
        c
    }

    pub fn pixel_count(&self) -> usize {
        (self.width as usize) * (self.height as usize)
    }

    pub fn index(&self, x: u32, y: u32) -> Option<usize> {
        if x >= self.width || y >= self.height {
            return None;
        }
        Some(((y as usize) * (self.width as usize) + (x as usize)) * 4)
    }

    pub fn pixel(&self, x: u32, y: u32) -> Rgba {
        match self.index(x, y) {
            Some(i) => Rgba::new(self.data[i], self.data[i + 1], self.data[i + 2], self.data[i + 3]),
            None => Rgba::TRANSPARENT,
        }
    }

    pub fn set_pixel(&mut self, x: u32, y: u32, c: Rgba) {
        if let Some(i) = self.index(x, y) {
            self.data[i..i + 4].copy_from_slice(&c.to_array());
        }
    }

    /// 非预乘 src-over 混合（PIL `alpha_composite` 的等价公式）。
    #[inline]
    pub fn blend_pixel(&mut self, idx: usize, src: Rgba) {
        if src.a == 0 || idx + 4 > self.data.len() {
            return;
        }
        if src.a == 255 {
            self.data[idx..idx + 4].copy_from_slice(&src.to_array());
            return;
        }
        let a1 = src.a as f32 / 255.0;
        let a2 = self.data[idx + 3] as f32 / 255.0;
        let outa = a1 + a2 * (1.0 - a1);
        if outa <= 0.0 {
            self.data[idx..idx + 4].copy_from_slice(&[0, 0, 0, 0]);
            return;
        }
        let rs = (src.r, src.g, src.b);
        let ds = (self.data[idx], self.data[idx + 1], self.data[idx + 2]);
        self.data[idx] = (((rs.0 as f32) * a1 + (ds.0 as f32) * a2 * (1.0 - a1)) / outa)
            .round()
            .clamp(0.0, 255.0) as u8;
        self.data[idx + 1] = (((rs.1 as f32) * a1 + (ds.1 as f32) * a2 * (1.0 - a1)) / outa)
            .round()
            .clamp(0.0, 255.0) as u8;
        self.data[idx + 2] = (((rs.2 as f32) * a1 + (ds.2 as f32) * a2 * (1.0 - a1)) / outa)
            .round()
            .clamp(0.0, 255.0) as u8;
        self.data[idx + 3] = (outa * 255.0).round().clamp(0.0, 255.0) as u8;
    }

    /// 按逐像素覆盖率叠一个颜色：有效 alpha = color.a × coverage。
    pub fn blend_coverage(&mut self, coverage: &[f32], color: Rgba) {
        let n = self.pixel_count().min(coverage.len());
        let ca = color.a as f32;
        for i in 0..n {
            let cov = coverage[i];
            if cov <= 0.0 {
                continue;
            }
            let a = (ca * cov).round().clamp(0.0, 255.0) as u8;
            if a == 0 {
                continue;
            }
            self.blend_pixel(i * 4, color.with_alpha(a));
        }
    }

    /// 同尺寸图层原位合成（`_compose` 的相等分支）。
    pub fn alpha_composite(&mut self, src: &Canvas) {
        assert_eq!(
            (self.width, self.height),
            (src.width, src.height),
            "alpha_composite 要求同尺寸"
        );
        let n = self.pixel_count();
        for i in 0..n {
            let idx = i * 4;
            if src.data[idx + 3] == 0 {
                continue;
            }
            let c = Rgba::new(
                src.data[idx],
                src.data[idx + 1],
                src.data[idx + 2],
                src.data[idx + 3],
            );
            self.blend_pixel(idx, c);
        }
    }

    /// 高斯模糊（四通道独立，非预乘）。
    pub fn blur(&mut self, sigma: f32) {
        gaussian_blur_rgba(&mut self.data, self.width, self.height, sigma);
    }

    /// 边缘渐隐（`_apply_fade` 的等价实现）：最外 d 圈按 `round(255*(i+0.5)/d)` 压低 alpha。
    pub fn apply_fade(&mut self, d: u32) {
        if d == 0 {
            return;
        }
        let max_d = (self.width.min(self.height) / 2).max(1);
        let d = d.min(max_d);
        for y in 0..self.height {
            for x in 0..self.width {
                let edge = x
                    .min(y)
                    .min(self.width - 1 - x)
                    .min(self.height - 1 - y);
                if edge >= d {
                    continue;
                }
                let factor = (255.0 * (edge as f32 + 0.5) / d as f32).round() as u32;
                let idx = ((y as usize) * (self.width as usize) + (x as usize)) * 4;
                let a = ((self.data[idx + 3] as u32) * factor) / 255;
                self.data[idx + 3] = a.min(255) as u8;
            }
        }
    }

    /// 预乘后铺到黑底，得到 B8G8R8A8（DIB/`UpdateLayeredWindow` 需要的格式）。
    pub fn to_premultiplied_bgra_over_black(&self) -> Vec<u8> {
        let mut out = vec![0u8; self.data.len()];
        for (dst, src) in out.chunks_exact_mut(4).zip(self.data.chunks_exact(4)) {
            let a = src[3] as u32;
            // 与 GDI/DWM 的预乘口径一致：c' = c * a / 255
            let r = (src[0] as u32 * a / 255) as u8;
            let g = (src[1] as u32 * a / 255) as u8;
            let b = (src[2] as u32 * a / 255) as u8;
            dst[0] = b;
            dst[1] = g;
            dst[2] = r;
            dst[3] = a as u8;
        }
        out
    }

    /// 合成到纯黑底、alpha 拉满的等价画布（用于与无 alpha 通道的基线图对比）。
    pub fn over_black(&self) -> Canvas {
        let mut out = Canvas::new(self.width, self.height);
        for i in 0..self.pixel_count() {
            let idx = i * 4;
            let a = self.data[idx + 3] as u32;
            out.data[idx] = ((self.data[idx] as u32 * a) / 255).min(255) as u8;
            out.data[idx + 1] = ((self.data[idx + 1] as u32 * a) / 255).min(255) as u8;
            out.data[idx + 2] = ((self.data[idx + 2] as u32 * a) / 255).min(255) as u8;
            out.data[idx + 3] = 255;
        }
        out
    }

    /// 写出 RGBA PNG（保留 alpha）。
    pub fn save_png(&self, path: &Path) -> io::Result<()> {
        let file = File::create(path)?;
        let w = BufWriter::new(file);
        let mut encoder = png::Encoder::new(w, self.width, self.height);
        encoder.set_color(png::ColorType::Rgba);
        encoder.set_depth(png::BitDepth::Eight);
        let mut writer = encoder
            .write_header()
            .map_err(|e| io::Error::new(io::ErrorKind::Other, e.to_string()))?;
        writer
            .write_image_data(&self.data)
            .map_err(|e| io::Error::new(io::ErrorKind::Other, e.to_string()))?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn opaque_src_replaces_dst() {
        let mut c = Canvas::filled(2, 2, Rgba::new(10, 20, 30, 255));
        c.blend_pixel(0, Rgba::new(200, 100, 50, 255));
        assert_eq!(c.pixel(0, 0), Rgba::new(200, 100, 50, 255));
    }

    #[test]
    fn transparent_src_is_noop() {
        let mut c = Canvas::filled(1, 1, Rgba::new(10, 20, 30, 255));
        c.blend_pixel(0, Rgba::TRANSPARENT);
        assert_eq!(c.pixel(0, 0), Rgba::new(10, 20, 30, 255));
    }

    #[test]
    fn half_alpha_over_opaque_is_midpoint() {
        let mut c = Canvas::filled(1, 1, Rgba::new(0, 0, 0, 255));
        c.blend_pixel(0, Rgba::new(200, 100, 60, 128));
        let p = c.pixel(0, 0);
        assert_eq!(p.a, 255);
        assert!((p.r as i32 - 100).abs() <= 2, "r={}", p.r);
        assert!((p.g as i32 - 50).abs() <= 2, "g={}", p.g);
    }

    #[test]
    fn blend_onto_transparent_keeps_color() {
        let mut c = Canvas::new(1, 1);
        c.blend_pixel(0, Rgba::new(200, 100, 60, 128));
        let p = c.pixel(0, 0);
        assert_eq!(p.r, 200);
        assert_eq!(p.g, 100);
        assert_eq!(p.b, 60);
        assert_eq!(p.a, 128);
    }

    #[test]
    fn coverage_scales_alpha() {
        let mut c = Canvas::new(3, 1);
        c.blend_coverage(&[1.0, 0.5, 0.0], Rgba::new(255, 255, 255, 200));
        assert_eq!(c.pixel(0, 0).a, 200);
        assert_eq!(c.pixel(1, 0).a, 100);
        assert_eq!(c.pixel(2, 0).a, 0);
    }

    #[test]
    fn fade_darkens_outer_ring_only() {
        let mut c = Canvas::filled(10, 10, Rgba::WHITE);
        c.apply_fade(3);
        assert!(c.pixel(0, 0).a < 60, "最外圈应大幅压暗");
        assert_eq!(c.pixel(5, 5).a, 255, "内部不受影响");
        // 单调递增
        let a0 = c.pixel(0, 5).a;
        let a1 = c.pixel(1, 5).a;
        let a2 = c.pixel(2, 5).a;
        assert!(a0 < a1 && a1 < a2);
    }

    #[test]
    fn premultiplied_bgra_swizzles_and_scales() {
        let mut c = Canvas::new(1, 1);
        c.set_pixel(0, 0, Rgba::new(200, 100, 50, 128));
        let bgra = c.to_premultiplied_bgra_over_black();
        assert_eq!(bgra[0], (50u32 * 128 / 255) as u8);
        assert_eq!(bgra[1], (100u32 * 128 / 255) as u8);
        assert_eq!(bgra[2], (200u32 * 128 / 255) as u8);
        assert_eq!(bgra[3], 128);
    }

    #[test]
    fn over_black_flattens_alpha() {
        let mut c = Canvas::new(1, 1);
        c.set_pixel(0, 0, Rgba::new(200, 100, 50, 128));
        let f = c.over_black();
        assert_eq!(f.pixel(0, 0), Rgba::new(100, 50, 25, 255));
    }

    #[test]
    fn png_roundtrip() {
        let dir = std::env::temp_dir().join("wc-render-test");
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("roundtrip.png");
        let mut c = Canvas::new(3, 2);
        c.set_pixel(1, 1, Rgba::new(1, 2, 3, 4));
        c.save_png(&path).unwrap();

        let decoder = png::Decoder::new(File::open(&path).unwrap());
        let mut reader = decoder.read_info().unwrap();
        let mut buf = vec![0u8; reader.output_buffer_size()];
        let info = reader.next_frame(&mut buf).unwrap();
        assert_eq!((info.width, info.height), (3, 2));
        assert_eq!(info.color_type, png::ColorType::Rgba);
        let idx = ((1 * 3) + 1) * 4;
        assert_eq!(&buf[idx..idx + 4], &[1, 2, 3, 4]);
        let _ = std::fs::remove_file(&path);
    }
}
