//! 非阻塞自绘通用选择卡（对齐 `_UpdateDialog`）与下载进度窗（对齐 `_UpdateProgressDialog`）。
//! 所有窗口都运行在主 UI 消息泵上，不创建嵌套消息循环；回调经 `mpsc::Sender<UiCmd>` 投递给主循环执行。

use std::sync::mpsc::Sender;
use std::time::{Duration, Instant};
use wc_render::geom::RoundedRect;
use wc_render::paint::{fill_shape, stroke_shape, Fill};
use wc_render::text::TextRenderer;
use wc_render::{Canvas, Rgba};

use crate::draw::{
    draw_lm, draw_mm, draw_rm, fit_text, font_pt, segment, text_width,
};
use crate::settings::{self, ThemeTokens};
use crate::sys::{
    LayeredSurface, WinEvent, WM_KEYDOWN, WM_LBUTTONDOWN, WM_LBUTTONUP, WM_MOUSEMOVE,
};
use crate::{sys, toast, update};

pub const GLASS_PAD: f32 = 26.0;

/// 主循环可处理的高层 UI 指令（解耦卡片回调与面板/后台状态）。
#[derive(Debug, Clone)]
pub enum UiCmd {
    HidePanel,
    QuitAll,
    ApplyColor { rgb: (u8, u8, u8), alpha: u8 },
    ResetColor,
    StartUpdate { urls: Vec<String>, sha: String, size: u64, ver: String },
    InstallNow { path: std::path::PathBuf },
    ColorTestPopup { rgb: (u8, u8, u8), alpha: u8 },
}

#[link(name = "user32")]
extern "system" {
    #[link_name = "GetCursorPos"]
    fn get_cursor_pos(pt: *mut Point32) -> i32;
}
#[repr(C)]
struct Point32 {
    x: i32,
    y: i32,
}
pub fn cursor_screen() -> (i32, i32) {
    unsafe {
        let mut p = Point32 { x: 0, y: 0 };
        get_cursor_pos(&mut p);
        (p.x, p.y)
    }
}

pub fn ev_xy(lparam: isize) -> (i32, i32) {
    ((lparam & 0xffff) as i16 as i32, ((lparam >> 16) & 0xffff) as i16 as i32)
}
fn in_rect(r: (f32, f32, f32, f32), x: f32, y: f32) -> bool {
    x >= r.0 && x <= r.2 && y >= r.1 && y <= r.3
}

pub fn dlg_close_size(wl: f32, hl: f32) -> f32 {
    (wl * 0.070).min(hl * 0.170).round().clamp(22.0, 32.0)
}

pub fn draw_close_btn(canvas: &mut Canvas, cx: f32, cy: f32, d: f32, hot: bool, tk: &ThemeTokens) {
    let r = (d / 2.0).max(6.0);
    let fill = if hot { Rgba::new(224, 88, 43, 46) } else { tk.close_fill };
    let line = if hot { Rgba::new(224, 88, 43, 199) } else { tk.close_line };
    let ink = if hot { Rgba::new(224, 88, 43, 255) } else { tk.close_ink };
    draw_rr(canvas, cx - r, cy - r, r * 2.0, r * 2.0, r, Some(fill), Some(line), 1.0);
    let g = (d / 32.0 * 6.2).max(2.0);
    let lw = (d / 32.0 * 1.5).max(1.0);
    segment(canvas, cx - g, cy - g, cx + g, cy + g, lw, ink);
    segment(canvas, cx + g, cy - g, cx - g, cy + g, lw, ink);
}

pub fn draw_rr(canvas: &mut Canvas, x: f32, y: f32, w: f32, h: f32, r: f32, fill: Option<Rgba>, outline: Option<Rgba>, lw: f32) {
    let rr = RoundedRect::new(x, y, x + w.max(1.0), y + h.max(1.0), r.max(0.5));
    if let Some(c) = fill {
        fill_shape(canvas, &rr, &Fill::Solid(c));
    }
    if let Some(c) = outline {
        stroke_shape(canvas, &rr, lw.max(1.0), c);
    }
}

/// 按压弹簧：与原版 `_PressSpring` 同源参数（按下目标 0.96，松开回 1.0）。
pub struct PressSpring {
    items: std::collections::HashMap<String, (f32, f32, f32)>,
    last_t: Option<Instant>,
}

