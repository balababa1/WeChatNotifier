//! 文字渲染：FreeType 同源软件光栅（与原版 Pillow 同一引擎），`ab_glyph` 显式回退。
//!
//! 设计要点（与原版 Pillow 对齐）：
//! - 字号口径与原版一致：`_pt2px(pt, s) = max(1, ceil(pt * s * 96 / 72 - 1e-6))`，
//!   本模块直接接收**像素字号**，由调用方用 [`crate::panel_content::px_per_pt`] 换算。
//! - 字形与 hinting 直接来自 FreeType（与 Pillow `ImageFont.truetype` 同源）：
//!   逐字 `advance = advance.x >> 6`、落点 `(x0 + pen + bitmap_left, baseline - bitmap_top)`、
//!   同像素多次覆盖走标准 src-over 混色、`lm` 中线偏移 `((asc + desc) / 2 + 32) >> 6`。
//! - **零 DIB / 零 D2D / 零 COM**：字形位图直接合成到软件 `Canvas`，不申请画布大小位图，
//!   也不做全画布扫描；字形位图带缓存，避免每次重绘重复 FreeType 光栅化。
//! - `libfreetype.dll` 以字节内嵌进 exe（单文件发布不破坏），首次使用时按内容哈希释放到
//!   `data\bin\` 下并用绝对路径 `LoadLibraryW` 加载（防当前目录 DLL 劫持）。
//!   若极端情况下 FreeType 加载失败，回退纯 Rust `ab_glyph` 并**显式写日志**（不静默兜底）。

use std::cell::{Cell, RefCell};
use std::collections::HashMap;
use std::ffi::{c_char, c_void, CString};
use std::io::Write as IoWrite;
use std::marker::PhantomData;
use std::path::{Path, PathBuf};
use std::rc::Rc;

use ab_glyph::{Font, FontVec, PxScale, ScaleFont};
use windows::core::{Error as WinError, HRESULT, Result as WinResult};

use crate::canvas::Canvas;
use crate::color::Rgba;

/// 字体族与原版 `_FONT_CANDIDATES` 中的中文字体候选保持一致。
pub const DEFAULT_FONT_FAMILY: &str = "Microsoft YaHei";

/// 一次文字绘制的样式参数。
#[derive(Clone, Debug, PartialEq)]
pub struct FontSpec {
    pub family: String,
    /// 像素字号（已按 96/72 折算并向上取整）。
    pub size_px: f32,
    pub bold: bool,
}

impl FontSpec {
    pub fn new(family: &str, size_px: f32, bold: bool) -> Self {
        Self {
            family: family.to_string(),
            size_px,
            bold,
        }
    }

    pub fn yahei(size_px: f32, bold: bool) -> Self {
        Self::new(DEFAULT_FONT_FAMILY, size_px, bold)
    }
}

/// 文字墨迹包围盒；坐标相对原版 Pillow `lm` 锚点位置（上负下正、左正右正）。
#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct InkBox {
    pub left: f32,
    pub top: f32,
    pub right: f32,
    pub bottom: f32,
}

impl InkBox {
    pub fn width(&self) -> f32 {
        self.right - self.left
    }

    pub fn height(&self) -> f32 {
        self.bottom - self.top
    }
}

/// 文字锚点，语义与原版 Pillow `ImageDraw.text(anchor=...)` 一致。
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum TextAnchor {
    /// `lm`：x 为排版原点，y 为行中线。
    LeftMiddle,
    /// `rm`：按排版宽度（advance）右对齐到 x。
    RightMiddle,
    /// `mm`：水平居中 + 行中线。
    CenterMiddle,
    /// `lt`：x 为排版原点，y 为墨迹顶部。
    LeftTop,
}

/// 内嵌 FreeType 动态库（FreeType 2.14.3，与 C 主工程 vendor 同一份，SHA256 13D9BDCE…）。
static FT_DLL_BYTES: &[u8] = include_bytes!("../vendor/freetype/libfreetype.dll");

#[link(name = "kernel32")]
extern "system" {
    fn LoadLibraryW(name: *const u16) -> *mut c_void;
    fn GetProcAddress(module: *mut c_void, name: *const c_char) -> *mut c_void;
}

fn to_wide(s: &str) -> Vec<u16> {
    s.encode_utf16().chain(std::iter::once(0)).collect()
}

fn windows_fonts_dir() -> String {
    let root = std::env::var("SystemRoot").unwrap_or_else(|_| "C:\\Windows".to_string());
    format!("{root}\\Fonts")
}

fn normal_font_paths() -> Vec<String> {
    let d = windows_fonts_dir();
    vec![format!("{d}\\msyh.ttc"), format!("{d}\\msyh.ttf")]
}

fn bold_font_paths() -> Vec<String> {
    let d = windows_fonts_dir();
    vec![format!("{d}\\msyhbd.ttc"), format!("{d}\\msyhbd.ttf")]
}

fn emoji_font_paths() -> Vec<String> {
    let d = windows_fonts_dir();
    vec![format!("{d}\\seguiemj.ttf")]
}

/// 原版 `_is_emoji_char` 同口径码段。
pub fn is_emoji_char(ch: char) -> bool {
    let c = ch as u32;
    (0x2190..=0x21FF).contains(&c)
        || (0x2300..=0x23FF).contains(&c)
        || (0x2460..=0x24FF).contains(&c)
        || (0x25A0..=0x27BF).contains(&c)
        || (0x2B00..=0x2BFF).contains(&c)
        || (0x1F000..=0x1FAFF).contains(&c)
        || (0x1F1E6..=0x1F1FF).contains(&c)
}

/// 原版 `_split_runs` 同口径分段；FE0F/FE0E/200D 并入当前段且不触发段切换。
fn split_emoji_runs(text: &str) -> Vec<(String, bool)> {
    let mut out: Vec<(String, bool)> = Vec::new();
    let mut cur = String::new();
    let mut cur_emoji = false;
    for ch in text.chars() {
        if ch == '\u{fe0f}' || ch == '\u{fe0e}' || ch == '\u{200d}' {
            cur.push(ch);
            continue;
        }
        let e = is_emoji_char(ch);
        if cur.is_empty() {
            cur_emoji = e;
        } else if e != cur_emoji {
            out.push((std::mem::take(&mut cur), cur_emoji));
            cur_emoji = e;
        }
        cur.push(ch);
    }
    if !cur.is_empty() {
        out.push((cur, cur_emoji));
    }
    out
}

fn data_bin_dirs() -> Vec<PathBuf> {
    let mut out = Vec::new();
    if let Ok(d) = std::env::var("WCNOTIFIER_DATA_DIR") {
        if !d.trim().is_empty() {
            out.push(PathBuf::from(d).join("bin"));
        }
    }
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            out.push(dir.join("data").join("bin"));
        }
    }
    out.push(std::env::temp_dir().join("WeChatNotifier-ft"));
    out
}

