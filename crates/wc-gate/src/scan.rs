//! gate 字节定位：字符串 xref 排序 + 特征码扫描 + 版本兜底。
//!
//! 对应 Python `scan_candidates` / `candidates_for` / `mark_verified` / `rip_xrefs`
//! （wx_uia_gate.py L154-266）。改动要点：
//!
//! - RIP 相对 LEA 的交叉引用改由 `iced-x86` 真正解码指令得到，不再用正则猜 ModRM；
//!   正则版会把 `8D 05 xx xx xx xx` 之外的位置误算（例如 `8D 0D` 是 lea ecx 而不是 lea rax），
//!   同时漏掉 REX 前缀长度可变的写法。
//! - 特征码扫描与节内解码都按 4MB 分块交给 `rayon` 并行，198MB 的 Weixin.dll 首次扫描
//!   从 Python 版的数秒降到亚秒级。
//! - 负结果（扫过但没有）照样写缓存，避免每次启动重扫 198MB。

use std::collections::BTreeSet;
use std::ops::Deref;
use std::path::Path;

use iced_x86::{Decoder, DecoderOptions, Mnemonic};
use rayon::prelude::*;

use crate::cache::{dll_identity, default_cache_path, load, save, GateCache};
use crate::pe::{offset_to_rva, parse_sections, section_for_rva, Section};

/// DLL 字节来源。优先内存映射（198MB 的 Weixin.dll 不占提交内存峰值），
/// 映射失败再退回整份读入。
enum Blob {
    Mapped(memmap2::Mmap),
    Owned(Vec<u8>),
}

impl Deref for Blob {
    type Target = [u8];

    fn deref(&self) -> &[u8] {
        match self {
            Blob::Mapped(m) => m,
            Blob::Owned(v) => v,
        }
    }
}

fn load_bytes(path: &Path) -> Option<Blob> {
    if let Ok(file) = std::fs::File::open(path) {
        // SAFETY: 只读映射；微信升级会替换整个目录，不会原地截断正在映射的文件。
        if let Ok(map) = unsafe { memmap2::Mmap::map(&file) } {
            return Some(Blob::Mapped(map));
        }
    }
    std::fs::read(path).ok().map(Blob::Owned)
}

/// Qt 无障碍核心字符串，用作"离 gate 多远"的排序锚点。
pub const QACCESSIBLE_CORE_STRING: &[u8] = b"qt.accessibility.core";

/// 已知版本的 gate 活跃字节 RVA。扫描失败时的兜底，扫描结果优先。
pub const ACTIVE_RVA_BY_VERSION: &[(&str, u32)] = &[
    ("4.2.0.13", 0x0B50ABC8),
    ("4.1.11.22", 0x0A1E7DB8),
    ("4.1.13.65", 0x0AE2B0C8),
    ("4.1.15.13", 0x0B135C38),
    ("4.1.15.53", 0x0B3959D8),
];

/// `test rcx,rcx / jz / cmp byte ptr [rip+disp32],0 / jz` 里的固定头。
const GATE_HEAD: [u8; 5] = [0x48, 0x85, 0xC9, 0x0F, 0x84];
/// 整条特征的总长（含 `disp32`）。
const GATE_LEN: usize = 18;
/// `disp32` 在特征内的偏移。
const GATE_DISP_OFF: usize = 11;
/// 「离 qt.accessibility.core 的 xref 不超过 128KB」才算可靠候选。
const NEAR_DISTANCE: u64 = 0x2_0000;

const SCAN_CHUNK: usize = 4 << 20;

#[inline]
fn is_gate_at(data: &[u8], pos: usize) -> bool {
    // 48 85 C9         test rcx,rcx
    // 0F 84 rel32      jz
    // 80 3D disp32 00  cmp byte ptr [rip+disp32], 0
    // 0F 84 rel32      jz
    matches!(
        (
            data.get(pos + 9),
            data.get(pos + 10),
            data.get(pos + 15),
            data.get(pos + 16),
            data.get(pos + 17),
        ),
        (Some(0x80), Some(0x3D), Some(0x00), Some(0x0F), Some(0x84))
    )
}