const PRESS_SW_TARGET: f32 = 0.96;
const PRESS_K: f32 = 2400.0;
const PRESS_ZETA: f32 = 0.65;
const PRESS_SETTLE_TOL: f32 = 0.0025;
const PRESS_SETTLE_VEL: f32 = 0.05;

impl PressSpring {
    pub fn new() -> Self {
        Self { items: std::collections::HashMap::new(), last_t: None }
    }
    pub fn clear(&mut self) {
        self.items.clear();
        self.last_t = None;
    }
    pub fn down(&mut self, key: &str) {
        self.items.entry(key.to_string()).or_insert((1.0, 0.0, 1.0)).2 = PRESS_SW_TARGET;
        if self.last_t.is_none() { self.last_t = Some(Instant::now()); }
    }
    pub fn up(&mut self, key: &str) {
        if let Some(it) = self.items.get_mut(key) { it.2 = 1.0; }
        if self.last_t.is_none() { self.last_t = Some(Instant::now()); }
    }
    pub fn up_all(&mut self) {
        for it in self.items.values_mut() { it.2 = 1.0; }
        if !self.items.is_empty() && self.last_t.is_none() { self.last_t = Some(Instant::now()); }
    }
    pub fn scale(&self, key: &str) -> f32 {
        self.items.get(key).map(|it| it.0).unwrap_or(1.0)
    }
    pub fn active(&self) -> bool {
        self.items.values().any(|it| (it.0 - it.2).abs() > PRESS_SETTLE_TOL || it.1.abs() > PRESS_SETTLE_VEL)
    }
    /// 每 8ms 按真实 dt 积分（半隐式欧拉、8 子步），返回是否有画面变化。
    pub fn step(&mut self, now: Instant) -> bool {
        if self.items.is_empty() { self.last_t = None; return false; }
        let Some(prev) = self.last_t else { self.last_t = Some(now); return false; };
        if now.duration_since(prev).as_millis() < 8 { return false; }
        let dt = now.duration_since(prev).as_secs_f32().clamp(0.002, 0.050);
        self.last_t = Some(now);
        let c = 2.0 * PRESS_ZETA * PRESS_K.sqrt();
        let sub = 8u32;
        let h = (dt / sub as f32).max(1e-4);
        for it in self.items.values_mut() {
            if (it.0 - it.2).abs() <= PRESS_SETTLE_TOL && it.1.abs() <= PRESS_SETTLE_VEL {
                it.0 = it.2;
                it.1 = 0.0;
                continue;
            }
            for _ in 0..sub {
                it.1 += (-PRESS_K * (it.0 - it.2) - c * it.1) * h;
                it.0 += it.1 * h;
            }
        }
        if !self.active() {
            self.items.clear();
            self.last_t = None;
        }
        true
    }
}