fn fnv1a64(bytes: &[u8]) -> u64 {
    let mut h: u64 = 0xcbf29ce484222325;
    for &b in bytes {
        h ^= b as u64;
        h = h.wrapping_mul(0x100000001b3);
    }
    h
}

fn load_module(path: &Path) -> *mut c_void {
    let s = path.to_string_lossy().to_string();
    unsafe { LoadLibraryW(to_wide(&s).as_ptr()) }
}

/// 把内嵌的 `libfreetype.dll` 释放到本地内容寻址路径并加载；失败返回原因说明。
fn load_embedded_freetype() -> std::result::Result<(*mut c_void, String), String> {
    let tag = format!("{:016x}", fnv1a64(FT_DLL_BYTES));
    let file_name = format!("libfreetype-{tag}.dll");
    let mut errs = Vec::new();
    for dir in data_bin_dirs() {
        if let Err(e) = std::fs::create_dir_all(&dir) {
            errs.push(format!("建目录 {} 失败：{e}", dir.display()));
            continue;
        }
        let target = dir.join(&file_name);
        let need_write = match std::fs::metadata(&target) {
            Ok(m) => m.len() != FT_DLL_BYTES.len() as u64,
            Err(_) => true,
        };
        if need_write {
            let tmp = dir.join(format!(".{file_name}.{}.tmp", std::process::id()));
            let write_res = (|| -> std::io::Result<()> {
                let mut f = std::fs::File::create(&tmp)?;
                f.write_all(FT_DLL_BYTES)?;
                f.sync_all()?;
                drop(f);
                std::fs::rename(&tmp, &target)
            })();
            if let Err(e) = write_res {
                let _ = std::fs::remove_file(&tmp);
                // 并发下别的进程可能已写好同一目标
                if std::fs::metadata(&target).map(|m| m.len() != FT_DLL_BYTES.len() as u64).unwrap_or(true) {
                    errs.push(format!("释放 {} 失败：{e}", target.display()));
                    continue;
                }
            }
        }
        let m = load_module(&target);
        if !m.is_null() {
            return Ok((m, format!("embedded:{}", target.display())));
        }
        errs.push(format!("LoadLibraryW {} 失败", target.display()));
    }
    Err(errs.join("；"))
}

// ---------------------------------------------------------------- FreeType FFI

type FtError = i32;
type FtPos = i32;

#[repr(C)]
#[derive(Clone, Copy)]
struct FtVector {
    x: FtPos,
    y: FtPos,
}

#[repr(C)]
#[derive(Clone, Copy)]
struct FtGeneric {
    data: *mut c_void,
    finalizer: *mut c_void,
}

#[repr(C)]
#[derive(Clone, Copy)]
struct FtGlyphMetrics {
    width: FtPos,
    height: FtPos,
    hori_bearing_x: FtPos,
    hori_bearing_y: FtPos,
    hori_advance: FtPos,
    vert_bearing_x: FtPos,
    vert_bearing_y: FtPos,
    vert_advance: FtPos,
}

#[repr(C)]
#[derive(Clone, Copy)]
struct FtBitmap {
    rows: u32,
    width: u32,
    pitch: i32,
    buffer: *mut u8,
    num_grays: u16,
    pixel_mode: u8,
    palette_mode: u8,
    palette: *mut c_void,
}

/// `FT_GlyphSlotRec` 的前缀（只到 `bitmap_top`，后面的字段不读）。
#[repr(C)]
#[derive(Clone, Copy)]
struct FtGlyphSlot {
    library: *mut c_void,
    face: *mut FTFaceRec,
    next: *mut c_void,
    glyph_index: u32,
    generic: FtGeneric,
    metrics: FtGlyphMetrics,
    linear_hori_advance: i32,
    linear_vert_advance: i32,
    advance: FtVector,
    format: u32,
    bitmap: FtBitmap,
    bitmap_left: i32,
    bitmap_top: i32,
}

#[repr(C)]
#[derive(Clone, Copy)]
struct FtSizeMetrics {
    x_ppem: u16,
    y_ppem: u16,
    x_scale: i32,
    y_scale: i32,
    ascender: FtPos,
    descender: FtPos,
    height: FtPos,
    max_advance: FtPos,
}

#[repr(C)]
#[derive(Clone, Copy)]
struct FtSizeRec {
    face: *mut c_void,
    generic: FtGeneric,
    metrics: FtSizeMetrics,
}

/// `FT_FaceRec` 的前缀（只到 `size`）。
#[repr(C)]
#[derive(Clone, Copy)]
struct FTFaceRec {
    num_faces: i32,
    face_index: i32,
    face_flags: i32,
    style_flags: i32,
    num_glyphs: i32,
    family_name: *mut c_char,
    style_name: *mut c_char,
    num_fixed_sizes: i32,
    available_sizes: *mut c_void,
    num_charmaps: i32,
    charmaps: *mut c_void,
    generic: FtGeneric,
    bbox: [i32; 4],
    units_per_em: u16,
    ascender: i16,
    descender: i16,
    height: i16,
    max_advance_width: i16,
    max_advance_height: i16,
    underline_position: i16,
    underline_thickness: i16,
    glyph: *mut FtGlyphSlot,
    size: *mut FtSizeRec,
}

type FtInitFreeType = unsafe extern "C" fn(*mut *mut c_void) -> FtError;
type FtNewFace = unsafe extern "C" fn(*mut c_void, *const c_char, i32, *mut *mut FTFaceRec) -> FtError;
type FtSetCharSize = unsafe extern "C" fn(*mut FTFaceRec, i32, i32, u32, u32) -> FtError;
type FtLoadGlyph = unsafe extern "C" fn(*mut FTFaceRec, u32, i32) -> FtError;
type FtRenderGlyph = unsafe extern "C" fn(*mut FtGlyphSlot, u32) -> FtError;
type FtCharIndex = unsafe extern "C" fn(*mut FTFaceRec, u32) -> u32;
type FtDoneFace = unsafe extern "C" fn(*mut FTFaceRec) -> FtError;
type FtDoneFreeType = unsafe extern "C" fn(*mut c_void) -> FtError;

struct FtApi {
    init: FtInitFreeType,
    new_face: FtNewFace,
    set_char_size: FtSetCharSize,
    load_glyph: FtLoadGlyph,
    render_glyph: FtRenderGlyph,
    char_index: FtCharIndex,
    done_face: FtDoneFace,
    done_lib: FtDoneFreeType,
}