/// 全文件搜 gate 特征，返回命中起点（文件偏移），升序。
fn find_gate_matches(data: &[u8]) -> Vec<usize> {
    if data.len() < GATE_LEN {
        return Vec::new();
    }
    let starts: Vec<usize> = (0..data.len()).step_by(SCAN_CHUNK).collect();
    let mut hits: Vec<usize> = starts
        .par_iter()
        .flat_map_iter(|&chunk_start| {
            let chunk_end = (chunk_start + SCAN_CHUNK).min(data.len());
            // 尾部多读 GATE_LEN 字节，跨块的特征在本块里也能完整校验。
            let slice_end = (chunk_end + GATE_LEN).min(data.len());
            let slice = &data[chunk_start..slice_end];
            let mut local = Vec::new();
            for rel in memchr::memmem::find_iter(slice, &GATE_HEAD) {
                let pos = chunk_start + rel;
                if pos >= chunk_end {
                    break; // 归下一块处理
                }
                if pos + GATE_LEN > data.len() {
                    break;
                }
                if is_gate_at(data, pos) {
                    local.push(pos);
                }
            }
            local
        })
        .collect();
    hits.sort_unstable();
    hits
}

/// 可执行段里 RIP 相对引用 `target_rva` 的 LEA 指令 RVA。
pub fn rip_xrefs(data: &[u8], sections: &[Section], target_rva: u32) -> Vec<u32> {
    let target = target_rva as u64;
    let mut hits: Vec<u32> = sections
        .par_iter()
        .filter(|s| s.is_exec())
        .flat_map_iter(|s| {
            let start = s.raw_ptr as usize;
            let Some(code) = data.get(start..) else {
                return Vec::new();
            };
            let size = (s.raw_size as usize).min(code.len());
            if size < 8 {
                return Vec::new();
            }
            let code = &code[..size];
            let mut decoder = Decoder::with_ip(64, code, s.rva as u64, DecoderOptions::NONE);
            let mut local = Vec::new();
            while decoder.can_decode() {
                let instr = decoder.decode();
                if instr.mnemonic() != Mnemonic::Lea || !instr.is_ip_rel_memory_operand() {
                    continue;
                }
                // `ip_rel_memory_address()` 给的是已经算好的绝对地址（RIP 下一条 + disp32），
                // 不能自己再拿 `memory_displacement64()` 叠一次，否则偏移翻倍。
                if instr.ip_rel_memory_address() == target {
                    local.push(instr.ip() as u32);
                }
            }
            local
        })
        .collect();
    hits.sort_unstable();
    hits.dedup();
    hits
}

/// 按缓存 / 扫描取候选（会落盘）。空结果同样是缓存的一部分。
pub fn scan_candidates(dll_path: &Path, cache_path: Option<&Path>) -> Vec<u32> {
    let cache_path = cache_path
        .map(Path::to_path_buf)
        .unwrap_or_else(default_cache_path);
    let identity = dll_identity(dll_path);

    let cached = load(&cache_path);
    if let Some(entry) = cached.get(&identity) {
        if let Some(list) = &entry.candidates {
            return list.clone();
        }
    }

    let Some(data) = load_bytes(dll_path) else {
        return Vec::new();
    };
    let data: &[u8] = &data;
    let sections = parse_sections(data);
    if sections.is_empty() {
        return Vec::new();
    }

    let core_rva = memchr::memmem::find(data, QACCESSIBLE_CORE_STRING)
        .and_then(|off| offset_to_rva(&sections, off as u32));
    let core_xrefs = core_rva
        .map(|rva| rip_xrefs(data, &sections, rva))
        .unwrap_or_default();

    let raw_hits: Vec<usize> = find_gate_matches(data);

    let found: Vec<(u64, u32)> = raw_hits
        .par_iter()
        .filter_map(|&pos| {
            let match_rva = offset_to_rva(&sections, pos as u32)?;
            let disp_rva = offset_to_rva(&sections, (pos + GATE_DISP_OFF) as u32)?;
            let sec = section_for_rva(&sections, match_rva)?;
            if !sec.is_exec() {
                return None;
            }
            // cmp byte ptr [rip+disp32], 0 的指令首字节在 disp 前 2 字节，
            // 整条指令 7 字节：cmp_rva + 7 + disp32 = 被读地址。
            let cmp_rva = disp_rva.wrapping_sub(2);
            let disp = i32::from_le_bytes([
                data[pos + GATE_DISP_OFF],
                data[pos + GATE_DISP_OFF + 1],
                data[pos + GATE_DISP_OFF + 2],
                data[pos + GATE_DISP_OFF + 3],
            ]);
            let target_rva = (cmp_rva as i64 + 7 + disp as i64) as u32;
            let tgt = section_for_rva(&sections, target_rva)?;
            if !tgt.is_write() {
                return None;
            }
            let dist = if core_xrefs.is_empty() {
                u32::MAX as u64
            } else {
                core_xrefs
                    .iter()
                    .map(|&x| (match_rva as i64 - x as i64).unsigned_abs())
                    .min()
                    .unwrap_or(u32::MAX as u64)
            };
            Some((dist, target_rva))
        })
        .collect();

    let mut cache = load(&cache_path);
    let entry = cache.entry(identity).or_default();

    if found.is_empty() {
        entry.candidates = Some(Vec::new());
        save(&cache, &cache_path);
        return Vec::new();
    }

    let mut sorted = found;
    sorted.sort_by_key(|(dist, rva)| (*dist, *rva));
    let near: Vec<u32> = sorted
        .iter()
        .filter(|(dist, _)| *dist <= NEAR_DISTANCE)
        .map(|(_, rva)| *rva)
        .collect();
    let pool = if near.is_empty() {
        sorted.iter().map(|(_, rva)| *rva).collect::<Vec<u32>>()
    } else {
        near
    };
    let mut seen = BTreeSet::new();
    let ordered: Vec<u32> = pool.into_iter().filter(|rva| seen.insert(*rva)).collect();

    entry.candidates = Some(ordered.clone());
    save(&cache, &cache_path);
    ordered
}

