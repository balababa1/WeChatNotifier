//! 颜色值（非预乘 RGBA8888）。

/// 非预乘 RGBA 颜色，通道顺序与 PIL 的 `RGBA` 元组一致。
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub struct Rgba {
    pub r: u8,
    pub g: u8,
    pub b: u8,
    pub a: u8,
}

impl Rgba {
    pub const TRANSPARENT: Rgba = Rgba::new(0, 0, 0, 0);
    pub const BLACK: Rgba = Rgba::new(0, 0, 0, 255);
    pub const WHITE: Rgba = Rgba::new(255, 255, 255, 255);

    pub const fn new(r: u8, g: u8, b: u8, a: u8) -> Self {
        Self { r, g, b, a }
    }

    /// 由 RGB 三元组 + alpha 构造。
    pub const fn from_rgb(rgb: (u8, u8, u8), a: u8) -> Self {
        Self::new(rgb.0, rgb.1, rgb.2, a)
    }

    pub fn with_alpha(self, a: u8) -> Self {
        Self { a, ..self }
    }

    /// 对应 `mask.point(lambda v: int(v * alpha / 255))` 的整型截断语义。
    pub fn scale_alpha(self, num: u32) -> Self {
        let a = ((self.a as u32 * num) / 255).min(255) as u8;
        self.with_alpha(a)
    }

    pub fn to_array(self) -> [u8; 4] {
        [self.r, self.g, self.b, self.a]
    }

    /// 白色系亮度（用于断言辅助）。
    pub fn luma(self) -> f32 {
        0.299 * self.r as f32 + 0.587 * self.g as f32 + 0.114 * self.b as f32
    }
}

impl Default for Rgba {
    fn default() -> Self {
        Self::TRANSPARENT
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn scale_alpha_truncates_like_pil_point() {
        let c = Rgba::new(1, 2, 3, 200);
        // int(200 * 128 / 255) = int(100.39) = 100
        assert_eq!(c.scale_alpha(128).a, 100);
        assert_eq!(c.scale_alpha(255).a, 200);
        assert_eq!(c.scale_alpha(0).a, 0);
    }

    #[test]
    fn with_alpha_keeps_rgb() {
        let c = Rgba::new(9, 8, 7, 6).with_alpha(255);
        assert_eq!(c, Rgba::new(9, 8, 7, 255));
    }
}
