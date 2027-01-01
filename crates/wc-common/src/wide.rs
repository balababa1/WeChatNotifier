//! UTF-16 / UTF-8 转换辅助。

/// 把 str 转成以 NUL 结尾的 UTF-16 缓冲，供 Win32 的 W 系列 API 使用。
pub fn to_wide(s: &str) -> Vec<u16> {
    s.encode_utf16().chain(std::iter::once(0)).collect()
}

/// 从以 NUL 结尾的宽字符缓冲读取字符串（读到第一个 NUL 为止）。
pub fn from_wide_buf(buf: &[u16]) -> String {
    let end = buf.iter().position(|&c| c == 0).unwrap_or(buf.len());
    String::from_utf16_lossy(&buf[..end])
}

/// 从宽字符指针读取字符串（遇到 NUL 停止，上限 4096 个码元）。
///
/// # Safety
/// `ptr` 必须非空且指向至少一个合法的 NUL 结尾宽字符串。
pub unsafe fn from_wide_ptr(ptr: *const u16) -> String {
    if ptr.is_null() {
        return String::new();
    }
    let mut len = 0usize;
    while len < 4096 && *ptr.add(len) != 0 {
        len += 1;
    }
    String::from_utf16_lossy(std::slice::from_raw_parts(ptr, len))
}

/// 把 UTF-8 字符串写进固定长度的宽字符数组（自动截断并保证 NUL 结尾）。
pub fn write_wide_fixed(dst: &mut [u16], src: &str) {
    if dst.is_empty() {
        return;
    }
    for slot in dst.iter_mut() {
        *slot = 0;
    }
    let mut i = 0usize;
    for ch in src.encode_utf16() {
        if i + 1 >= dst.len() {
            break;
        }
        dst[i] = ch;
        i += 1;
    }
    dst[i] = 0;
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn roundtrip_ascii() {
        let w = to_wide("abc");
        assert_eq!(from_wide_buf(&w), "abc");
        assert_eq!(w.len(), 4);
    }

    #[test]
    fn roundtrip_cjk() {
        let w = to_wide("微信通知器");
        assert_eq!(from_wide_buf(&w), "微信通知器");
    }

    #[test]
    fn fixed_truncates_without_panic() {
        let mut buf = [0u16; 4];
        write_wide_fixed(&mut buf, "微信通知器");
        assert_eq!(buf[3], 0);
        assert_eq!(from_wide_buf(&buf), "微信通");
    }
}
