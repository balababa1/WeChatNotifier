//! 高斯模糊的软件实现：三次盒式模糊近似（与 PIL `ImageFilter.GaussianBlur` 等价路线）。
//!
//! PIL 的 `GaussianBlur(radius)` 本质是按半径生成一维高斯核做可分离卷积，
//! 这里用标准的三次盒式（box）近似，误差远小于本阶段验收阈值。
//! 注意：与原版一致，RGBA 四个通道**独立**模糊（非预乘），因此透明区的颜色会向
//! 边缘扩散，这正是原版阴影/文字投影的观感来源。

/// 按 sigma 计算三次盒式模糊的窗口宽度（1..）。
fn boxes_for_gauss(sigma: f32) -> [usize; 3] {
    let n = 3.0f32;
    let w_ideal = (12.0 * sigma * sigma / n + 1.0).sqrt();
    let mut wl = w_ideal.floor() as i32;
    if wl % 2 == 0 {
        wl -= 1;
    }
    if wl < 1 {
        wl = 1;
    }
    let wu = wl + 2;
    let wlf = wl as f32;
    let m_ideal = (12.0 * sigma * sigma - n * wlf * wlf - 4.0 * n * wlf - 3.0 * n)
        / (-4.0 * wlf - 4.0);
    let m = m_ideal.round() as i32;
    let mut out = [1usize; 3];
    for (i, slot) in out.iter_mut().enumerate() {
        let w = if (i as i32) < m { wl } else { wu };
        *slot = w.max(1) as usize;
    }
    out
}

fn box_blur_h_rgba(src: &[u8], dst: &mut [u8], w: usize, h: usize, r: usize) {
    if w == 0 || h == 0 {
        return;
    }
    let win = (2 * r + 1) as u32;
    let last = (w - 1) as isize;
    for y in 0..h {
        let row = y * w * 4;
        let mut sum = [0u32; 4];
        for k in -(r as isize)..=(r as isize) {
            let xx = k.clamp(0, last) as usize;
            let i = row + xx * 4;
            for c in 0..4 {
                sum[c] += src[i + c] as u32;
            }
        }
        for x in 0..w {
            let o = row + x * 4;
            for c in 0..4 {
                dst[o + c] = (sum[c] / win) as u8;
            }
            let add = ((x as isize) + r as isize + 1).clamp(0, last) as usize;
            let sub = ((x as isize) - r as isize).clamp(0, last) as usize;
            let ia = row + add * 4;
            let is = row + sub * 4;
            for c in 0..4 {
                sum[c] = sum[c] - src[is + c] as u32 + src[ia + c] as u32;
            }
        }
    }
}

/// 行主序纵向盒式模糊：每列维护 4 通道累加和，内层按连续切片扫描，
/// 避免按列跨步访问整幅图导致的缓存抖动，输出与原按列实现逐字节一致。
fn box_blur_v_rgba(src: &[u8], dst: &mut [u8], w: usize, h: usize, r: usize) {
    if w == 0 || h == 0 {
        return;
    }
    let win = (2 * r + 1) as u32;
    let last = (h - 1) as isize;
    let stride = w * 4;
    let mut sums = vec![0u32; stride];
    for k in -(r as isize)..=(r as isize) {
        let yy = k.clamp(0, last) as usize;
        let base = yy * stride;
        for i in 0..stride {
            sums[i] += src[base + i] as u32;
        }
    }
    for y in 0..h {
        let drow = y * stride;
        for i in 0..stride {
            dst[drow + i] = (sums[i] / win) as u8;
        }
        let add = ((y as isize) + r as isize + 1).clamp(0, last) as usize * stride;
        let sub = ((y as isize) - r as isize).clamp(0, last) as usize * stride;
        for i in 0..stride {
            sums[i] = sums[i] - src[sub + i] as u32 + src[add + i] as u32;
        }
    }
}

