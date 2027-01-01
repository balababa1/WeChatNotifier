//! 自绘取色窗（对齐原版 `_ColorPickerDialog`）。
//! 非阻塞挂在主 UI 消息泵上；「确认」「恢复主题默认」动作执行完立即关窗，关闭按钮 / Esc 关窗不落盘。

use std::time::{Duration, Instant};
use wc_render::geom::RoundedRect;
use wc_render::paint::stroke_shape;
use wc_render::text::TextRenderer;
use wc_render::{Canvas, Rgba};

use crate::dialogs::{cursor_screen, dlg_close_size, draw_close_btn, draw_rr, ev_xy};
use crate::draw::{
    draw_lm, draw_mm, draw_rm, fit_text, font_pt, hex_to_rgb, hsv_to_rgb, rgb_to_hsv, segment,
    text_width,
};
use crate::sys::{
    LayeredSurface, WinEvent, WM_CHAR, WM_KEYDOWN, WM_KILLFOCUS, WM_LBUTTONDOWN, WM_LBUTTONUP,
    WM_MOUSEMOVE, VK_BACK, VK_ESCAPE, VK_RETURN,
};
use crate::{settings, sys, toast};

const PICK_W: f32 = 428.0;
const PICK_H: f32 = 396.0;
const PICK_M: f32 = 26.0;
const PICK_SV_Y: f32 = 94.0;
const PICK_SV_H: f32 = 150.0;
const PICK_STRIP_W: f32 = 14.0;
const PICK_GAP: f32 = 10.0;
const PICK_ALPHA_Y: f32 = 254.0;
const PICK_ALPHA_H: f32 = 14.0;
const PICK_HEX_Y: f32 = 284.0;
const PICK_HEX_H: f32 = 32.0;
const PICK_OPROW_Y: f32 = 284.0;
const PICK_OPROW_H: f32 = 32.0;
const PICK_R: f32 = 10.0;

const P_CREAM: Rgba = Rgba { r: 242, g: 237, b: 228, a: 255 };
const P_C2: Rgba = Rgba { r: 242, g: 237, b: 228, a: 170 };
const P_C3: Rgba = Rgba { r: 242, g: 237, b: 228, a: 96 };
const P_FOOT_LINE: Rgba = Rgba { r: 255, g: 255, b: 255, a: 66 };
const P_SEG_TRACK: Rgba = Rgba { r: 255, g: 255, b: 255, a: 18 };
const P_ACC: Rgba = Rgba { r: 232, g: 168, b: 92, a: 255 };

#[link(name = "user32")]
extern "system" {
    #[link_name = "GetForegroundWindow"]
    fn get_foreground_wnd() -> isize;
    #[link_name = "GetAsyncKeyState"]
    fn get_async_key_state(vk: i32) -> i16;
}
fn ctrl_down() -> bool {
    unsafe { get_async_key_state(0x11) < 0 }
}

fn in_r(r: (f32, f32, f32, f32), x: f32, y: f32) -> bool {
    x >= r.0 && x <= r.2 && y >= r.1 && y <= r.3
}

fn clamp_rrect(mut cx: f32, mut cy: f32, x0: f32, y0: f32, x1: f32, y1: f32, rb: f32) -> (f32, f32) {
    let w = x1 - x0;
    let h = y1 - y0;
    if w < 0.0 || h < 0.0 {
        return ((x0 + x1) / 2.0, (y0 + y1) / 2.0);
    }
    cx = cx.clamp(x0, x1);
    cy = cy.clamp(y0, y1);
    let rb = rb.min(w / 2.0).min(h / 2.0);
    if rb <= 0.0 {
        return (cx, cy);
    }
    let corners = [
        (x0 + rb, y0 + rb, -1.0f32, -1.0f32),
        (x1 - rb, y0 + rb, 1.0f32, -1.0f32),
        (x0 + rb, y1 - rb, -1.0f32, 1.0f32),
        (x1 - rb, y1 - rb, 1.0f32, 1.0f32),
    ];
    for (ox, oy, sx, sy) in corners {
        let in_x = if sx < 0.0 { cx < ox } else { cx > ox };
        let in_y = if sy < 0.0 { cy < oy } else { cy > oy };
        if in_x && in_y {
            let dx = cx - ox;
            let dy = cy - oy;
            let d = (dx * dx + dy * dy).sqrt();
            if d > rb {
                cx = ox + dx / d * rb;
                cy = oy + dy / d * rb;
            }
        }
    }
    (cx, cy)
}

fn ring(canvas: &mut Canvas, cx: f32, cy: f32, r: f32, width: f32, color: Rgba) {
    let half = width / 2.0;
    let ro = r + half;
    let ri = (r - half).max(0.0);
    let x0 = ((cx - ro - 1.0).floor() as i32).max(0);
    let x1 = ((cx + ro + 1.0).ceil() as i32).min(canvas.width as i32 - 1);
    let y0 = ((cy - ro - 1.0).floor() as i32).max(0);
    let y1 = ((cy + ro + 1.0).ceil() as i32).min(canvas.height as i32 - 1);
    for y in y0..=y1 {
        for x in x0..=x1 {
            let dx = x as f32 + 0.5 - cx;
            let dy = y as f32 + 0.5 - cy;
            let d = (dx * dx + dy * dy).sqrt();
            let cov = (ro + 0.5 - d).clamp(0.0, 1.0) - (ri + 0.5 - d).clamp(0.0, 1.0);
            if cov > 0.0 {
                let a = (color.a as f32 * cov).round().clamp(0.0, 255.0) as u8;
                canvas.blend_pixel(((y as u32 * canvas.width + x as u32) as usize) * 4, Rgba::new(color.r, color.g, color.b, a));
            }
        }
    }
}