struct FtLib {
    api: FtApi,
    library: *mut c_void,
    normal: *mut FTFaceRec,
    bold: *mut FTFaceRec,
    emoji: *mut FTFaceRec,
    normal_size_66: Cell<i32>,
    bold_size_66: Cell<i32>,
    emoji_size_66: Cell<i32>,
    glyph_cache: RefCell<HashMap<(u8, i32, char), Rc<FtGlyph>>>,
}

impl Drop for FtLib {
    fn drop(&mut self) {
        unsafe {
            if !self.normal.is_null() {
                (self.api.done_face)(self.normal);
            }
            if !self.bold.is_null() {
                (self.api.done_face)(self.bold);
            }
            if !self.emoji.is_null() {
                (self.api.done_face)(self.emoji);
            }
            if !self.library.is_null() {
                (self.api.done_lib)(self.library);
            }
        }
    }
}

unsafe fn resolve_sym<T: Copy>(module: *mut c_void, name: &str) -> std::result::Result<T, String> {
    let ansi: Vec<u8> = name.bytes().chain(std::iter::once(0)).collect();
    let ptr = GetProcAddress(module, ansi.as_ptr() as *const c_char);
    if ptr.is_null() {
        return Err(format!("缺导出符号 {name}"));
    }
    Ok(std::mem::transmute_copy(&ptr))
}

unsafe fn open_face(
    api: &FtApi,
    library: *mut c_void,
    paths: &[String],
) -> std::result::Result<*mut FTFaceRec, String> {
    for path in paths {
        let Ok(c_path) = CString::new(path.as_str()) else {
            continue;
        };
        let mut face: *mut FTFaceRec = std::ptr::null_mut();
        if (api.new_face)(library, c_path.as_ptr(), 0, &mut face) == 0 && !face.is_null() {
            return Ok(face);
        }
    }
    Err(format!("FreeType 无法打开字体文件：{paths:?}"))
}

impl FtLib {
    fn load(module: *mut c_void) -> std::result::Result<Self, String> {
        unsafe {
            let api = FtApi {
                init: resolve_sym(module, "FT_Init_FreeType")?,
                new_face: resolve_sym(module, "FT_New_Face")?,
                set_char_size: resolve_sym(module, "FT_Set_Char_Size")?,
                load_glyph: resolve_sym(module, "FT_Load_Glyph")?,
                render_glyph: resolve_sym(module, "FT_Render_Glyph")?,
                char_index: resolve_sym(module, "FT_Get_Char_Index")?,
                done_face: resolve_sym(module, "FT_Done_Face")?,
                done_lib: resolve_sym(module, "FT_Done_FreeType")?,
            };
            let mut library: *mut c_void = std::ptr::null_mut();
            if (api.init)(&mut library) != 0 || library.is_null() {
                return Err("FT_Init_FreeType 失败".to_string());
            }
            let normal = open_face(&api, library, &normal_font_paths());
            let bold = open_face(&api, library, &bold_font_paths());
            match (normal, bold) {
                (Ok(normal), Ok(bold)) => {
                    // emoji 字体可选（seguiemj.ttf）：缺失或加载失败时回退主字体，不阻塞弹窗。
                    let emoji = open_face(&api, library, &emoji_font_paths()).unwrap_or(std::ptr::null_mut());
                    Ok(Self {
                        api,
                        library,
                        normal,
                        bold,
                        emoji,
                        normal_size_66: Cell::new(-1),
                        bold_size_66: Cell::new(-1),
                        emoji_size_66: Cell::new(-1),
                        glyph_cache: RefCell::new(HashMap::new()),
                    })
                }
                (n, b) => {
                    if let Ok(f) = n {
                        (api.done_face)(f);
                    }
                    if let Ok(f) = b {
                        (api.done_face)(f);
                    }
                    (api.done_lib)(library);
                    Err(format!(
                        "雅黑字体打开失败 normal={} bold={}",
                        n.is_ok(),
                        b.is_ok()
                    ))
                }
            }
        }
    }

    fn kind_of(bold: bool) -> u8 {
        if bold { 1 } else { 0 }
    }

    fn face(&self, bold: bool) -> *mut FTFaceRec {
        self.face_for(Self::kind_of(bold))
    }

    fn face_for(&self, kind: u8) -> *mut FTFaceRec {
        match kind {
            1 => self.bold,
            2 if !self.emoji.is_null() => self.emoji,
            _ => self.normal,
        }
    }

    fn size_cell_for(&self, kind: u8) -> &Cell<i32> {
        match kind {
            1 => &self.bold_size_66,
            2 if !self.emoji.is_null() => &self.emoji_size_66,
            _ => &self.normal_size_66,
        }
    }

    fn set_size(&self, bold: bool, size_px: f32) -> i32 {
        self.set_size_kind(Self::kind_of(bold), size_px)
    }

    fn set_size_kind(&self, kind: u8, size_px: f32) -> i32 {
        let s66 = (size_px * 64.0).round() as i32;
        let cur = self.size_cell_for(kind);
        if cur.get() != s66 {
            unsafe { (self.api.set_char_size)(self.face_for(kind), 0, s66, 0, 0) };
            cur.set(s66);
        }
        s66
    }

    fn asc_desc_66(&self, kind: u8) -> (i32, i32) {
        let face = self.face_for(kind);
        unsafe {
            let size = (*face).size;
            if size.is_null() { (0, 0) } else { ((*size).metrics.ascender, (*size).metrics.descender) }
        }
    }

    fn asc_66_at(&self, size_px: f32, bold: bool) -> i32 {
        self.set_size(bold, size_px);
        let face = self.face(bold);
        unsafe {
            let size = (*face).size;
            if size.is_null() { 0 } else { (*size).metrics.ascender }
        }
    }

    fn desc_66_at(&self, size_px: f32, bold: bool) -> i32 {
        self.set_size(bold, size_px);
        let face = self.face(bold);
        unsafe {
            let size = (*face).size;
            if size.is_null() { 0 } else { (*size).metrics.descender }
        }
    }

    fn glyph(&self, ch: char, s66: i32, size_px: f32, bold: bool) -> Rc<FtGlyph> {
        self.glyph_kind(Self::kind_of(bold), ch, s66, size_px)
    }