/// 对齐原版 `_press_img`：把矩形区域围绕中心缩放后贴回（区域外沿底色补平）。
pub fn press_img_patch(canvas: &mut Canvas, items: &[(f32, f32, f32, f32, f32)]) {
    let (cw, ch) = (canvas.width as i32, canvas.height as i32);
    for &(x0, y0, x1, y1, sc) in items {
        if (sc - 1.0).abs() < 0.002 { continue; }
        let bx0 = ((x0 as i32) - 2).max(0);
        let by0 = ((y0 as i32) - 2).max(0);
        let bx1 = ((x1 as i32) + 2).min(cw);
        let by1 = ((y1 as i32) + 2).min(ch);
        if bx1 - bx0 < 4 || by1 - by0 < 4 { continue; }
        let bw = bx1 - bx0;
        let bh = by1 - by0;
        let sx0 = (bx0 - 3).max(0);
        let sy0 = (by0 - 3).max(0);
        let bg_px = {
            let i = (sy0 as u32 * canvas.width + sx0 as u32) as usize * 4;
            [canvas.data[i], canvas.data[i + 1], canvas.data[i + 2], canvas.data[i + 3]]
        };
        let mut crop = Canvas::new(bw as u32, bh as u32);
        for yy in 0..bh {
            let src = ((by0 + yy) as u32 * canvas.width + bx0 as u32) as usize * 4;
            let dst = (yy as u32 * crop.width) as usize * 4;
            crop.data[dst..dst + (bw as usize) * 4].copy_from_slice(&canvas.data[src..src + (bw as usize) * 4]);
        }
        let nw = ((bw as f32 * sc).round() as i32).max(1);
        let nh = ((bh as f32 * sc).round() as i32).max(1);
        // 区域补平
        for yy in by0..by1 {
            for xx in bx0..bx1 {
                let i = (yy as u32 * canvas.width + xx as u32) as usize * 4;
                canvas.data[i..i + 4].copy_from_slice(&bg_px);
            }
        }
        let ox = ((bx0 + bx1 - nw) as f32 / 2.0).round() as i32;
        let oy = ((by0 + by1 - nh) as f32 / 2.0).round() as i32;
        for yy in 0..nh {
            let ty = oy + yy;
            if ty < 0 || ty >= ch { continue; }
            let fy = ((yy as f32 + 0.5) * bh as f32 / nh as f32 - 0.5).clamp(0.0, (bh - 1) as f32);
            let y_a = fy.floor() as i32;
            let y_b = (y_a + 1).min(bh - 1);
            let wy = fy - y_a as f32;
            for xx in 0..nw {
                let tx = ox + xx;
                if tx < 0 || tx >= cw { continue; }
                let fx = ((xx as f32 + 0.5) * bw as f32 / nw as f32 - 0.5).clamp(0.0, (bw - 1) as f32);
                let x_a = fx.floor() as i32;
                let x_b = (x_a + 1).min(bw - 1);
                let wx = fx - x_a as f32;
                let pa = ((y_a * bw + x_a) as usize) * 4;
                let pb = ((y_a * bw + x_b) as usize) * 4;
                let pc = ((y_b * bw + x_a) as usize) * 4;
                let pd = ((y_b * bw + x_b) as usize) * 4;
                let dst = (ty as u32 * canvas.width + tx as u32) as usize * 4;
                for k in 0..4 {
                    let top = crop.data[pa + k] as f32 * (1.0 - wx) + crop.data[pb + k] as f32 * wx;
                    let bot = crop.data[pc + k] as f32 * (1.0 - wx) + crop.data[pd + k] as f32 * wx;
                    canvas.data[dst + k] = (top * (1.0 - wy) + bot * wy).round().clamp(0.0, 255.0) as u8;
                }
            }
        }
    }
}

pub enum DialogAction {
    None,
    Url(String),
    Call(Box<dyn FnOnce()>),
}

impl DialogAction {
    pub fn none() -> Self { DialogAction::None }
    pub fn url(u: &str) -> Self { DialogAction::Url(u.to_string()) }
    pub fn call<F: FnOnce() + 'static>(f: F) -> Self { DialogAction::Call(Box::new(f)) }
    pub fn ui(tx: &Sender<UiCmd>, cmd: UiCmd) -> Self {
        let tx = tx.clone();
        DialogAction::Call(Box::new(move || { let _ = tx.send(cmd); }))
    }
    pub fn run(self) {
        match self {
            DialogAction::None => {}
            DialogAction::Url(u) if !u.is_empty() => { update::open_url(&u); }
            DialogAction::Url(_) => {}
            DialogAction::Call(f) => f(),
        }
    }
}

pub struct DialogButton {
    pub label: String,
    pub action: DialogAction,
    pub primary: bool,
}

impl DialogButton {
    pub fn new(label: &str, action: DialogAction, primary: bool) -> Self {
        Self { label: label.to_string(), action, primary }
    }
    pub fn noop(label: &str, primary: bool) -> Self { Self::new(label, DialogAction::None, primary) }
    pub fn url(label: &str, url: &str, primary: bool) -> Self { Self::new(label, DialogAction::url(url), primary) }
    pub fn ui(label: &str, primary: bool, tx: &Sender<UiCmd>, cmd: UiCmd) -> Self {
        Self::new(label, DialogAction::ui(tx, cmd), primary)
    }
}

pub struct ChoiceOpts {
    pub title: String,
    pub line1: String,
    pub line2: String,
    pub buttons: Vec<DialogButton>,
    pub life_ms: u64,
    pub note: Option<String>,
    pub sign: String,
    pub swatches: Vec<(String, DialogAction)>,
    pub close_btn: bool,
    pub click_close: bool,
}