fn checker_px(x: i32, y: i32, cell: i32) -> Rgba {
    if ((x / cell.max(1)) + (y / cell.max(1))) % 2 == 0 {
        Rgba::new(238, 238, 240, 255)
    } else {
        Rgba::new(198, 198, 204, 255)
    }
}

fn build_sv(w: u32, h: u32, r: f32, hue: f32) -> Canvas {
    let mut c = Canvas::new(w, h);
    let (pr, pg, pb) = hsv_to_rgb(hue.clamp(0.0, 1.0), 1.0, 1.0);
    let denx = (w as f32 - 1.0).max(1.0);
    let deny = (h as f32 - 1.0).max(1.0);
    for y in 0..h as i32 {
        let k_v = y as f32 / deny; // 0 顶（最亮） → 1 底（全黑）
        for x in 0..w as i32 {
            let s_x = x as f32 / denx; // 0 左（白） → 1 右（纯色）
            let (prf, pgf, pbf) = (pr as f32, pg as f32, pb as f32);
            let cr = ((255.0 * (1.0 - s_x) + prf * s_x) * (1.0 - k_v)).round().clamp(0.0, 255.0) as u8;
            let cg = ((255.0 * (1.0 - s_x) + pgf * s_x) * (1.0 - k_v)).round().clamp(0.0, 255.0) as u8;
            let cb = ((255.0 * (1.0 - s_x) + pbf * s_x) * (1.0 - k_v)).round().clamp(0.0, 255.0) as u8;
            let i = ((y as u32 * w) + x as u32) as usize * 4;
            c.data[i] = cr;
            c.data[i + 1] = cg;
            c.data[i + 2] = cb;
            c.data[i + 3] = 255;
        }
    }
    let rr = RoundedRect::new(0.0, 0.0, w as f32, h as f32, r.max(1.0));
    let cov = rr.coverage_map(w, h);
    for i in 0..cov.len() {
        c.data[i * 4 + 3] = (c.data[i * 4 + 3] as f32 * cov[i]).round() as u8;
    }
    c
}

fn build_hue(w: u32, h: u32, r: f32) -> Canvas {
    let mut c = Canvas::new(w, h);
    let den = (h as f32 - 1.0).max(1.0);
    for y in 0..h as i32 {
        let hv = (0.999f32).min(y as f32 / den);
        let (r, g, b) = hsv_to_rgb(hv, 1.0, 1.0);
        for x in 0..w as i32 {
            let i = ((y as u32 * w) + x as u32) as usize * 4;
            c.data[i] = r;
            c.data[i + 1] = g;
            c.data[i + 2] = b;
            c.data[i + 3] = 255;
        }
    }
    let rr = RoundedRect::new(0.0, 0.0, w as f32, h as f32, r.max(1.0));
    let cov = rr.coverage_map(w, h);
    for i in 0..cov.len() {
        c.data[i * 4 + 3] = (c.data[i * 4 + 3] as f32 * cov[i]).round() as u8;
    }
    c
}

fn build_alpha_bar(w: u32, h: u32, r: f32, rgb: (u8, u8, u8)) -> Canvas {
    let mut c = Canvas::new(w, h);
    let cell = ((h as f32 / 3.0).round() as i32).max(3);
    let den = (w as f32 - 1.0).max(1.0);
    for y in 0..h as i32 {
        for x in 0..w as i32 {
            let base = checker_px(x, y, cell);
            let alpha = ((x as f32 / den) * 255.0).round() / 255.0;
            let cr = (rgb.0 as f32 * alpha + base.r as f32 * (1.0 - alpha)).round() as u8;
            let cg = (rgb.1 as f32 * alpha + base.g as f32 * (1.0 - alpha)).round() as u8;
            let cb = (rgb.2 as f32 * alpha + base.b as f32 * (1.0 - alpha)).round() as u8;
            let i = ((y as u32 * w) + x as u32) as usize * 4;
            c.data[i] = cr;
            c.data[i + 1] = cg;
            c.data[i + 2] = cb;
            c.data[i + 3] = 255;
        }
    }
    let rr = RoundedRect::new(0.0, 0.0, w as f32, h as f32, r.max(1.0));
    let cov = rr.coverage_map(w, h);
    for i in 0..cov.len() {
        c.data[i * 4 + 3] = (c.data[i * 4 + 3] as f32 * cov[i]).round() as u8;
    }
    stroke_shape(&mut c, &rr, 1.0, Rgba::new(255, 255, 255, 46));
    c
}