    fn glyph_kind(&self, kind: u8, ch: char, s66: i32, size_px: f32) -> Rc<FtGlyph> {
        let key = (kind, s66, ch);
        if let Some(g) = self.glyph_cache.borrow().get(&key) {
            return g.clone();
        }
        self.set_size_kind(kind, size_px);
        let face = self.face_for(kind);
        let index = unsafe { (self.api.char_index)(face, ch as u32) };
        let slot_ptr = unsafe { (*face).glyph };
        let ok = unsafe { (self.api.load_glyph)(face, index, 0) } == 0
            && unsafe { (self.api.render_glyph)(slot_ptr, 0) } == 0;
        let slot: FtGlyphSlot = if ok { unsafe { *slot_ptr } } else { unsafe { std::mem::zeroed() } };
        let advance = if ok { (slot.advance.x >> 6) as i64 } else { 0 };
        let advance_66 = if ok { slot.advance.x as i64 } else { 0 };
        let (data, width, rows) = if ok && slot.bitmap.width > 0 && slot.bitmap.rows > 0 {
            let (w, h) = (slot.bitmap.width as usize, slot.bitmap.rows as usize);
            let pitch = slot.bitmap.pitch;
            let mut buf = vec![0u8; w * h];
            if !slot.bitmap.buffer.is_null() {
                let base = slot.bitmap.buffer as *const u8;
                for row in 0..h {
                    unsafe {
                        let src_row = if pitch >= 0 {
                            base.add(row * pitch as usize)
                        } else {
                            base.offset(-((h as isize - 1 - row as isize) * (-pitch) as isize))
                        };
                        std::ptr::copy_nonoverlapping(src_row, buf[row * w..(row + 1) * w].as_mut_ptr(), w);
                    }
                }
            }
            (buf, w as i64, h as i64)
        } else {
            (Vec::new(), 0, 0)
        };
        let rc = Rc::new(FtGlyph {
            data,
            width,
            rows,
            left: slot.bitmap_left as i64,
            top: slot.bitmap_top as i64,
            advance,
            advance_66,
        });
        if self.glyph_cache.borrow().len() >= 8192 {
            self.glyph_cache.borrow_mut().clear();
        }
        self.glyph_cache.borrow_mut().insert(key, rc.clone());
        rc
    }

    fn glyphs(&self, text: &str, size_px: f32, bold: bool) -> Vec<Rc<FtGlyph>> {
        let s66 = self.set_size(bold, size_px);
        text.chars().map(|ch| self.glyph(ch, s66, size_px, bold)).collect()
    }

    /// 混合字体（含 emoji 分段）单行布局：26.6 累加 pen 后按像素取整定位字形。
    fn layout_mixed_line(&self, text: &str, size_px: f32, bold: bool) -> LineLayout {
        let main_kind = Self::kind_of(bold);
        self.set_size_kind(main_kind, size_px);
        let (asc_66, desc_66) = self.asc_desc_66(main_kind);
        let s66 = (size_px * 64.0).round() as i32;
        let mut items = Vec::new();
        let mut pen_66: i64 = 0;
        for (run, is_emoji) in split_emoji_runs(text) {
            let kind = if is_emoji && !self.emoji.is_null() { 2 } else { main_kind };
            self.set_size_kind(kind, size_px);
            for ch in run.chars() {
                let g = self.glyph_kind(kind, ch, s66, size_px);
                let pen_px = (pen_66 + 32) >> 6;
                pen_66 += g.advance_66;
                items.push((g, pen_px));
            }
        }
        self.set_size_kind(main_kind, size_px);
        LineLayout {
            items,
            adv_px: (pen_66 + 32) >> 6,
            asc_px: (asc_66 as i64 + 32) >> 6,
            mid_px: ((asc_66 as i64 + desc_66 as i64) / 2 + 32) >> 6,
            desc_px: (-desc_66 as i64 + 32) >> 6,
        }
    }
}

struct LineLayout {
    items: Vec<(Rc<FtGlyph>, i64)>,
    adv_px: i64,
    asc_px: i64,
    mid_px: i64,
    desc_px: i64,
}

struct FtGlyph {
    data: Vec<u8>,
    width: i64,
    rows: i64,
    left: i64,
    top: i64,
    advance: i64,
    advance_66: i64,
}

fn load_ab_font(paths: &[String]) -> Option<FontVec> {
    for p in paths {
        if let Ok(bytes) = std::fs::read(p) {
            if let Ok(f) = FontVec::try_from_vec_and_index(bytes, 0) {
                return Some(f);
            }
        }
    }
    None
}

fn log_fallback(reason: &str) {
    let msg = format!("FreeType 不可用，文字引擎回退到 ab_glyph：{reason}");
    eprintln!("[wc-render] {msg}");
    let log_dir = if let Ok(d) = std::env::var("WCNOTIFIER_DATA_DIR") {
        if !d.trim().is_empty() {
            Some(PathBuf::from(d))
        } else {
            None
        }
    } else {
        std::env::current_exe().ok().and_then(|p| p.parent().map(|d| d.join("data")))
    };
    if let Some(dir) = log_dir {
        let _ = std::fs::create_dir_all(&dir);
        if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(dir.join("debug.log")) {
            let _ = writeln!(f, "[wc-render] {msg}");
        }
    }
}

/// 同源文字光栅器：FreeType 主路径（零 DIB），`ab_glyph` 兜底。
/// 内部持有 FreeType 指针与缓存，限定单线程使用。
pub struct TextRenderer {
    ft: Option<FtLib>,
    ab_normal: Option<FontVec>,
    ab_bold: Option<FontVec>,
    backend_desc: String,
    _not_send: PhantomData<*mut c_void>,
}

fn e_fail() -> WinError {
    WinError::from(HRESULT(0x80004005u32 as i32))
}

impl TextRenderer {
    pub fn new() -> WinResult<Self> {
        match load_embedded_freetype() {
            Ok((module, src)) => match FtLib::load(module) {
                Ok(ft) => Ok(Self {
                    ft: Some(ft),
                    ab_normal: None,
                    ab_bold: None,
                    backend_desc: format!("FreeType ({src})"),
                    _not_send: PhantomData,
                }),
                Err(e) => {
                    log_fallback(&format!("内嵌 FreeType 初始化失败：{e}"));
                    Self::ab_only(format!("ab_glyph fallback ({e})"))
                }
            },
            Err(e) => {
                log_fallback(&format!("内嵌 libfreetype.dll 释放/加载失败：{e}"));
                Self::ab_only(format!("ab_glyph fallback ({e})"))
            }
        }
    }

    fn ab_only(desc: String) -> WinResult<Self> {
        let normal = load_ab_font(&normal_font_paths()).ok_or_else(e_fail)?;
        let bold = load_ab_font(&bold_font_paths()).ok_or_else(e_fail)?;
        Ok(Self {
            ft: None,
            ab_normal: Some(normal),
            ab_bold: Some(bold),
            backend_desc: desc,
            _not_send: PhantomData,
        })
    }

    /// 是否正在使用 FreeType 同源引擎。
    pub fn uses_freetype(&self) -> bool {
        self.ft.is_some()
    }