impl ChoiceOpts {
    pub fn new(title: &str, line1: &str, line2: &str) -> Self {
        Self {
            title: title.into(),
            line1: line1.into(),
            line2: line2.into(),
            buttons: Vec::new(),
            life_ms: 25000,
            note: None,
            sign: String::new(),
            swatches: Vec::new(),
            close_btn: true,
            click_close: false,
        }
    }
    pub fn life(mut self, ms: u64) -> Self { self.life_ms = ms; self }
    pub fn close_btn(mut self, b: bool) -> Self { self.close_btn = b; self }
    pub fn click_close(mut self, b: bool) -> Self { self.click_close = b; self }
    pub fn with_buttons(mut self, b: Vec<DialogButton>) -> Self { self.buttons = b; self }
    pub fn with_note(mut self, note: &str, sign: &str) -> Self {
        self.note = Some(note.to_string());
        self.sign = sign.to_string();
        self
    }
}

struct BtnDraw {
    hit_idx: usize,
    rect: (f32, f32, f32, f32),
    label: String,
    primary: bool,
}

pub struct ChoiceCard {
    pub surf: LayeredSurface,
    bg: Canvas,
    title: String,
    line1: String,
    line2: String,
    note: Option<String>,
    sign: String,
    swatch_hex: Vec<String>,
    hit_rects: Vec<(f32, f32, f32, f32)>,
    actions: Vec<Option<DialogAction>>,
    btn_draw: Vec<BtnDraw>,
    has_close: bool,
    click_close: bool,
    close_hit: (f32, f32, f32, f32),
    close_cx: f32,
    close_cy: f32,
    close_d: f32,
    created: Instant,
    life: Duration,
    close_hot: bool,
    last_hover: Instant,
    drag: Option<(i32, i32, i32, i32, bool)>,
    press_spring: PressSpring,
    pending: Option<(Instant, usize)>,
    tr: TextRenderer,
    s: f32,
    dirty: bool,
}

impl ChoiceCard {
    pub fn new(opts: ChoiceOpts) -> Option<Self> {
        let s = settings::panel_scale();
        let wl: f32 = 428.0;
        let hl: f32 = if !opts.swatches.is_empty() {
            let rows = (opts.swatches.len() + 3) / 4;
            (160 + rows * 62) as f32
        } else if opts.note.is_some() {
            206.0
        } else {
            186.0
        };
        let wp = (wl * s).round().max(1.0) as i32;
        let hp = (hl * s).round().max(1.0) as i32;
        let pad = (GLASS_PAD * s) as i32;
        let cw = (wp + 2 * pad).max(1) as u32;
        let ch = (hp + 2 * pad).max(1) as u32;

        let tk = settings::current_theme();
        let (full_bg, _) = toast::render_solid_bg(wp, hp, s, tk.panel, 255);

        let d_log = dlg_close_size(wl, hl);
        let d_px = (d_log * s).round().max(1.0);
        let ccx = ((wl - 26.0 - d_log / 2.0) * s).round() + pad as f32;
        let ccy = (42.0 * s).round() + pad as f32;
        let close_hit = (ccx - d_px / 2.0, ccy - d_px / 2.0, ccx + d_px / 2.0, ccy + d_px / 2.0);

        let mut hit_rects = Vec::new();
        let mut actions: Vec<Option<DialogAction>> = Vec::new();
        let mut swatch_hex = Vec::new();
        if !opts.swatches.is_empty() {
            let sz = (44.0 * s).round();
            let gx = (14.0 * s).round();
            let tot = 4.0 * sz + 3.0 * gx;
            let sx = (wp as f32 - tot) / 2.0 + pad as f32;
            let sy = (112.0 * s).round() + pad as f32;
            let rsz = (62.0 * s).round();
            for (i, (hx, act)) in opts.swatches.into_iter().enumerate() {
                let r_i = i / 4;
                let c_i = i % 4;
                let bx0 = sx + c_i as f32 * (sz + gx);
                let by0 = sy + r_i as f32 * rsz;
                swatch_hex.push(hx);
                hit_rects.push((bx0, by0, bx0 + sz, by0 + sz));
                actions.push(Some(act));
            }
        }

        let mut order: Vec<usize> = (0..opts.buttons.len()).collect();
        order.sort_by_key(|&i| if opts.buttons[i].primary { 1u8 } else { 0u8 });
        order.reverse(); // 主操作最先从右缘放置
        let mut right_x = wp as f32 + pad as f32 - (26.0 * s).round();
        let by0 = hp as f32 + pad as f32 - (20.0 * s).round() - (36.0 * s).round();
        let bh = (36.0 * s).round();
        let tr = TextRenderer::new().ok()?;
        let f_btn = font_pt(11.0, s, false);
        let mut btn_draw = Vec::new();
        let mut btn_slots: Vec<Option<DialogButton>> = opts.buttons.into_iter().map(Some).collect();
        for bi in order {
            let Some(btn) = btn_slots[bi].take() else { continue };
            let bw = ((64.0 * s).round()).max(text_width(&tr, &btn.label, &f_btn) + 2.0 * (18.0 * s).round());
            let x0 = right_x - bw;
            let r = (x0, by0, x0 + bw, by0 + bh);
            let hit_idx = hit_rects.len();
            hit_rects.push(r);
            actions.push(Some(btn.action));
            btn_draw.push(BtnDraw { hit_idx, rect: r, label: btn.label, primary: btn.primary });
            right_x = x0 - (10.0 * s).round();
        }

        let (sw, sh) = crate::draw::screen_size();
        let gx = ((sw as f32 - cw as f32) / 2.0).max(0.0) as i32;
        let gy = ((sh as f32 - ch as f32) * 0.34).max(0.0) as i32;
        let mut surf = LayeredSurface::new(gx, gy, cw as i32, ch as i32, true, true, "WeChatNotifierDialog")?;
        surf.grab_focus();

        let mut card = Self {
            surf,
            bg: full_bg,
            title: opts.title,
            line1: opts.line1,
            line2: opts.line2,
            note: opts.note,
            sign: opts.sign,
            swatch_hex,
            hit_rects,
            actions,
            btn_draw,
            has_close: opts.close_btn,
            click_close: opts.click_close,
            close_hit,
            close_cx: ccx,
            close_cy: ccy,
            close_d: d_px,
            created: Instant::now(),
            life: Duration::from_millis(opts.life_ms.max(500)),
            close_hot: false,
            last_hover: Instant::now(),
            drag: None,
            press_spring: PressSpring::new(),
            pending: None,
            tr,
            s,
            dirty: true,
        };
        card.repaint();
        Some(card)
    }