/// 候选顺序：上次真正生效过的地址 > 特征扫描 > 版本兜底表。
pub fn candidates_for(dll_path: &Path, cache_path: Option<&Path>) -> Vec<u32> {
    let cache_path_buf = cache_path
        .map(Path::to_path_buf)
        .unwrap_or_else(default_cache_path);
    let identity = dll_identity(dll_path);
    let cache = load(&cache_path_buf);

    let mut out: Vec<u32> = Vec::new();
    if let Some(verified) = cache.get(&identity).and_then(|e| e.verified) {
        out.push(verified);
    }
    for rva in scan_candidates(dll_path, Some(&cache_path_buf)) {
        if !out.contains(&rva) {
            out.push(rva);
        }
    }
    if let Some(version) = dll_path
        .parent()
        .and_then(|p| p.file_name())
        .map(|n| n.to_string_lossy().into_owned())
    {
        if let Some((_, rva)) = ACTIVE_RVA_BY_VERSION
            .iter()
            .find(|(name, _)| *name == version)
        {
            if !out.contains(rva) {
                out.push(*rva);
            }
        }
    }
    out
}

/// 主线程确认控件树真的可用后，把生效地址固化成首选候选。
pub fn mark_verified(dll_path: &Path, rva: u32, cache_path: Option<&Path>) {
    let cache_path = cache_path
        .map(Path::to_path_buf)
        .unwrap_or_else(default_cache_path);
    let mut cache: GateCache = load(&cache_path);
    let entry = cache.entry(dll_identity(dll_path)).or_default();
    entry.verified = Some(rva);
    save(&cache, &cache_path);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn gate_header_detection() {
        let mut blob = vec![0u8; 0];
        blob.extend_from_slice(&GATE_HEAD);
        blob.extend_from_slice(&[0x11, 0x22, 0x33, 0x44]);
        blob.extend_from_slice(&[0x80, 0x3D]);
        blob.extend_from_slice(&[0xAA, 0xBB, 0xCC, 0xDD]);
        blob.extend_from_slice(&[0x00, 0x0F, 0x84]);
        assert_eq!(find_gate_matches(&blob), vec![0]);
        assert!(is_gate_at(&blob, 0));
    }

    #[test]
    fn gate_header_rejects_short() {
        assert!(find_gate_matches(&GATE_HEAD).is_empty());
    }

    #[test]
    fn rip_lea_found_and_sorted() {
        // mov rax,1（7 字节）; lea rax,[rip+0]（7 字节）; ret
        let code = [0x48, 0xC7, 0xC0, 0x01, 0x00, 0x00, 0x00, 0x48, 0x8D, 0x05, 0x00, 0x00, 0x00, 0x00, 0xC3];
        let sections = [Section {
            name: ".text".into(),
            rva: 0x1000,
            vsize: code.len() as u32,
            raw_size: code.len() as u32,
            raw_ptr: 0,
            chars: crate::pe::IMAGE_SCN_MEM_EXECUTE,
        }];
        // lea 位于 RVA 0x1007（首条指令 7 字节），长 7 → 目标 = 0x100E
        let hits = rip_xrefs(&code, &sections, 0x100E);
        assert_eq!(hits, vec![0x1007]);
    }
}