    /// 当前文字后端说明（用于诊断与 `--prerender` 输出）。
    pub fn backend_description(&self) -> &str {
        &self.backend_desc
    }

    fn ab_scaled(&self, size_px: f32, bold: bool) -> ab_glyph::PxScaleFont<&FontVec> {
        let f = if bold { self.ab_bold.as_ref() } else { self.ab_normal.as_ref() }.unwrap();
        let upem = f.units_per_em().unwrap_or(2048.0);
        let h = f.height_unscaled();
        let scale = if upem <= 0.0 || h <= 0.0 {
            PxScale::from(size_px)
        } else {
            PxScale::from(size_px * h / upem)
        };
        f.as_scaled(scale)
    }

    /// Pillow `getmetrics()[0]`：整数 ascender（像素）。
    pub fn ascent(&self, spec: &FontSpec) -> f32 {
        if let Some(ft) = &self.ft {
            return ((ft.asc_66_at(spec.size_px, spec.bold) + 32) >> 6) as f32;
        }
        self.ab_scaled(spec.size_px, spec.bold).ascent().round()
    }

    /// Pillow `getmetrics()[1]`：整数 descent（正数，像素）。
    pub fn descent(&self, spec: &FontSpec) -> f32 {
        if let Some(ft) = &self.ft {
            let d = (-ft.desc_66_at(spec.size_px, spec.bold)).max(0);
            return ((d + 32) >> 6) as f32;
        }
        self.ab_scaled(spec.size_px, spec.bold).descent().abs().round()
    }

    /// 排版宽度（逐字 hint 后的整数 advance 累加）。
    pub fn measure(&self, text: &str, spec: &FontSpec) -> f32 {
        if text.is_empty() {
            return 0.0;
        }
        if let Some(ft) = &self.ft {
            return ft.glyphs(text, spec.size_px, spec.bold).iter().map(|g| g.advance).sum::<i64>() as f32;
        }
        let scaled = self.ab_scaled(spec.size_px, spec.bold);
        text.chars().map(|c| scaled.h_advance(scaled.glyph_id(c)).round()).sum()
    }

    fn draw_at_baseline(&self, canvas: &mut Canvas, text: &str, x: f32, baseline: f32, spec: &FontSpec, color: Rgba) {
        if let Some(ft) = &self.ft {
            let glyphs = ft.glyphs(text, spec.size_px, spec.bold);
            let x0 = x.floor() as i64;
            let base = baseline.floor() as i64;
            let mut pen = 0i64;
            for g in &glyphs {
                if g.width > 0 && g.rows > 0 {
                    blend_glyph(canvas, &g.data, g.width, g.rows, x0 + pen + g.left, base - g.top, color);
                }
                pen += g.advance;
            }
            return;
        }
        let font = if spec.bold { self.ab_bold.as_ref() } else { self.ab_normal.as_ref() }.unwrap();
        let scaled = self.ab_scaled(spec.size_px, spec.bold);
        let mut pen = x;
        for ch in text.chars() {
            let gid = scaled.glyph_id(ch);
            let advance = scaled.h_advance(gid).round().max(0.0);
            let mut glyph = scaled.scaled_glyph(ch);
            glyph.position = ab_glyph::point(pen, baseline.floor());
            if let Some(og) = font.outline_glyph(glyph) {
                let bb = og.px_bounds();
                let (ox, oy) = (bb.min.x as i64, bb.min.y as i64);
                og.draw(|gx, gy, cov| {
                    blend_cover(canvas, ox + gx as i64, oy + gy as i64, cov, color);
                });
            }
            pen += advance;
        }
    }

    /// 以 Pillow `anchor="la"`（行顶 `y_top` + 左端 `x`）绘制一行文字。
    pub fn draw_line(
        &self,
        canvas: &mut Canvas,
        text: &str,
        x: f32,
        y_top: f32,
        spec: &FontSpec,
        color: Rgba,
    ) -> WinResult<()> {
        if text.is_empty() || color.a == 0 {
            return Ok(());
        }
        let baseline = y_top + self.ascent(spec);
        self.draw_at_baseline(canvas, text, x, baseline, spec, color);
        Ok(())
    }

    /// 墨迹包围盒：与原版 `_text_ink` 一致，以 `lm` 锚点为原点取所有非零覆盖率像素的外接框。
    pub fn ink_box(&self, text: &str, spec: &FontSpec) -> WinResult<InkBox> {
        if text.is_empty() {
            return Ok(InkBox::default());
        }
        if let Some(ft) = &self.ft {
            let glyphs = ft.glyphs(text, spec.size_px, spec.bold);
            let asc = ft.asc_66_at(spec.size_px, spec.bold);
            let desc = ft.desc_66_at(spec.size_px, spec.bold);
            let middle = ((asc + desc) / 2 + 32) >> 6;
            let (mut x0, mut y0, mut x1, mut y1) = (i64::MAX, i64::MAX, i64::MIN, i64::MIN);
            let mut pen = 0i64;
            for g in &glyphs {
                let ox = pen + g.left;
                let oy = (middle as i64) - g.top;
                for row in 0..g.rows {
                    let base = (row * g.width) as usize;
                    for col in 0..g.width {
                        if g.data[base + col as usize] > 0 {
                            let px = ox + col;
                            let py = oy + row;
                            x0 = x0.min(px);
                            x1 = x1.max(px + 1);
                            y0 = y0.min(py);
                            y1 = y1.max(py + 1);
                        }
                    }
                }
                pen += g.advance;
            }
            if x0 > x1 {
                return Ok(InkBox::default());
            }
            return Ok(InkBox { left: x0 as f32, top: y0 as f32, right: x1 as f32, bottom: y1 as f32 });
        }
        let pad = (spec.size_px.ceil() as u32).max(8) * 2;
        let w = (self.measure(text, spec).ceil() as u32 + pad * 2).max(64);
        let h = ((spec.size_px * 3.0) as u32 + 40).max(80);
        let ax = pad as f32;
        let ay = (h / 2) as f32;
        let mut c = Canvas::new(w, h);
        self.draw_anchor(&mut c, text, ax, ay, spec, Rgba::WHITE, TextAnchor::LeftMiddle)?;
        let (mut x0, mut y0, mut x1, mut y1) = (w as i32, h as i32, -1i32, -1i32);
        for yy in 0..h {
            for xx in 0..w {
                if c.pixel(xx, yy).a > 0 {
                    x0 = x0.min(xx as i32);
                    x1 = x1.max(xx as i32 + 1);
                    y0 = y0.min(yy as i32);
                    y1 = y1.max(yy as i32 + 1);
                }
            }
        }
        if x1 < x0 {
            return Ok(InkBox::default());
        }
        Ok(InkBox {
            left: (x0 as f32) - ax,
            top: (y0 as f32) - ay,
            right: (x1 as f32) - ax,
            bottom: (y1 as f32) - ay,
        })
    }