    pub fn close(&mut self) {
        self.surf.close();
    }
    pub fn is_open(&self) -> bool {
        self.surf.is_alive()
    }

    pub fn handle_event(&mut self, e: &WinEvent) {
        if e.hwnd != self.surf.hwnd {
            return;
        }
        match e.msg {
            WM_LBUTTONDOWN => {
                let (x, y) = ev_xy(e.lparam);
                let (fx, fy) = (x as f32, y as f32);
                if self.has_close && in_rect(self.close_hit, fx, fy) {
                    self.close();
                    return;
                }
                for (idx, r) in self.hit_rects.iter().enumerate() {
                    if in_rect(*r, fx, fy) {
                        self.press_spring.down(&format!("btn{idx}"));
                        self.pending = Some((Instant::now() + Duration::from_millis(40), idx));
                        self.dirty = true;
                        return;
                    }
                }
                // Python L7213：非按钮区按下整窗给一次按压反馈（"win" 弹簧）。
                self.press_spring.down("win");
                let (cx, cy) = cursor_screen();
                self.drag = Some((cx, cy, self.surf.x, self.surf.y, false));
                self.dirty = true;
            }
            WM_MOUSEMOVE => {
                if let Some((cx0, cy0, ox, oy, moved)) = self.drag {
                    let (cx, cy) = cursor_screen();
                    let dx = cx - cx0;
                    let dy = cy - cy0;
                    if !moved && dx.abs() + dy.abs() < 3 {
                        return;
                    }
                    self.drag = Some((cx0, cy0, ox, oy, true));
                    self.surf.move_to(ox + dx, oy + dy);
                }
            }
            WM_LBUTTONUP => {
                self.press_spring.up_all();
                let on_blank_drag = self.drag.take();
                self.dirty = true;
                if let Some((_, _, _, _, moved)) = on_blank_drag {
                    if self.click_close && !moved {
                        self.close();
                    }
                }
            }
            WM_KEYDOWN => {
                if e.wparam == sys::VK_ESCAPE {
                    self.close();
                }
            }
            _ => {}
        }
    }