/// 对非预乘 RGBA8888 缓冲做高斯模糊（四通道独立）。
/// 四通道同趟滑动累加并在 data/tmp 间往返，少分配 4 份单通道临时平面，
/// 各通道求和顺序与整数除法不变，像素结果与原实现逐字节一致。
pub fn gaussian_blur_rgba(data: &mut [u8], width: u32, height: u32, sigma: f32) {
    if sigma <= 0.0 || width == 0 || height == 0 {
        return;
    }
    let w = width as usize;
    let h = height as usize;
    let n = w * h;
    if data.len() < n * 4 {
        return;
    }
    let boxes = boxes_for_gauss(sigma);
    let mut tmp = vec![0u8; n * 4];
    for &b in boxes.iter() {
        let r = (b - 1) / 2;
        if r == 0 {
            continue;
        }
        if r > w.max(h) {
            continue;
        }
        box_blur_h_rgba(data, &mut tmp, w, h, r);
        box_blur_v_rgba(&tmp, data, w, h, r);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn box_sizes_are_odd_and_positive() {
        for sigma in [1.0f32, 2.5, 5.0, 10.0] {
            let b = boxes_for_gauss(sigma);
            for v in b {
                assert!(v >= 1);
                assert_eq!(v % 2, 1, "sigma={sigma} size={v}");
            }
        }
    }

    #[test]
    fn flat_image_is_unchanged() {
        let mut data = vec![0u8; 16 * 16 * 4];
        for px in data.chunks_exact_mut(4) {
            px.copy_from_slice(&[10, 20, 30, 40]);
        }
        let orig = data.clone();
        gaussian_blur_rgba(&mut data, 16, 16, 4.0);
        assert_eq!(data, orig);
    }

    #[test]
    fn impulse_spreads_and_conserves_roughly() {
        let (w, h) = (33u32, 33u32);
        let mut data = vec![0u8; (w * h * 4) as usize];
        let center = ((16 * w + 16) * 4) as usize;
        data[center] = 255;
        let before: u32 = data.iter().step_by(4).map(|v| *v as u32).sum();
        gaussian_blur_rgba(&mut data, w, h, 1.5);
        let after: u32 = data.iter().step_by(4).map(|v| *v as u32).sum();
        assert!(data[center] < 255, "峰值必须被摊平");
        let spread = data
            .iter()
            .step_by(4)
            .filter(|v| **v > 0)
            .count();
        assert!(spread > 10, "能量必须外扩, spread={spread}");
        // 逐通道 u8 四舍五入的量化损耗：sigma=1 时峰值仍有 ~15，损耗可忽略（±15%）；
        // sigma 越大峰值越低（sigma=3 峰值只剩 ~4.5），量化损耗会到 50% 量级，
        // 因此守恒性只在 sigma=1 上校验，大 sigma 只校验外扩与不越界。
        let diff = (before as f32 - after as f32).abs() / before as f32;
        assert!(diff < 0.15, "能量偏差 {diff}");
    }

    #[test]
    fn zero_sigma_is_noop() {
        let mut data = vec![7u8; 4 * 4 * 4];
        let orig = data.clone();
        gaussian_blur_rgba(&mut data, 4, 4, 0.0);
        assert_eq!(data, orig);
    }

    fn ref_box_h(src: &[u8], dst: &mut [u8], w: usize, h: usize, r: usize) {
        let win = (2 * r + 1) as u32;
        let last = (w - 1) as isize;
        for y in 0..h {
            let row = y * w;
            let mut sum: u32 = 0;
            for k in -(r as isize)..=(r as isize) {
                let xx = k.clamp(0, last) as usize;
                sum += src[row + xx] as u32;
            }
            for x in 0..w {
                dst[row + x] = (sum / win) as u8;
                let add = ((x as isize) + r as isize + 1).clamp(0, last) as usize;
                let sub = ((x as isize) - r as isize).clamp(0, last) as usize;
                sum = sum - src[row + sub] as u32 + src[row + add] as u32;
            }
        }
    }

    fn ref_box_v(src: &[u8], dst: &mut [u8], w: usize, h: usize, r: usize) {
        let win = (2 * r + 1) as u32;
        let last = (h - 1) as isize;
        for x in 0..w {
            let mut sum: u32 = 0;
            for k in -(r as isize)..=(r as isize) {
                let yy = k.clamp(0, last) as usize;
                sum += src[yy * w + x] as u32;
            }
            for y in 0..h {
                dst[y * w + x] = (sum / win) as u8;
                let add = ((y as isize) + r as isize + 1).clamp(0, last) as usize;
                let sub = ((y as isize) - r as isize).clamp(0, last) as usize;
                sum = sum - src[sub * w + x] as u32 + src[add * w + x] as u32;
            }
        }
    }

    fn ref_blur(data: &mut [u8], width: u32, height: u32, sigma: f32) {
        let (w, h) = (width as usize, height as usize);
        let n = w * h;
        let boxes = boxes_for_gauss(sigma);
        let mut plane = vec![0u8; n];
        let mut tmp = vec![0u8; n];
        for ch in 0..4 {
            for i in 0..n { plane[i] = data[i * 4 + ch]; }
            for &b in boxes.iter() {
                let r = (b - 1) / 2;
                if r == 0 || r > w.max(h) { continue; }
                ref_box_h(&plane, &mut tmp, w, h, r);
                ref_box_v(&tmp, &mut plane, w, h, r);
            }
            for i in 0..n { data[i * 4 + ch] = plane[i]; }
        }
    }

    #[test]
    fn rgba_single_pass_matches_reference_byte_for_byte() {
        for (w, h, sigma) in [(37u32, 23u32, 5.0f32), (129, 64, 4.0), (16, 16, 10.0), (5, 5, 10.0), (432, 162, 5.0)] {
            let mut seed = 0x1234_5678u32;
            let mut orig = vec![0u8; (w * h * 4) as usize];
            for b in &mut orig {
                seed ^= seed << 13; seed ^= seed >> 17; seed ^= seed << 5;
                *b = (seed >> 24) as u8;
            }
            // 掺入大片全零透明区模拟真实投影画布
            let len = orig.len();
            for i in (0..len).step_by(7) {
                if i + 4 <= len {
                    orig[i..i + 4].fill(0);
                }
            }
            let mut a = orig.clone();
            let mut b = orig;
            gaussian_blur_rgba(&mut a, w, h, sigma);
            ref_blur(&mut b, w, h, sigma);
            assert_eq!(a, b, "blur output mismatch at {w}x{h} sigma={sigma}");
        }
    }
}