    /// 墨迹宽度（不含左右 bearing，原版 `_panel_ink_width`）。
    pub fn ink_width(&self, text: &str, spec: &FontSpec) -> f32 {
        self.ink_box(text, spec).map(|b| b.width()).unwrap_or(0.0)
    }

    /// 按锚点绘制单行文字（语义与原版 Pillow `anchor` 一致）。
    pub fn draw_anchor(
        &self,
        canvas: &mut Canvas,
        text: &str,
        x: f32,
        y: f32,
        spec: &FontSpec,
        color: Rgba,
        anchor: TextAnchor,
    ) -> WinResult<()> {
        if text.is_empty() || color.a == 0 {
            return Ok(());
        }
        if let Some(ft) = &self.ft {
            let glyphs = ft.glyphs(text, spec.size_px, spec.bold);
            let asc = ft.asc_66_at(spec.size_px, spec.bold);
            let desc = ft.desc_66_at(spec.size_px, spec.bold);
            let middle = ((asc + desc) / 2 + 32) >> 6;
            let total: i64 = glyphs.iter().map(|g| g.advance).sum();
            let top = glyphs.iter().filter(|g| g.width > 0).map(|g| g.top).max().unwrap_or(0);
            let (x0, baseline) = match anchor {
                TextAnchor::LeftMiddle => (x, y + middle as f32),
                TextAnchor::RightMiddle => (x - total as f32, y + middle as f32),
                TextAnchor::CenterMiddle => (x - (total / 2) as f32, y + middle as f32),
                TextAnchor::LeftTop => (x, y + top as f32),
            };
            self.draw_at_baseline(canvas, text, x0, baseline, spec, color);
            return Ok(());
        }
        let asc = self.ascent(spec).round();
        let desc = self.descent(spec).round();
        let middle_baseline = (y + (asc - desc) / 2.0).floor();
        let advance = self.measure(text, spec);
        match anchor {
            TextAnchor::LeftMiddle => self.draw_at_baseline(canvas, text, x, middle_baseline, spec, color),
            TextAnchor::RightMiddle => self.draw_at_baseline(canvas, text, x - advance, middle_baseline, spec, color),
            TextAnchor::CenterMiddle => self.draw_at_baseline(canvas, text, x - (advance / 2.0).floor(), middle_baseline, spec, color),
            TextAnchor::LeftTop => {
                let ib = self.ink_box(text, spec)?;
                self.draw_at_baseline(canvas, text, x, y - ib.top + middle_baseline, spec, color)
            }
        }
        Ok(())
    }

    /// 弹窗超采样宽度测量（emoji 段用 emoji 字体测宽，原版 `_text_width` 口径）。
    pub fn measure_mixed(&self, text: &str, spec: &FontSpec) -> f32 {
        if let Some(ft) = &self.ft {
            ft.layout_mixed_line(text, spec.size_px, spec.bold).adv_px as f32
        } else {
            self.measure(text, spec)
        }
    }

    /// 弹窗专用超采样单行绘制（原版 `_render_toast_text` / `_render_redpacket_text` 口径）：
    /// - 文字在 `ss` 倍画布上以 26.6 亚像素累加 pen 绘制，emoji 段用 `seguiemj.ttf` 灰度轮廓绘制（与 Pillow 单色 emoji 一致）；
    /// - 共享主字体基线（`la` 用 ascent，`CenterMiddle` 用中点，与原版 `_draw_text_mixed` 一致）；
    /// - 投影在 1x 画布按同锚点绘制后做高斯模糊（数学等价于原版 6x 投影模糊后降采样）；
    /// - 清晰层按**预乘 alpha** 做 Lanczos 降采样回 1x，避免透明黑像素拉暗边缘笔画。
    #[allow(clippy::too_many_arguments)]
    pub fn draw_line_ss(
        &self,
        canvas: &mut Canvas,
        text: &str,
        x: f32,
        y: f32,
        spec: &FontSpec,
        color: Rgba,
        anchor: SsAnchor,
        ss: u32,
        shadow: Option<SsShadow>,
    ) -> WinResult<()> {
        if text.is_empty() || color.a == 0 {
            return Ok(());
        }
        let ss = ss.clamp(1, 6);
        let Some(ft) = &self.ft else {
            if let Some(sh) = shadow {
                let sc = Rgba::new(10, 12, 30, sh.alpha);
                let yb = y + sh.dy;
                match anchor {
                    SsAnchor::LeftTop => self.draw_line(canvas, text, x, yb, spec, sc)?,
                    SsAnchor::RightTop => {
                        self.draw_line(canvas, text, x - self.measure(text, spec), yb, spec, sc)?
                    }
                    SsAnchor::LeftMiddle => self.draw_anchor(canvas, text, x, yb, spec, sc, TextAnchor::LeftMiddle)?,
                    SsAnchor::CenterMiddle => {
                        self.draw_anchor(canvas, text, x, yb, spec, sc, TextAnchor::CenterMiddle)?
                    }
                }
            }
            return match anchor {
                SsAnchor::LeftTop => self.draw_line(canvas, text, x, y, spec, color),
                SsAnchor::RightTop => {
                    self.draw_line(canvas, text, x - self.measure(text, spec), y, spec, color)
                }
                SsAnchor::LeftMiddle => {
                    self.draw_anchor(canvas, text, x, y, spec, color, TextAnchor::LeftMiddle)
                }
                SsAnchor::CenterMiddle => {
                    self.draw_anchor(canvas, text, x, y, spec, color, TextAnchor::CenterMiddle)
                }
            };
        };

        // 1) 1x 柔和投影（使用与原版相同的 1x 字号与基线规则）
        if let Some(sh) = shadow {
            let l1 = ft.layout_mixed_line(text, spec.size_px, spec.bold);
            let off1 = match anchor {
                SsAnchor::LeftTop | SsAnchor::RightTop => l1.asc_px,
                SsAnchor::LeftMiddle | SsAnchor::CenterMiddle => l1.mid_px,
            };
            let x_pen1 = match anchor {
                SsAnchor::LeftTop | SsAnchor::LeftMiddle => x.round() as i64,
                SsAnchor::RightTop => x.round() as i64 - l1.adv_px,
                SsAnchor::CenterMiddle => x.round() as i64 - l1.adv_px / 2,
            };
            let base1 = (y + sh.dy).round() as i64 + off1;
            let mut sc = Canvas::new(canvas.width, canvas.height);
            for (g, pen_x) in &l1.items {
                blend_glyph(
                    &mut sc,
                    &g.data,
                    g.width,
                    g.rows,
                    x_pen1 + pen_x + g.left,
                    base1 - g.top,
                    Rgba::new(10, 12, 30, sh.alpha),
                );
            }
            sc.blur(sh.sigma.max(0.1));
            canvas.alpha_composite(&sc);
        }

        // 2) ss 倍超采样清晰层
        let ssf = ss as f32;
        let layout = ft.layout_mixed_line(text, spec.size_px * ssf, spec.bold);
        let baseline_off_1x = match anchor {
            SsAnchor::LeftTop | SsAnchor::RightTop => layout.asc_px as f32 / ssf,
            SsAnchor::LeftMiddle | SsAnchor::CenterMiddle => layout.mid_px as f32 / ssf,
        };
        let baseline_1x = y + baseline_off_1x;
        let adv_1x = layout.adv_px as f32 / ssf;
        let x_pen_1x = match anchor {
            SsAnchor::LeftTop | SsAnchor::LeftMiddle => x,
            SsAnchor::RightTop => x - adv_1x,
            SsAnchor::CenterMiddle => x - adv_1x * 0.5,
        };

        let pad = 10i32;
        let oy = (baseline_1x - layout.asc_px as f32 / ssf).floor() as i32 - pad;
        let ox = x_pen_1x.floor() as i32 - pad;
        let bot_ref = (baseline_1x + layout.desc_px as f32 / ssf).max(y + baseline_off_1x + spec.size_px * 0.5);
        let sw_1x = ((x_pen_1x + adv_1x).ceil() as i32 - ox + pad).max(ss as i32 + 4);
        let sh_1x = (bot_ref.ceil() as i32 - oy + pad).max(spec.size_px as i32 + 2 * pad + 4);
        let (sw_ss, sh_ss) = ((sw_1x * ss as i32) as u32, (sh_1x * ss as i32) as u32);

        let pen_x0_ss = ((x_pen_1x - ox as f32) * ssf).round() as i64;
        let base_ss = ((baseline_1x - oy as f32) * ssf).round() as i64;
        let mut strip = Canvas::new(sw_ss, sh_ss);
        for (g, pen_x) in &layout.items {
            blend_glyph(
                &mut strip,
                &g.data,
                g.width,
                g.rows,
                pen_x0_ss + pen_x + g.left,
                base_ss - g.top,
                color,
            );
        }
        let down = downsample_lanczos_premul(&strip, ss);
        for yy in 0..down.height {
            let ty = oy + yy as i32;
            if ty < 0 || ty >= canvas.height as i32 {
                continue;
            }
            for xx in 0..down.width {
                let tx = ox + xx as i32;
                if tx < 0 || tx >= canvas.width as i32 {
                    continue;
                }
                let c = down.pixel(xx, yy);
                if c.a > 0 {
                    if let Some(dst) = canvas.index(tx as u32, ty as u32) {
                        canvas.blend_pixel(dst, c);
                    }
                }
            }
        }
        Ok(())
    }
}