pub struct ColorPicker {
    pub surf: LayeredSurface,
    bg: Canvas,
    tr: TextRenderer,
    s: f32,
    h: f32,
    sat: f32,
    v: f32,
    hex_txt: String,
    editing: bool,
    hex_sel: bool,
    op: i32,
    op_edit: bool,
    op_buf: String,
    init_a255: u8,
    init_op: i32,
    def_rgb: (u8, u8, u8),
    def_op: i32,
    close_hot: bool,
    last_hover: Instant,
    drag: &'static str, // "", "sv", "hue", "alpha", "win"
    win_from: (i32, i32),
    win_origin: (i32, i32),
    sv_cache: Option<(f32, Canvas)>,
    hue_cache: Option<Canvas>,
    alpha_cache: Option<((u8, u8, u8), Canvas)>,
    dirty: bool,
    press_spring: crate::dialogs::PressSpring,
    test_press_due: Option<Instant>,
    on_apply: Box<dyn Fn((u8, u8, u8), u8)>,
    on_reset: Box<dyn Fn()>,
    on_test: Box<dyn Fn((u8, u8, u8), u8)>,
}

impl ColorPicker {
    pub fn new<F, G, H>(init_rgb: (u8, u8, u8), init_alpha: u8, on_apply: F, on_reset: G, on_test: H) -> Option<Self>
    where
        F: Fn((u8, u8, u8), u8) + 'static,
        G: Fn() + 'static,
        H: Fn((u8, u8, u8), u8) + 'static,
    {
        let s = settings::panel_scale();
        let pad = (26.0 * s) as i32;
        let wp = (PICK_W * s).round() as i32;
        let hp = (PICK_H * s).round() as i32;
        let cw = (wp + 2 * pad) as u32;
        let ch = (hp + 2 * pad) as u32;
        let tk = settings::current_theme();
        let (full_bg, _) = toast::render_solid_bg(wp, hp, s, tk.panel, 255);

        let (sw, sh) = crate::draw::screen_size();
        let gx = ((sw - wp - 2 * pad) / 2).max(0);
        let gy = (((sh - hp - 2 * pad) as f32) * 0.34).max(0.0) as i32;
        let surf = LayeredSurface::new(gx, gy, cw as i32, ch as i32, true, true, "WeChatNotifierColorPicker")?;

        let (h, sat, v) = rgb_to_hsv((init_rgb.0, init_rgb.1, init_rgb.2));
        let def_a = settings::theme_tokens(&settings::current_mode(), &serde_json::Map::new()).toast_a;
        let init_op = ((init_alpha as f32) * 100.0 / 255.0).round().clamp(0.0, 100.0) as i32;
        let def_op = ((def_a as f32) * 100.0 / 255.0).round().clamp(0.0, 100.0) as i32;

        let tr = TextRenderer::new().ok()?;
        let mut picker = Self {
            surf, bg: full_bg, tr, s, h, sat, v,
            hex_txt: format!("{:02X}{:02X}{:02X}", init_rgb.0, init_rgb.1, init_rgb.2),
            editing: false, hex_sel: false,
            op: init_op, op_edit: false, op_buf: String::new(),
            init_a255: init_alpha, init_op, def_rgb: init_rgb, def_op,
            close_hot: false, last_hover: Instant::now(),
            drag: "", win_from: (0, 0), win_origin: (0, 0),
            sv_cache: None, hue_cache: None, alpha_cache: None,
            dirty: true,
            press_spring: crate::dialogs::PressSpring::new(),
            test_press_due: None,
            on_apply: Box::new(on_apply), on_reset: Box::new(on_reset), on_test: Box::new(on_test),
        };
        picker.surf.grab_focus();
        picker.repaint();
        Some(picker)
    }

    pub fn close(&mut self) {
        self.surf.close();
    }
    pub fn is_open(&self) -> bool {
        self.surf.is_alive()
    }

    fn rgb(&self) -> (u8, u8, u8) {
        hsv_to_rgb(self.h.clamp(0.0, 1.0), self.sat.clamp(0.0, 1.0), self.v.clamp(0.0, 1.0))
    }

    fn hex_of(&self) -> String {
        let (r, g, b) = self.rgb();
        format!("{:02X}{:02X}{:02X}", r, g, b)
    }

    fn apply_hex(&mut self) {
        let t = self.hex_txt.trim().trim_start_matches('#').to_uppercase();
        if t.len() == 6 {
            if let Some((r, g, b)) = hex_to_rgb(&t) {
                let (h, s, v) = rgb_to_hsv((r, g, b));
                self.h = h; self.sat = s; self.v = v;
                self.hex_txt = t;
            }
        }
    }

    fn sync_hex(&mut self) {
        if !self.editing {
            self.hex_txt = self.hex_of();
        }
    }

    fn commit_alpha(&mut self) {
        let t = self.op_buf.trim().to_string();
        if !t.is_empty() {
            if let Ok(v) = t.parse::<f64>() {
                self.op = (v as i32).clamp(0, 100);
            }
        }
        self.op_buf.clear();
    }

    fn paste_hex(&mut self) {
        let raw = sys::clipboard_text().unwrap_or_default();
        if raw.is_empty() {
            return;
        }
        if !self.editing {
            self.editing = true;
            self.surf.grab_focus();
        }
        let keep: String = raw.chars().filter_map(|ch| {
            if ch == '#' || ch.is_ascii_hexdigit() { Some(ch.to_ascii_uppercase()) } else { None }
        }).collect();
        let has_hash = keep.starts_with('#');
        let digits: String = keep.replace('#', "");
        // 四分支：带 # 超 7 位截 6；带 # 正常截 6（防脏键）；不带 # 截 6
        let take_n = if has_hash && keep.len() > 7 { 6 } else { 6 };
        self.hex_txt = digits.chars().take(take_n).collect();
        self.hex_sel = false;
        self.apply_hex();
        self.dirty = true;
    }