    /// 返回 (是否仍打开, 本帧触发的动作列表)
    pub fn tick(&mut self, now: Instant) -> (bool, Vec<DialogAction>) {
        if !self.surf.is_alive() {
            return (false, Vec::new());
        }
        if now.duration_since(self.created) >= self.life {
            self.close();
            return (false, Vec::new());
        }
        // 60ms 悬停巡检
        if now.duration_since(self.last_hover) >= Duration::from_millis(60) {
            self.last_hover = now;
            if let Some((lx, ly)) = self.surf.cursor_rel() {
                let hot = self.has_close && in_rect(self.close_hit, lx as f32, ly as f32);
                if hot != self.close_hot {
                    self.close_hot = hot;
                    self.dirty = true;
                }
            }
        }
        if self.press_spring.step(now) {
            self.dirty = true;
        }
        let mut fired = Vec::new();
        if let Some((due, idx)) = self.pending {
            if now >= due {
                self.pending = None;
                self.press_spring.clear();
                let act = self.actions.get_mut(idx).and_then(Option::take);
                // Python L7207：after(SW_PRESS_MS) → (self.close(), _go())，任何按钮点击都先关卡片再落动作。
                self.close();
                if let Some(a) = act {
                    fired.push(a);
                }
                return (false, fired);
            }
        }
        if self.dirty {
            self.repaint();
        }
        (true, fired)
    }

    fn repaint(&mut self) {
        let tk = settings::current_theme();
        let s = self.s;
        let p = (GLASS_PAD * s).round() as f32;
        let wp = (self.bg.width as i32 - 2 * p as i32).max(1) as f32;
        let m = p + (26.0 * s).round();
        let mx = wp + p - (26.0 * s).round();
        let mut img = self.bg.clone();

        let f_title = font_pt(12.5, s, true);
        let f_body = font_pt(11.0, s, false);
        let f_small = font_pt(10.0, s, false);
        let f_btn = font_pt(11.0, s, false);
        let d_log = self.close_d / s;
        let mx_title = if self.has_close { mx - (d_log + 10.0) * s } else { mx };

        let s_title = fit_text(&self.tr, &self.title, true, 12.5, s, mx_title - m).0;
        draw_lm(&mut img, &self.tr, &s_title, m, p + 42.0 * s, &f_title, tk.ink);
        let s_l1 = fit_text(&self.tr, &self.line1, false, 11.0, s, mx - m).0;
        draw_lm(&mut img, &self.tr, &s_l1, m, p + 79.0 * s, &f_body, tk.ink2);
        if !self.line2.is_empty() {
            let s_l2 = fit_text(&self.tr, &self.line2, false, 10.0, s, mx - m).0;
            draw_lm(&mut img, &self.tr, &s_l2, m, p + 105.0 * s, &f_small, tk.ink3);
        }
        if let Some(note) = &self.note {
            let lab = "更新摘要：";
            draw_lm(&mut img, &self.tr, lab, m, p + 105.0 * s, &f_small, tk.ink3);
            let lw = text_width(&self.tr, lab, &f_small);
            let avail = (mx - m - lw - 4.0 * s - (80.0 * s).min(mx - m)).max(40.0 * s);
            let s_note = fit_text(&self.tr, note, false, 10.0, s, avail).0;
            draw_lm(&mut img, &self.tr, &s_note, m + lw + 4.0 * s, p + 105.0 * s, &f_small, tk.ink3);
            if !self.sign.is_empty() {
                draw_rm(&mut img, &self.tr, &self.sign, mx, p + 132.0 * s, &f_small, tk.ink3);
            }
        }

        // 预设色块
        if !self.swatch_hex.is_empty() {
            let mut sw_idx = 0;
            for r in self.hit_rects.iter() {
                if sw_idx >= self.swatch_hex.len() {
                    break;
                }
                // 只画落在色块区（y < p+210s）的色块
                if r.1 >= p + 100.0 * s && r.3 <= p + 360.0 * s && (r.2 - r.0 - 44.0 * s).abs() < 2.0 {
                    if let Some((rr, gg, bb)) = crate::draw::hex_to_rgb(&self.swatch_hex[sw_idx]) {
                        draw_rr(&mut img, r.0, r.1, r.2 - r.0, r.3 - r.1, 10.0 * s,
                            Some(Rgba::new(rr, gg, bb, 255)), Some(Rgba::new(255, 255, 255, 46)), 1.0);
                    }
                    sw_idx += 1;
                }
            }
        }

        for b in &self.btn_draw {
            let r = b.rect;
            if b.primary {
                draw_rr(&mut img, r.0, r.1, r.2 - r.0, r.3 - r.1, 10.0 * s, Some(tk.acc), None, 1.0);
                draw_mm(&mut img, &self.tr, &b.label, (r.0 + r.2) / 2.0, (r.1 + r.3) / 2.0, &f_btn, Rgba::new(250, 247, 241, 255));
            } else {
                draw_rr(&mut img, r.0, r.1, r.2 - r.0, r.3 - r.1, 10.0 * s, Some(tk.btn2_fill), Some(tk.btn2_line), 1.0);
                draw_mm(&mut img, &self.tr, &b.label, (r.0 + r.2) / 2.0, (r.1 + r.3) / 2.0, &f_btn, tk.btn2_ink);
            }
        }
        if self.has_close {
            draw_close_btn(&mut img, self.close_cx, self.close_cy, self.close_d, self.close_hot, &tk);
        }
        if self.press_spring.active() {
            let mut items: Vec<(f32, f32, f32, f32, f32)> = Vec::new();
            let sc_win = self.press_spring.scale("win");
            if (sc_win - 1.0).abs() >= 0.002 {
                items.push((0.0, 0.0, img.width as f32, img.height as f32, sc_win));
            }
            for b in &self.btn_draw {
                let sc = self.press_spring.scale(&format!("btn{}", b.hit_idx));
                if (sc - 1.0).abs() >= 0.002 {
                    items.push((b.rect.0, b.rect.1, b.rect.2, b.rect.3, sc));
                }
            }
            press_img_patch(&mut img, &items);
        }
        self.surf.present(&img, self.surf.x, self.surf.y);
        self.dirty = false;
    }
}