#[derive(Clone, Copy, Debug)]
pub enum SsAnchor {
    LeftTop,
    RightTop,
    LeftMiddle,
    CenterMiddle,
}

#[derive(Clone, Copy, Debug)]
pub struct SsShadow {
    /// 1x 像素垂直偏移（原版普通/红包弹窗均为 2px）
    pub dy: f32,
    /// 1x 高斯模糊标准差（普通/提醒弹窗 5.0，红包弹窗 4.0）
    pub sigma: f32,
    pub alpha: u8,
}

fn lanczos3(x: f32) -> f32 {
    let ax = x.abs();
    if ax < 1e-6 {
        return 1.0;
    }
    if ax >= 3.0 {
        return 0.0;
    }
    let px = std::f32::consts::PI * x;
    3.0 * px.sin() * (px / 3.0).sin() / (px * px)
}

fn lanczos_taps(src_len: usize, out_len: usize, factor: u32) -> Vec<Vec<(usize, f32)>> {
    let factor_f = factor as f32;
    let support = 3.0 * factor_f;
    let last = src_len.saturating_sub(1) as i32;
    (0..out_len)
        .map(|x| {
            let center = (x as f32 + 0.5) * factor_f - 0.5;
            let lo = (center - support).floor().max(0.0) as i32;
            let hi = (center + support).ceil().min(last as f32) as i32;
            let mut raw: Vec<(usize, f32)> = Vec::new();
            let mut wsum = 0.0f32;
            for i in lo..=hi {
                let w = lanczos3((i as f32 - center) / factor_f);
                if w.abs() > 1e-7 {
                    raw.push((i as usize, w));
                    wsum += w;
                }
            }
            if wsum.abs() > 1e-6 {
                for (_, w) in &mut raw {
                    *w /= wsum;
                }
            }
            raw
        })
        .collect()
}

/// 预乘 alpha Lanczos 整数倍下采样：先把 RGB 乘 alpha 重采样，再除回 alpha，避免黑边。
fn downsample_lanczos_premul(src: &Canvas, factor: u32) -> Canvas {
    if factor <= 1 {
        return Canvas {
            width: src.width,
            height: src.height,
            data: src.data.clone(),
        };
    }
    let f = factor as usize;
    let (sw, sh) = (src.width as usize, src.height as usize);
    let (dw, dh) = ((sw / f).max(1), (sh / f).max(1));
    let mut row_has_alpha = vec![false; sh];
    for y in 0..sh {
        let base = y * sw * 4 + 3;
        for x in 0..sw {
            if src.data[base + x * 4] != 0 {
                row_has_alpha[y] = true;
                break;
            }
        }
    }
    let taps_x = lanczos_taps(sw, dw, factor);
    let taps_y = lanczos_taps(sh, dh, factor);
    let mut tmp = vec![[0.0f32; 4]; dw * sh];
    // 只为含非零 alpha 的行构建预乘缓冲（单行复用），全透明行的水平卷积结果恒为 0（tmp 已预置 0）
    let mut pm_row = vec![[0.0f32; 4]; sw];
    for y in 0..sh {
        if !row_has_alpha[y] {
            continue;
        }
        let row = y * sw;
        let trow = y * dw;
        for x in 0..sw {
            let c = &src.data[(row + x) * 4..(row + x) * 4 + 4];
            let a = c[3] as f32 / 255.0;
            pm_row[x] = [c[0] as f32 * a, c[1] as f32 * a, c[2] as f32 * a, c[3] as f32];
        }
        for (x, taps) in taps_x.iter().enumerate() {
            let mut acc = [0.0f32; 4];
            for &(si, w) in taps {
                let v = pm_row[si];
                if v[3] == 0.0 {
                    continue;
                }
                for k in 0..4 {
                    acc[k] += v[k] * w;
                }
            }
            tmp[trow + x] = acc;
        }
    }
    let mut out = Canvas::new(dw as u32, dh as u32);
    for (y, taps) in taps_y.iter().enumerate() {
        for x in 0..dw {
            let mut acc = [0.0f32; 4];
            for &(si, w) in taps {
                let v = tmp[si * dw + x];
                if v[3] == 0.0 {
                    continue;
                }
                for k in 0..4 {
                    acc[k] += v[k] * w;
                }
            }
            let a = acc[3].clamp(0.0, 255.0);
            let idx = (y * dw + x) * 4;
            if a < 0.5 {
                out.data[idx..idx + 4].fill(0);
            } else {
                let unprem = |v: f32| (v * 255.0 / a).clamp(0.0, 255.0).round() as u8;
                out.data[idx..idx + 4].copy_from_slice(&[
                    unprem(acc[0]),
                    unprem(acc[1]),
                    unprem(acc[2]),
                    a.round() as u8,
                ]);
            }
        }
    }
    out
}