    fn geom_rects(&self) -> [(f32, f32, f32, f32); 9] {
        // 0 sv, 1 strip, 2 alpha, 3 hex, 4 op, 5 close, 6 test_btn, 7 reset_btn, 8 ok_btn
        let s = self.s;
        let p = (26.0 * s).round();
        let x0 = p + PICK_M * s;
        let sv_w = 352.0 * s;
        let sv_y = p + PICK_SV_Y * s;
        let sv_h = PICK_SV_H * s;
        let strip_x0 = p + (PICK_W - PICK_M - PICK_STRIP_W) * s;
        let strip_x1 = p + (PICK_W - PICK_M) * s;
        let ah = PICK_ALPHA_H * s;
        let ahy = p + PICK_ALPHA_Y * s;

        let f_body = font_pt(11.0, s, false);
        let f_small = font_pt(10.0, s, false);
        let pad_op = (6.0 * s).round();
        let gap_op = (8.0 * s).round();
        let op_cap_w = text_width(&self.tr, "100", &f_body) + 2.0 * pad_op;
        let op_lab_w = text_width(&self.tr, "透明度", &f_small);
        let op_pct_w = text_width(&self.tr, "%", &f_small);
        let row_w = op_lab_w + gap_op + op_cap_w + gap_op + op_pct_w;
        let row_right = strip_x1;
        let op_row_x0 = row_right - row_w;
        let op_cap_x0 = op_row_x0 + op_lab_w + gap_op;

        let d_log = dlg_close_size(PICK_W, PICK_H);
        let d_px = (d_log * s).round();
        let ccx = p + (PICK_W - PICK_M - d_log / 2.0) * s;
        let ccy = p + 42.0 * s;

        let bh = (36.0 * s).round();
        let by = p + (PICK_H - 20.0 - 36.0) * s;
        let mx = p + PICK_M * s;
        let mr = p + (PICK_W - PICK_M) * s;
        let tbw = (78.0 * s).max(text_width(&self.tr, "测试弹窗", &f_body) + 2.0 * (18.0 * s).round());
        let ok_bw = (64.0 * s).max(text_width(&self.tr, "确认", &f_body) + 2.0 * (18.0 * s).round());
        let rst_bw = (64.0 * s).max(text_width(&self.tr, "恢复主题默认", &f_body) + 2.0 * (18.0 * s).round());
        let ok_x0 = mr - ok_bw;
        let rst_x0 = ok_x0 - (10.0 * s).round() - rst_bw;

        [
            (x0, sv_y, x0 + sv_w, sv_y + sv_h),
            (strip_x0, sv_y, strip_x1, sv_y + sv_h),
            (x0, ahy, x0 + sv_w, ahy + ah),
            (x0, p + PICK_HEX_Y * s, x0 + row_w, p + (PICK_HEX_Y + PICK_HEX_H) * s),
            (op_cap_x0, p + PICK_OPROW_Y * s, op_cap_x0 + op_cap_w, p + (PICK_OPROW_Y + PICK_OPROW_H) * s),
            (ccx - d_px / 2.0, ccy - d_px / 2.0, ccx + d_px / 2.0, ccy + d_px / 2.0),
            (mx, by, mx + tbw, by + bh),
            (rst_x0, by, rst_x0 + rst_bw, by + bh),
            (ok_x0, by, ok_x0 + ok_bw, by + bh),
        ]
    }

    fn set_sv(&mut self, x: f32, y: f32) {
        let r = self.geom_rects()[0];
        self.sat = ((x - r.0) / (r.2 - r.0).max(1.0)).clamp(0.0, 1.0);
        self.v = 1.0 - ((y - r.1) / (r.3 - r.1).max(1.0)).clamp(0.0, 1.0);
        self.sync_hex();
        self.dirty = true;
    }
    fn set_hue(&mut self, y: f32) {
        let r = self.geom_rects()[1];
        self.h = 0.999 * ((y - r.1) / (r.3 - r.1).max(1.0)).clamp(0.0, 1.0);
        self.sync_hex();
        self.dirty = true;
    }
    fn set_alpha(&mut self, x: f32) {
        let r = self.geom_rects()[2];
        let p = ((x - r.0) / (r.2 - r.0).max(1.0)).clamp(0.0, 1.0);
        self.op = (p * 100.0).round().clamp(0.0, 100.0) as i32;
        self.dirty = true;
    }

    fn do_confirm(&mut self) {
        self.op_edit = false;
        self.commit_alpha();
        self.apply_hex();
        if self.hex_txt.len() != 6 {
            self.hex_txt = self.hex_of();
        }
        if let Some((r, g, b)) = hex_to_rgb(&self.hex_txt) {
            let a255 = if self.op == self.init_op { self.init_a255 } else { (self.op as f32 * 255.0 / 100.0).round().clamp(0.0, 255.0) as u8 };
            (self.on_apply)((r, g, b), a255);
        }
        self.close();
    }

