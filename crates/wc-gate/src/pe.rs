//! 最小 PE 节表解析：只提供 gate 扫描要用的四个量（RVA / 虚拟大小 / 文件偏移 / 文件大小 / 节属性）。
//!
//! 对应 Python `pe_sections` / `section_for_rva` / `offset_to_rva`（wx_uia_gate.py L114-148）。
//! 解析失败一律返回空表，不 panic：扫描不到候选时上层会走到版本兜底表。

/// 节表 `Characteristics` 里的可执行位。
pub const IMAGE_SCN_MEM_EXECUTE: u32 = 0x2000_0000;
/// 节表 `Characteristics` 里的可写位。gate 字节必须落在可写节里才有意义。
pub const IMAGE_SCN_MEM_WRITE: u32 = 0x8000_0000;

const PE_SIGNATURE: &[u8; 4] = b"PE\0\0";
const SECTION_HEADER_SIZE: usize = 40;

/// 一个 PE 节头。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Section {
    pub name: String,
    /// 该节在内存里的 RVA。
    pub rva: u32,
    /// `VirtualSize`。
    pub vsize: u32,
    /// `SizeOfRawData`。
    pub raw_size: u32,
    /// `PointerToRawData`（文件偏移）。
    pub raw_ptr: u32,
    /// `Characteristics`。
    pub chars: u32,
}

impl Section {
    #[inline]
    pub fn is_exec(&self) -> bool {
        self.chars & IMAGE_SCN_MEM_EXECUTE != 0
    }

    #[inline]
    pub fn is_write(&self) -> bool {
        self.chars & IMAGE_SCN_MEM_WRITE != 0
    }

    /// RVA 是否落在本节（按 `max(VirtualSize, SizeOfRawData)` 取并集，与 Python 一致）。
    #[inline]
    pub fn contains_rva(&self, rva: u32) -> bool {
        let span = self.vsize.max(self.raw_size);
        rva >= self.rva && (rva - self.rva) < span
    }

    /// 文件偏移是否落在本节的数据区。
    #[inline]
    pub fn contains_offset(&self, offset: u32) -> bool {
        offset >= self.raw_ptr && (offset - self.raw_ptr) < self.raw_size
    }
}

#[inline]
fn u16_at(d: &[u8], off: usize) -> Option<u16> {
    d.get(off..off + 2)
        .map(|b| u16::from_le_bytes([b[0], b[1]]))
}

#[inline]
fn u32_at(d: &[u8], off: usize) -> Option<u32> {
    d.get(off..off + 4)
        .map(|b| u32::from_le_bytes([b[0], b[1], b[2], b[3]]))
}

/// 解析节表。任何越界 / 魔数不符都返回空 `Vec`。
pub fn parse_sections(data: &[u8]) -> Vec<Section> {
    let Some(pe_off) = u32_at(data, 0x3C).map(|v| v as usize) else {
        return Vec::new();
    };
    if data.get(pe_off..pe_off + 4) != Some(&PE_SIGNATURE[..]) {
        return Vec::new();
    }
    let coff = pe_off + 4;
    let (Some(count), Some(opt_size)) = (u16_at(data, coff + 2), u16_at(data, coff + 16)) else {
        return Vec::new();
    };
    let sec_off = coff + 20 + opt_size as usize;

    let mut out = Vec::with_capacity(count as usize);
    for i in 0..count as usize {
        let off = sec_off + i * SECTION_HEADER_SIZE;
        let Some(name_raw) = data.get(off..off + 8) else {
            break;
        };
        let name_end = name_raw.iter().position(|&b| b == 0).unwrap_or(8);
        let name = String::from_utf8_lossy(&name_raw[..name_end]).into_owned();
        let (Some(vsize), Some(rva), Some(raw_size), Some(raw_ptr)) = (
            u32_at(data, off + 8),
            u32_at(data, off + 12),
            u32_at(data, off + 16),
            u32_at(data, off + 20),
        ) else {
            break;
        };
        let Some(chars) = u32_at(data, off + 36) else {
            break;
        };
        out.push(Section {
            name,
            rva,
            vsize,
            raw_size,
            raw_ptr,
            chars,
        });
    }
    out
}

/// 按 RVA 找节。
pub fn section_for_rva(sections: &[Section], rva: u32) -> Option<&Section> {
    sections.iter().find(|s| s.contains_rva(rva))
}

/// 文件偏移转 RVA；落在节数据之外（overlay / 节间空隙）返回 `None`。
pub fn offset_to_rva(sections: &[Section], offset: u32) -> Option<u32> {
    sections
        .iter()
        .find(|s| s.contains_offset(offset))
        .map(|s| s.rva + (offset - s.raw_ptr))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn empty_on_garbage() {
        assert!(parse_sections(b"").is_empty());
        assert!(parse_sections(&[0u8; 64]).is_empty());
    }

    #[test]
    fn rva_roundtrip() {
        let s = Section {
            name: ".text".into(),
            rva: 0x1000,
            vsize: 0x200,
            raw_size: 0x200,
            raw_ptr: 0x400,
            chars: IMAGE_SCN_MEM_EXECUTE,
        };
        let sects = [s];
        assert_eq!(offset_to_rva(&sects, 0x500), Some(0x1100));
        assert_eq!(offset_to_rva(&sects, 0x10), None);
        assert_eq!(section_for_rva(&sects, 0x1100).map(|x| x.name.as_str()), Some(".text"));
        assert!(section_for_rva(&sects, 0x1300).is_none());
        assert!(sects[0].is_exec());
        assert!(!sects[0].is_write());
    }
}