/// 标准 src-over 混色贴灰度位图（与 `ab_glyph` 分支的 `blend_cover` 同口径）。
/// 注意不能用“只写 alpha 更大的像素”的 mask-max 口径：画在不透明按钮/胶囊底上时会把抗锯齿笔画整批丢掉。
fn blend_glyph(canvas: &mut Canvas, data: &[u8], width: i64, rows: i64, ox: i64, oy: i64, ink: Rgba) {
    for row in 0..rows {
        let y = oy + row;
        if y < 0 || y >= canvas.height as i64 {
            continue;
        }
        for col in 0..width {
            let x = ox + col;
            if x < 0 || x >= canvas.width as i64 {
                continue;
            }
            let cov = data[(row * width + col) as usize];
            if cov > 0 {
                blend_cover(canvas, x, y, cov as f32 / 255.0, ink);
            }
        }
    }
}

fn blend_cover(canvas: &mut Canvas, x: i64, y: i64, cov: f32, ink: Rgba) {
    if cov <= 0.0 || x < 0 || y < 0 {
        return;
    }
    let (w, h) = (canvas.width as i64, canvas.height as i64);
    if x >= w || y >= h {
        return;
    }
    let a = (cov.clamp(0.0, 1.0) * ink.a as f32).round().clamp(0.0, 255.0) as u8;
    if a == 0 {
        return;
    }
    if let Some(idx) = canvas.index(x as u32, y as u32) {
        canvas.blend_pixel(idx, Rgba::new(ink.r, ink.g, ink.b, a));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn text_draws_on_opaque_background() {
        let tr = TextRenderer::new().unwrap();
        let mut c = Canvas::new(160, 60);
        for y in 0..60 {
            for x in 0..160 {
                c.set_pixel(x, y, Rgba::new(232, 168, 92, 255));
            }
        }
        let spec = FontSpec::yahei(18.0, true);
        tr.draw_anchor(&mut c, "12", 80.0, 30.0, &spec, Rgba::new(255, 255, 255, 255), TextAnchor::CenterMiddle).unwrap();
        let mut bright = 0u32;
        for y in 0..60 {
            for x in 0..160 {
                let p = c.pixel(x, y);
                if p.r > 248 && p.g > 248 && p.b > 248 && p.a == 255 {
                    bright += 1;
                }
            }
        }
        assert!(bright > 30, "白字在橙色不透明底上应清晰可见，亮像素数={bright}");
    }

    #[test]
    fn font_spec_defaults() {
        let a = FontSpec::yahei(18.0, true);
        assert_eq!(a.family, DEFAULT_FONT_FAMILY);
        assert!(a.bold);
    }

    #[test]
    fn text_renderer_uses_freetype_and_plausible_ascent() {
        let Ok(tr) = TextRenderer::new() else {
            panic!("雅黑文字引擎初始化失败");
        };
        assert!(tr.uses_freetype(), "本机应走 FreeType 主路径，实际：{}", tr.backend_description());
        let spec = FontSpec::yahei(16.0, true);
        let a = tr.ascent(&spec);
        assert!(a > spec.size_px * 0.5 && a < spec.size_px * 1.4, "ascent={a} 异常");
    }

    #[test]
    fn ink_box_matches_pillow_lm_reference() {
        let Ok(tr) = TextRenderer::new() else { return };
        // Pillow 12.3.0 同机实测：size=19 '微信' anchor='lm' bbox = (0, -8, 38, 10)
        let spec = FontSpec::yahei(19.0, false);
        let b = tr.ink_box("微信", &spec).unwrap();
        assert!((b.left - 0.0).abs() <= 1.0, "left={}", b.left);
        assert!((b.top - (-8.0)).abs() <= 1.0, "top={}", b.top);
        assert!((b.right - 38.0).abs() <= 1.0, "right={}", b.right);
        assert!((b.bottom - 10.0).abs() <= 1.0, "bottom={}", b.bottom);
    }

    #[test]
    fn left_top_anchor_places_ink_at_requested_top() {
        let Ok(tr) = TextRenderer::new() else { return };
        let spec = FontSpec::yahei(18.0, false);
        let mut c = Canvas::new(120, 80);
        tr.draw_anchor(&mut c, "*", 10.0, 30.0, &spec, Rgba::WHITE, TextAnchor::LeftTop).unwrap();
        let mut min_y = 80u32;
        for y in 0..80u32 {
            for x in 0..120u32 {
                if c.pixel(x, y).a > 0 {
                    min_y = min_y.min(y);
                }
            }
        }
        assert!(min_y.abs_diff(30) <= 1, "LeftTop 墨迹顶 {min_y} 应贴近请求 y=30");
    }

    #[test]
    fn draw_line_marks_pixels_near_requested_row() {
        let Ok(tr) = TextRenderer::new() else { return };
        let mut canvas = Canvas::new(80, 40);
        let spec = FontSpec::yahei(16.0, true);
        tr.draw_line(&mut canvas, "AB", 2.0, 10.0, &spec, Rgba::WHITE).unwrap();
        let mut hit_rows = Vec::new();
        for y in 0..40u32 {
            if (0..80u32).any(|x| canvas.pixel(x, y).a > 0) {
                hit_rows.push(y);
            }
        }
        assert!(!hit_rows.is_empty(), "未画出任何像素");
        let top = *hit_rows.first().unwrap();
        let bottom = *hit_rows.last().unwrap();
        assert!((8..=16).contains(&top), "行顶偏移异常 top={top}");
        assert!(bottom <= 32, "行底溢出 bottom={bottom}");
    }
}