    fn do_reset(&mut self) {
        self.editing = false;
        self.hex_sel = false;
        self.op_edit = false;
        self.op_buf.clear();
        let (r, g, b) = self.def_rgb;
        let (h, s, v) = rgb_to_hsv((r, g, b));
        self.h = h; self.sat = s; self.v = v;
        self.hex_txt = format!("{:02X}{:02X}{:02X}", r, g, b);
        self.op = self.def_op;
        (self.on_reset)();
        self.close();
    }

    fn do_test_popup(&mut self) {
        let rgb = self.rgb();
        let alpha = (self.op as f32 * 255.0 / 100.0).round() as u8;
        (self.on_test)(rgb, alpha);
        self.dirty = true;
    }

    pub fn handle_event(&mut self, e: &WinEvent) {
        if e.hwnd != self.surf.hwnd {
            return;
        }
        let rects = self.geom_rects();
        match e.msg {
            WM_LBUTTONDOWN => {
                let (ix, iy) = ev_xy(e.lparam);
                let (x, y) = (ix as f32, iy as f32);
                self.surf.grab_focus();
                let hit_op = in_r(rects[4], x, y);
                if self.op_edit && !hit_op {
                    self.op_edit = false;
                    self.commit_alpha();
                    self.dirty = true;
                }
                if in_r(rects[5], x, y) {
                    self.close();
                    return;
                }
                if self.editing {
                    self.editing = false;
                    self.dirty = true;
                }
                if hit_op {
                    self.editing = false;
                    self.op_edit = true;
                    self.op_buf.clear();
                    self.dirty = true;
                    return;
                }
                if in_r(rects[2], x, y) {
                    self.editing = false;
                    self.op_edit = false;
                    self.drag = "alpha";
                    self.set_alpha(x);
                    return;
                }
                if in_r(rects[3], x, y) {
                    self.editing = true;
                    self.hex_sel = true;
                    self.op_edit = false;
                    self.surf.grab_focus();
                    self.dirty = true;
                    return;
                }
                if in_r(rects[0], x, y) {
                    self.drag = "sv";
                    self.set_sv(x, y);
                    return;
                }
                if in_r(rects[1], x, y) {
                    self.drag = "hue";
                    self.set_hue(y);
                    return;
                }
                if in_r(rects[6], x, y) {
                    // Python _fire_button(close_after=False)：按下回弹 0.96，40ms 后 up 并执行测试弹窗，不抢焦点。
                    if self.test_press_due.is_none() {
                        self.press_spring.down("test_btn");
                        self.test_press_due = Some(Instant::now() + Duration::from_millis(40));
                        self.dirty = true;
                    }
                    return;
                }
                if in_r(rects[7], x, y) {
                    self.do_reset();
                    return;
                }
                if in_r(rects[8], x, y) {
                    self.do_confirm();
                    return;
                }
                let (cx, cy) = cursor_screen();
                self.drag = "win";
                self.win_from = (cx, cy);
                self.win_origin = (self.surf.x, self.surf.y);
            }
            WM_MOUSEMOVE => {
                if self.drag == "" || self.drag == "win" {
                    if self.drag == "win" {
                        let (cx, cy) = cursor_screen();
                        self.surf.move_to(self.win_origin.0 + (cx - self.win_from.0), self.win_origin.1 + (cy - self.win_from.1));
                    }
                    return;
                }
                let (x, y) = ev_xy(e.lparam);
                match self.drag {
                    "alpha" => self.set_alpha(x as f32),
                    "sv" => self.set_sv(x as f32, y as f32),
                    "hue" => self.set_hue(y as f32),
                    _ => {}
                }
            }
            WM_LBUTTONUP => {
                self.press_spring.up_all();
                if self.drag != "" {
                    self.drag = "";
                    self.dirty = true;
                }
            }
            WM_KILLFOCUS => {
                if self.op_edit {
                    self.op_edit = false;
                    self.commit_alpha();
                    self.dirty = true;
                }
            }
            WM_KEYDOWN => {
                let kp = e.wparam;
                if kp == 0x56 && ctrl_down() { // Ctrl+V
                    self.paste_hex();
                    return;
                }
                if self.op_edit {
                    match kp {
                        VK_RETURN => {
                            self.op_edit = false;
                            self.commit_alpha();
                        }
                        VK_ESCAPE => {
                            self.op_edit = false;
                            self.op_buf.clear();
                        }
                        VK_BACK => {
                            self.op_buf.pop();
                        }
                        _ => {}
                    }
                    self.dirty = true;
                    return;
                }
                if self.editing {
                    match kp {
                        VK_RETURN => {
                            self.editing = false;
                            self.apply_hex();
                            if self.hex_txt.len() != 6 {
                                self.hex_txt = self.hex_of();
                            }
                        }
                        VK_ESCAPE => {
                            self.editing = false;
                            self.hex_txt = self.hex_of();
                            self.hex_sel = false;
                        }
                        VK_BACK => {
                            if self.hex_sel {
                                self.hex_txt.clear();
                                self.hex_sel = false;
                            } else {
                                self.hex_txt.pop();
                            }
                            self.apply_hex();
                        }
                        _ => {}
                    }
                    self.dirty = true;
                    return;
                }
                if kp == VK_ESCAPE {
                    self.close();
                }
            }
            WM_CHAR => {
                let ch = char::from_u32(e.wparam as u32).unwrap_or('\0');
                if self.op_edit {
                    if ch.is_ascii_digit() {
                        self.op_buf.push(ch);
                        if self.op_buf.chars().count() > 3 {
                            self.op_buf = self.op_buf.chars().take(3).collect();
                        }
                    } else if ch == '-' && self.op_buf.is_empty() {
                        self.op_buf.push('-');
                    }
                    self.dirty = true;
                } else if self.editing {
                    if ch == '#' {
                        self.hex_sel = false;
                        self.dirty = true;
                    } else if ch.is_ascii_hexdigit() {
                        if self.hex_sel {
                            self.hex_txt.clear();
                            self.hex_sel = false;
                        }
                        if self.hex_txt.chars().count() < 6 {
                            self.hex_txt.push(ch.to_ascii_uppercase());
                            self.hex_txt = self.hex_txt.chars().take(6).collect();
                            self.apply_hex();
                            self.dirty = true;
                        }
                    }
                }
            }
            _ => {}
        }
    }