pub struct ProgressCard {
    pub surf: LayeredSurface,
    bg: Canvas,
    tr: TextRenderer,
    title: String,
    line1: String,
    line2: String,
    frac: f32,
    show_bar: bool,
    s: f32,
    dirty: bool,
}

impl ProgressCard {
    pub fn new(title: &str, line1: &str, line2: &str, show_bar: bool) -> Option<Self> {
        let s = settings::panel_scale();
        let wp = (428.0 * s).round().max(1.0) as i32;
        let hp = (184.0 * s).round().max(1.0) as i32;
        let pad = (GLASS_PAD * s) as i32;
        let cw = (wp + 2 * pad) as u32;
        let ch = (hp + 2 * pad) as u32;
        let tk = settings::current_theme();
        let (full_bg, _) = toast::render_solid_bg(wp, hp, s, tk.panel, 255);
        let (sw, sh) = crate::draw::screen_size();
        let gx = ((sw - wp - 2 * pad) / 2).max(0);
        let gy = (((sh - hp - 2 * pad) as f32) * 0.34).max(0.0) as i32;
        let surf = LayeredSurface::new(gx, gy, cw as i32, ch as i32, true, true, "WeChatNotifierProgress")?;
        let tr = TextRenderer::new().ok()?;
        let mut p = Self {
            surf, bg: full_bg, tr, title: title.into(), line1: line1.into(), line2: line2.into(),
            frac: 0.0, show_bar, s, dirty: true,
        };
        p.repaint();
        Some(p)
    }

    pub fn set(&mut self, line1: Option<&str>, line2: Option<&str>, frac: Option<f32>) {
        if let Some(v) = line1 { self.line1 = v.to_string(); }
        if let Some(v) = line2 { self.line2 = v.to_string(); }
        if let Some(v) = frac { self.frac = v.clamp(0.0, 1.0); }
        self.dirty = true;
    }

    pub fn repaint(&mut self) {
        let tk = settings::current_theme();
        let s = self.s;
        let p = (GLASS_PAD * s).round() as f32;
        let m = p + (26.0 * s).round();
        let mr = p + self.bg.width as f32 - 2.0 * p - (26.0 * s).round();
        let mut img = self.bg.clone();
        let f_title = font_pt(12.5, s, true);
        let f_body = font_pt(11.0, s, false);
        let f_small = font_pt(10.0, s, false);
        draw_lm(&mut img, &self.tr, &fit_text(&self.tr, &self.title, true, 12.5, s, mr - m).0, m, p + 42.0 * s, &f_title, tk.ink);
        draw_lm(&mut img, &self.tr, &fit_text(&self.tr, &self.line1, false, 11.0, s, mr - m).0, m, p + 79.0 * s, &f_body, tk.ink2);
        let l2_y = if self.show_bar {
            let by = p + 99.0 * s;
            let bh = 11.0 * s;
            draw_rr(&mut img, m, by, mr - m, bh, bh / 2.0, Some(tk.bar_track), None, 1.0);
            if self.frac > 0.0 {
                let w = ((mr - m) * self.frac).max(bh);
                draw_rr(&mut img, m, by, w.min(mr - m), bh, bh / 2.0, Some(tk.acc), None, 1.0);
            }
            p + 136.0 * s
        } else {
            p + 105.0 * s
        };
        draw_lm(&mut img, &self.tr, &fit_text(&self.tr, &self.line2, false, 10.0, s, mr - m).0, m, l2_y, &f_small, tk.ink3);
        self.surf.present(&img, self.surf.x, self.surf.y);
        self.dirty = false;
    }