    pub fn tick(&mut self, now: Instant) {
        if !self.surf.is_alive() {
            return;
        }
        if now.duration_since(self.last_hover) >= Duration::from_millis(60) {
            self.last_hover = now;
            if let Some((lx, ly)) = self.surf.cursor_rel() {
                let hot = in_r(self.geom_rects()[5], lx as f32, ly as f32);
                if hot != self.close_hot {
                    self.close_hot = hot;
                    self.dirty = true;
                }
            }
            unsafe {
                if self.op_edit && get_foreground_wnd() != self.surf.hwnd {
                    self.op_edit = false;
                    self.commit_alpha();
                    self.dirty = true;
                }
            }
        }
        if self.press_spring.step(now) {
            self.dirty = true;
        }
        if let Some(due) = self.test_press_due {
            if now >= due {
                self.test_press_due = None;
                self.press_spring.up("test_btn");
                self.do_test_popup();
            }
        }
        if self.dirty {
            self.repaint();
        }
    }

    fn repaint(&mut self) {
        let s = self.s;
        let p = (26.0 * s).round() as i32;
        let rects = self.geom_rects();
        let mut img = self.bg.clone();
        let f_title = font_pt(12.5, s, true);
        let f_body = font_pt(11.0, s, false);
        let f_small = font_pt(10.0, s, false);
        let m = p as f32 + PICK_M * s;
        let mx = p as f32 + (PICK_W - PICK_M) * s;
        let close_d = rects[5].2 - rects[5].0;
        let mx_title = mx - close_d - 10.0 * s;

        draw_lm(&mut img, &self.tr, &fit_text(&self.tr, "修改弹窗颜色", true, 12.5, s, mx_title - m).0, m, p as f32 + 42.0 * s, &f_title, P_CREAM);
        draw_lm(&mut img, &self.tr, "拖色域取色，或在下方直接输入颜色码", m, p as f32 + 70.0 * s, &f_small, P_C3);

        // SV 色域位图（缓存）
        let sv_w_px = ((rects[0].2 - rects[0].0).round() as u32).max(2);
        let sv_h_px = ((rects[0].3 - rects[0].1).round() as u32).max(2);
        let sv_key = (self.h * 100000.0).round() / 100000.0;
        let rebuild_sv = self.sv_cache.as_ref().map(|(k, c)| *k != sv_key || c.width != sv_w_px || c.height != sv_h_px).unwrap_or(true);
        if rebuild_sv {
            self.sv_cache = Some((sv_key, build_sv(sv_w_px, sv_h_px, PICK_R * s, self.h)));
        }
        if let Some((_, c)) = &self.sv_cache {
            crate::draw::blit_at(&mut img, c, rects[0].0.round() as i32, rects[0].1.round() as i32);
        }
        let strip_w_px = ((rects[1].2 - rects[1].0).round() as u32).max(2);
        if self.hue_cache.as_ref().map(|c| c.width != strip_w_px || c.height != sv_h_px).unwrap_or(true) {
            self.hue_cache = Some(build_hue(strip_w_px, sv_h_px, PICK_STRIP_W * s / 2.0));
        }
        if let Some(c) = &self.hue_cache {
            crate::draw::blit_at(&mut img, c, rects[1].0.round() as i32, rects[1].1.round() as i32);
        }

        // SV 取样双环（圆心受圆角边界约束）
        let cw = rects[0].2 - rects[0].0 - 1.0;
        let chh = rects[0].3 - rects[0].1 - 1.0;
        let mxp = rects[0].0 + self.sat * cw;
        let myp = rects[0].1 + (1.0 - self.v) * chh;
        let rr_r = (5.5 * s).round().max(3.0);
        let (fcx, fcy) = clamp_rrect(mxp, myp, rects[0].0, rects[0].1, rects[0].0 + cw, rects[0].1 + chh, PICK_R * s);
        ring(&mut img, fcx, fcy, rr_r, (2.6 * s).max(1.0), Rgba::new(0, 0, 0, 150));
        ring(&mut img, fcx, fcy, rr_r, (1.6 * s).max(1.0), Rgba::new(255, 255, 255, 245));

        // 色相条短横标记
        let sym = rects[1].1 + self.h * (rects[1].3 - rects[1].1 - 1.0);
        let off = (1.6 * s).round().max(1.0);
        for dy in [-off, off] {
            let yy = (sym + dy).clamp(rects[1].1, rects[1].3 - 1.0);
            segment(&mut img, rects[1].0, yy, rects[1].2 - 1.0, yy, (1.5 * s).max(1.0), Rgba::new(255, 255, 255, 235));
        }

        // Alpha 棋盘格条 + 圆片指示器
        let ah = (rects[2].3 - rects[2].1).max(3.0);
        let tc = self.rgb();
        let rebuild_ab = self.alpha_cache.as_ref().map(|(k, c)| *k != tc || c.width != sv_w_px || c.height != ah.round() as u32).unwrap_or(true);
        if rebuild_ab {
            self.alpha_cache = Some((tc, build_alpha_bar(sv_w_px, ah.round() as u32, PICK_R * s, tc)));
        }
        if let Some((_, c)) = &self.alpha_cache {
            crate::draw::blit_at(&mut img, c, rects[2].0.round() as i32, rects[2].1.round() as i32);
        }
        let ap = (self.op as f32 / 100.0).clamp(0.0, 1.0);
        let ai = rects[2].0 + (rects[2].2 - rects[2].0 - 1.0) * ap;
        let cy = rects[2].1 + ah / 2.0;
        let rr2 = ((ah * 0.66).round()).max(4.0);
        let (ai, cy) = clamp_rrect(ai, cy, rects[2].0, rects[2].1, rects[2].2 - 1.0, rects[2].3, ah / 2.0);
        let sa = (self.op.clamp(0, 100) as f32 * 255.0 / 100.0).round() as u8;
        // 圆片：棋盘格底 + 当前色 alpha 合成，圆内裁剪
        let cx0 = ((ai - rr2 - 1.0).floor() as i32).max(0);
        let cx1 = ((ai + rr2 + 1.0).ceil() as i32).min(img.width as i32 - 1);
        let cy0 = ((cy - rr2 - 1.0).floor() as i32).max(0);
        let cy1 = ((cy + rr2 + 1.0).ceil() as i32).min(img.height as i32 - 1);
        let cell = (3.0 * s).round().max(2.0) as i32;
        let ar = sa as f32 / 255.0;
        for yy in cy0..=cy1 {
            for xx in cx0..=cx1 {
                let d = ((xx as f32 + 0.5 - ai).powi(2) + (yy as f32 + 0.5 - cy).powi(2)).sqrt();
                let cov = (rr2 + 0.5 - d).clamp(0.0, 1.0);
                if cov <= 0.0 { continue; }
                let ck = checker_px(xx - cx0, yy - cy0, cell);
                let mix_r = (tc.0 as f32 * ar + ck.r as f32 * (1.0 - ar)).round() as u8;
                let mix_g = (tc.1 as f32 * ar + ck.g as f32 * (1.0 - ar)).round() as u8;
                let mix_b = (tc.2 as f32 * ar + ck.b as f32 * (1.0 - ar)).round() as u8;
                let px_i = (yy as u32 * img.width + xx as u32) as usize;
                let dst = &img.data[px_i * 4..px_i * 4 + 3];
                let out_r = (mix_r as f32 * cov + dst[0] as f32 * (1.0 - cov)).round() as u8;
                let out_g = (mix_g as f32 * cov + dst[1] as f32 * (1.0 - cov)).round() as u8;
                let out_b = (mix_b as f32 * cov + dst[2] as f32 * (1.0 - cov)).round() as u8;
                img.data[px_i * 4] = out_r;
                img.data[px_i * 4 + 1] = out_g;
                img.data[px_i * 4 + 2] = out_b;
                img.data[px_i * 4 + 3] = 255;
            }
        }
        ring(&mut img, ai, cy, rr2, (2.6 * s).max(1.0), Rgba::new(0, 0, 0, 165));
        ring(&mut img, ai, cy, rr2, (1.5 * s).max(1.0), Rgba::new(255, 255, 255, 245));

        // HEX 胶囊
        let (hx0, hy0, hx1, hy1) = rects[3];
        draw_rr(&mut img, hx0, hy0, hx1 - hx0, hy1 - hy0, PICK_R * s, Some(P_SEG_TRACK), Some(if self.editing { P_ACC } else { P_FOOT_LINE }), 1.0);
        let pc = (9.0 * s).round().max(4.0);
        let swx = hx0 + 10.0 * s;
        let swy = hy0 + ((hy1 - hy0) - pc) / 2.0;
        draw_rr(&mut img, swx, swy, pc, pc, (2.5 * s).max(2.0), Some(Rgba::new(238, 238, 240, 255)), None, 1.0);
        let sc = (4.0 * s).round().max(2.0) as i32;
        for yy in 0..pc.round() as i32 {
            for xx in 0..pc.round() as i32 {
                let c = checker_px(xx, yy, sc);
                let a = ar;
                let r = (tc.0 as f32 * a + c.r as f32 * (1.0 - a)).round() as u8;
                let g = (tc.1 as f32 * a + c.g as f32 * (1.0 - a)).round() as u8;
                let b = (tc.2 as f32 * a + c.b as f32 * (1.0 - a)).round() as u8;
                let px_i = ((swy as i32 + yy).max(0) as u32 * img.width) + (swx as i32 + xx).max(0) as u32;
                let k = px_i as usize * 4;
                if k + 3 < img.data.len() {
                    img.data[k] = r; img.data[k + 1] = g; img.data[k + 2] = b; img.data[k + 3] = 255;
                }
            }
        }
        draw_rr(&mut img, swx, swy, pc, pc, (2.5 * s).max(2.0), None, Some(Rgba::new(255, 255, 255, 90)), 1.0);
        let tx = swx + pc + 8.0 * s;
        let txt = format!("#{}", self.hex_txt);
        let ink = if self.hex_txt.len() == 6 { P_CREAM } else { P_C2 };
        draw_lm(&mut img, &self.tr, &txt, tx, (hy0 + hy1) / 2.0, &f_body, ink);
        if self.editing {
            let caret = tx + text_width(&self.tr, &txt, &f_body) + 1.5 * s;
            segment(&mut img, caret, hy0 + 8.0 * s, caret, hy1 - 8.0 * s, (1.4 * s).max(1.0), P_ACC);
        }

        // 透明度段：标签 + 胶囊 + %
        let (ox0, oy0, ox1, oy1) = rects[4];
        let f_small_lab = f_small.clone();
        let op_row_left = (mx - ((ox1 - ox0) + text_width(&self.tr, "透明度", &f_small) + text_width(&self.tr, "%", &f_small) + 16.0 * s)).max(p as f32);
        draw_lm(&mut img, &self.tr, "透明度", op_row_left, (oy0 + oy1) / 2.0, &f_small, P_C3);
        draw_rr(&mut img, ox0, oy0, ox1 - ox0, oy1 - oy0, PICK_R * s, Some(P_SEG_TRACK), Some(if self.op_edit { P_ACC } else { P_FOOT_LINE }), 1.0);
        let opcx = (ox0 + ox1) / 2.0;
        let opv = if self.op_edit { self.op_buf.clone() } else { self.op.to_string() };
        if !opv.is_empty() {
            draw_mm(&mut img, &self.tr, &opv, opcx, (oy0 + oy1) / 2.0, &f_body, P_CREAM);
        }
        if self.op_edit {
            let oc = opcx + text_width(&self.tr, &opv, &f_body) / 2.0 + 1.5 * s;
            segment(&mut img, oc, oy0 + 8.0 * s, oc, oy1 - 8.0 * s, (1.4 * s).max(1.0), P_ACC);
        }
        draw_rm(&mut img, &self.tr, "%", mx - 1.0, (oy0 + oy1) / 2.0, &f_small_lab, P_C3);

        // 按钮行：左下测试弹窗（当前色填充）、右下恢复主题默认（白）+ 确认（强调色）
        let tlum = 0.299 * tc.0 as f32 + 0.587 * tc.1 as f32 + 0.114 * tc.2 as f32;
        let tink = if tlum > 148.0 { Rgba::new(24, 24, 26, 255) } else { Rgba::new(250, 247, 241, 255) };
        for (idx, label, primary) in [(6usize, "测试弹窗", false), (7, "恢复主题默认", false), (8, "确认", true)] {
            let r = rects[idx];
            if primary {
                draw_rr(&mut img, r.0, r.1, r.2 - r.0, r.3 - r.1, 10.0 * s, Some(P_ACC), None, 1.0);
                draw_mm(&mut img, &self.tr, label, (r.0 + r.2) / 2.0, (r.1 + r.3) / 2.0, &f_body, Rgba::new(250, 247, 241, 255));
            } else if idx == 6 {
                draw_rr(&mut img, r.0, r.1, r.2 - r.0, r.3 - r.1, 10.0 * s, Some(Rgba::new(tc.0, tc.1, tc.2, 255)), Some(Rgba::new(255, 255, 255, 70)), 1.0);
                draw_mm(&mut img, &self.tr, label, (r.0 + r.2) / 2.0, (r.1 + r.3) / 2.0, &f_body, tink);
            } else {
                let tk = settings::current_theme();
                draw_rr(&mut img, r.0, r.1, r.2 - r.0, r.3 - r.1, 10.0 * s, Some(tk.btn2_fill), Some(tk.btn2_line), 1.0);
                draw_mm(&mut img, &self.tr, label, (r.0 + r.2) / 2.0, (r.1 + r.3) / 2.0, &f_body, tk.btn2_ink);
            }
        }

        let tk = settings::current_theme();
        draw_close_btn(&mut img, (rects[5].0 + rects[5].2) / 2.0, (rects[5].1 + rects[5].3) / 2.0, close_d, self.close_hot, &tk);
        if self.press_spring.active() {
            let sc = self.press_spring.scale("test_btn");
            if (sc - 1.0).abs() >= 0.002 {
                let r = rects[6];
                crate::dialogs::press_img_patch(&mut img, &[(r.0 - 2.0, r.1 - 2.0, r.2 + 2.0, r.3 + 2.0, sc)]);
            }
        }
        self.surf.present(&img, self.surf.x, self.surf.y);
        self.dirty = false;
    }
}