    pub fn tick(&mut self) {
        if self.dirty && self.surf.is_alive() {
            self.repaint();
        }
    }

    pub fn close(&mut self) {
        self.surf.close();
    }
}

/// 统一管理当前存活的选择卡（单例）、下载进度窗与取色窗。
pub struct DialogHub {
    pub card: Option<ChoiceCard>,
    pub progress: Option<ProgressCard>,
    pub picker: Option<crate::color_picker::ColorPicker>,
}

impl DialogHub {
    pub fn new() -> Self {
        Self { card: None, progress: None, picker: None }
    }

    pub fn show_card(&mut self, opts: ChoiceOpts) {
        // Python _open_choice_card / _UpdateDialog 只替换旧 _UpdateDialog，不关取色窗。
        self.close_card();
        if let Some(c) = ChoiceCard::new(opts) {
            self.card = Some(c);
        }
    }

    pub fn close_card(&mut self) {
        if let Some(mut c) = self.card.take() {
            c.close();
        }
    }

    pub fn has_card(&self) -> bool {
        self.card.as_ref().map(|c| c.is_open()).unwrap_or(false)
    }

    pub fn show_picker<F, G, H>(&mut self, init_rgb: (u8, u8, u8), init_alpha: u8, on_apply: F, on_reset: G, on_test: H)
    where
        F: Fn((u8, u8, u8), u8) + 'static,
        G: Fn() + 'static,
        H: Fn((u8, u8, u8), u8) + 'static,
    {
        // Python _ColorPickerDialog 只替换旧 picker（_live），不关 _UpdateDialog 卡片。
        self.close_picker();
        if let Some(p) = crate::color_picker::ColorPicker::new(init_rgb, init_alpha, on_apply, on_reset, on_test) {
            self.picker = Some(p);
        }
    }

    pub fn close_picker(&mut self) {
        if let Some(mut p) = self.picker.take() {
            p.close();
        }
    }

    pub fn has_picker(&self) -> bool {
        self.picker.as_ref().map(|p| p.is_open()).unwrap_or(false)
    }

    pub fn show_progress(&mut self, title: &str, line1: &str, line2: &str) {
        self.close_progress();
        self.progress = ProgressCard::new(title, line1, line2, true);
    }

    pub fn update_progress(&mut self, line1: &str, line2: &str, frac: f32) {
        if let Some(p) = self.progress.as_mut() {
            p.set(Some(line1), Some(line2), Some(frac));
        }
    }

    pub fn close_progress(&mut self) {
        if let Some(mut p) = self.progress.take() {
            p.close();
        }
    }

    /// 处理一轮窗口事件与到期/悬停/动作触发；回调抛出的 `DialogAction` 在这里统一执行。
    pub fn dispatch(&mut self, events: &[WinEvent]) {
        let now = Instant::now();
        let mut acts = Vec::new();
        if let Some(card) = self.card.as_mut() {
            for e in events {
                card.handle_event(e);
            }
            let (open, fired) = card.tick(now);
            acts = fired;
            if !open {
                self.card = None;
            }
        }
        if let Some(p) = self.progress.as_mut() {
            if p.surf.is_alive() {
                p.tick();
            } else {
                self.progress = None;
            }
        }
        if let Some(pk) = self.picker.as_mut() {
            for e in events {
                pk.handle_event(e);
            }
            pk.tick(now);
            if !pk.is_open() {
                self.picker = None;
            }
        }
        for a in acts {
            a.run();
        }
    }

    pub fn close_all(&mut self) {
        self.close_card();
        self.close_progress();
        self.close_picker();
    }
}
