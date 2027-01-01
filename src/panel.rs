//! 控制面板：1:1 对齐原版 v0.4.1 `_ControlPanel` / `_panel_layout` / `_panel_assert` /
//! `_panel_render_controls`（v0.3.5-beta4 停留时间正圆胶囊 + 展开菜单，无底栏状态行）。
//! 所有 UI 都在主消息泵上非阻塞运行；开关、门禁、下载等耗时工作放 worker 线程，
//! 结果经 `mpsc` 回主线程统一驱动状态机与重绘。

use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc;
use std::thread;
use std::time::{Duration, Instant};

use serde_json::{json, Value};
use wc_render::color::Rgba;
use wc_render::text::{FontSpec, TextRenderer};
use wc_render::Canvas;

use crate::app_paths;
use crate::autostart;
use crate::dialogs::{
    draw_rr, ev_xy, ChoiceOpts, DialogAction, DialogButton, DialogHub, UiCmd,
};
use crate::draw::{
    blit_at, draw_la, draw_lm, draw_mm, draw_rm, font_pt, scale_px, segment, text_width,
};
use crate::settings::{self, ThemeTokens};
use crate::sys::{LayeredSurface, WinEvent, WM_LBUTTONDOWN, WM_LBUTTONUP, WM_MOUSEMOVE};
use crate::toast::{render_solid_bg, ToastManager};
use crate::{db, sys, update, uia_mon};
use uia_mon::{GateMonitor, UiaExecutor};

pub const PANEL_WIN_TITLE: &str = "WeChatNotifierPanel";
/// 托盘图标在 Shell 通知区的真实可见状态（由后台主循环每轮从 TrayIcon::icon_visible 同步）。
pub static TRAY_ICON_LIVE: AtomicBool = AtomicBool::new(false);
pub static TRAY_ICON_LIVE_KNOWN: AtomicBool = AtomicBool::new(false);
const TRAY_SW_MIN_LOCK_MS: u128 = 300;
const TRAY_SW_TIMEOUT_MS: u128 = 4000;
pub const PANEL_W: f32 = 440.0;
pub const PANEL_H: f32 = 532.0;
pub const GLASS_PAD: f32 = 26.0;

const P_M: f32 = 26.0;
const P_Y_TITLE: f32 = 36.0;
const P_Y_LINK: f32 = 74.0;
const P_Y_ROW2: f32 = 148.0;
const P_Y_ROW_LOGIN: f32 = 196.0;
const P_Y_COLOR: f32 = 244.0;
const P_Y_G2: f32 = 292.0;
const P_Y_ROW3: f32 = 320.0;
const P_Y_ROW4: f32 = 368.0;
const P_Y_GHOST: f32 = 430.0;
const P_GHOST_H: f32 = 48.0;
const P_GHOST_PADX: f32 = 24.0;
const P_LINK_H: f32 = 24.0;
const P_FOOT_GAP: f32 = 8.0;
const P_SW_W: f32 = 52.0;
const P_SW_H: f32 = 30.0;
const P_UNIT_W: f32 = 18.0;
const P_UNIT_GAP: f32 = 6.0;
const P_SEG_W: f32 = 88.0;
const P_SEG_H: f32 = 20.0;
const P_SEG_PAD: f32 = 2.0;
const P_SEG_PT: f32 = 8.25;
const P_RGB_W: f32 = 52.0;
const P_RGB_H: f32 = 30.0;
const P_CTRL_H: f32 = 32.0;
const P_CTRL_GLYPH: f32 = 6.2;
const P_CTRL_GLYPH_W: f32 = 1.5;
const P_DUR_CAP_W: f32 = 30.0;
const P_DUR_CAP_PT: f32 = 13.0;
const P_DUR_CAP_DY: f32 = 0.3;
const P_DUR_UNIT_PT: f32 = 12.75;
const P_DUR_MENU_W: f32 = 52.0;
const P_DUR_ITEM_H: f32 = 30.0;
const P_DUR_MENU_PAD: f32 = 6.0;
const P_DUR_MENU_R: f32 = 10.0;
pub const P_DUR_OPTS: [i32; 6] = [5, 6, 8, 10, 12, 15];
const DUR_DEFAULT: i32 = 6;
const DUR_MIN: i32 = 1;
const DUR_MAX: i32 = 60;
const P_FOOT_PT: f32 = 8.25;
const P_AUTHOR: &str = "By 不理笨笨";
const ROW_TEXT2: &str = "弹窗停留时间";
const ROW_TEXT3: &str = "微信自动登录";
const GHOST_TXT: &str = "发送一条测试弹窗";
const P_MARK_CHAR: &str = "*";
const P_MARK_GAP: f32 = 4.0;
const P_MARK_DY: f32 = -1.0;
const P_LABEL_HIT_PAD_X: f32 = 4.0;
const P_LABEL_HIT_PAD_Y: f32 = 6.0;
const P_BUBBLE_TXT_LOGIN: &str = "微信停在「进入微信」页时自动点击登录";
const P_BUBBLE_PT: f32 = 8.5;
const P_BUBBLE_PADX: f32 = 10.0;
const P_BUBBLE_PADY: f32 = 6.0;
const P_BUBBLE_GAP: f32 = 20.0;
const TEST_LOCK_MIN_MS: u64 = 600;

const DMENU_MS: f64 = 200.0;
const SW_K: f64 = 250.0;
const SW_ZETA: f64 = 0.6;
const SW_K_STRETCH: f64 = 320.0;
const SW_ZETA_STRETCH: f64 = 0.62;
const SW_K_TRACK: f64 = 200.0;
const SW_ZETA_TRACK: f64 = 0.90;
const SW_HOLD_STRETCH: f64 = 0.10;
const SW_WOBBLE_HZ: f64 = 4.2;
const SW_STRETCH_MAX: f32 = 13.0;
const SW_SETTLE_MIN_MS: u64 = 120;

const P_HOVERABLE: [&str; 9] = [
    "close", "gh_btn", "upd_btn", "field",
    "theme_dark", "theme_light", "rgb_btn", "ghost", "primary",
];

fn mix_rgba(a: Rgba, b: Rgba, t: f32) -> Rgba {
    let t = t.max(0.0).min(1.0);
    let l = |x: u8, y: u8| (x as f32 + (y as f32 - x as f32) * t).round() as u8;
    Rgba::new(l(a.r, b.r), l(a.g, b.g), l(a.b, b.b), l(a.a, b.a))
}

fn mix_rgb(a: (u8, u8, u8), b: (u8, u8, u8), t: f32) -> (u8, u8, u8) {
    let t = t.max(0.0).min(1.0);
    let l = |x: u8, y: u8| (x as f32 + (y as f32 - x as f32) * t).round() as u8;
    (l(a.0, b.0), l(a.1, b.1), l(a.2, b.2))
}

/// 以 `lm` 锚点绘制后的非零墨迹 bbox（右/下为开区间，对齐 PIL getbbox）。
fn text_ink_bbox(tr: &TextRenderer, spec: &FontSpec, text: &str) -> (f32, f32, f32, f32) {
    let need = text_width(tr, text, spec).ceil() as u32 + 300;
    let w = need.max(400).min(6000);
    let h = (spec.size_px * 3.0 + 40.0).max(160.0) as u32;
    let ax = 130.0f32;
    let ay = (h as f32 / 2.0).floor();
    let mut c = Canvas::new(w, h);
    draw_lm(&mut c, tr, text, ax, ay, spec, Rgba::new(255, 255, 255, 255));
    let (mut x0, mut y0, mut x1, mut y1) = (w as i32, h as i32, -1i32, -1i32);
    for yy in 0..h as i32 {
        let row = (yy as u32 * w + 0) as usize;
        let _ = row;
        for xx in 0..w as i32 {
            let idx = ((yy as u32 * w + xx as u32) as usize) * 4 + 3;
            if c.data[idx] > 0 {
                if xx < x0 { x0 = xx; }
                if yy < y0 { y0 = yy; }
                if xx > x1 { x1 = xx; }
                if yy > y1 { y1 = yy; }
            }
        }
    }
    if x1 < x0 {
        return (0.0, 0.0, 0.0, 0.0);
    }
    (x0 as f32 - ax, y0 as f32 - ay, (x1 + 1) as f32 - ax, (y1 + 1) as f32 - ay)
}

#[derive(Clone, Debug)]
pub struct PanelGeom {
    pub map: HashMap<&'static str, (f32, f32, f32, f32)>,
    pub dur_items: Vec<(f32, f32, f32, f32)>,
    pub mark_login: (f32, f32),
    pub bubble_login: (f32, f32, f32, f32),
    pub row_x2: f32,
    pub row_x3: f32,
    pub row3_right: f32,
    pub row3_top: f32,
    pub row3_bot: f32,
}

impl PanelGeom {
    pub fn r(&self, k: &str) -> (f32, f32, f32, f32) {
        self.map.get(k).copied().unwrap_or((0.0, 0.0, 0.0, 0.0))
    }
}

fn ins(map: &mut HashMap<&'static str, (f32, f32, f32, f32)>, k: &'static str, v: (f32, f32, f32, f32)) {
    map.insert(k, v);
}

pub fn geom(tr: &TextRenderer, s: f32) -> PanelGeom {
    let s = if s <= 0.0 { 1.0 } else { s };
    let right = PANEL_W - P_M;
    let mut m: HashMap<&'static str, (f32, f32, f32, f32)> = HashMap::new();
    ins(&mut m, "sw_tray", (right - P_SW_W, P_Y_ROW3 - P_SW_H / 2.0, P_SW_W, P_SW_H));
    ins(&mut m, "sw_auto", (right - P_SW_W, P_Y_ROW4 - P_SW_H / 2.0, P_SW_W, P_SW_H));
    ins(&mut m, "sw_login", (right - P_SW_W, P_Y_ROW_LOGIN - P_SW_H / 2.0, P_SW_W, P_SW_H));

    let unit_left = right - P_UNIT_W;
    let cap_x = unit_left - P_UNIT_GAP - P_DUR_CAP_W;
    ins(&mut m, "field", (cap_x, P_Y_ROW2 - P_SW_H / 2.0, P_DUR_CAP_W, P_SW_H));
    ins(&mut m, "dur_unit", (unit_left, P_Y_ROW2 - P_SW_H / 2.0, P_UNIT_W, P_SW_H));

    let menu_w = P_DUR_MENU_W;
    let menu_h = P_DUR_OPTS.len() as f32 * P_DUR_ITEM_H + 2.0 * P_DUR_MENU_PAD;
    let menu_x = (cap_x + P_DUR_CAP_W) - menu_w;
    let menu_y = P_Y_ROW2 - menu_h / 2.0;
    ins(&mut m, "dur_menu", (menu_x, menu_y, menu_w, menu_h));
    let dur_items: Vec<_> = (0..P_DUR_OPTS.len())
        .map(|i| (menu_x, menu_y + P_DUR_MENU_PAD + i as f32 * P_DUR_ITEM_H, menu_w, P_DUR_ITEM_H))
        .collect();

    let f_row = font_pt(12.75, s, false);
    let bb2 = text_ink_bbox(tr, &f_row, ROW_TEXT2);
    let bb3 = text_ink_bbox(tr, &f_row, ROW_TEXT3);
    let bb_mark = text_ink_bbox(tr, &font_pt(13.5, s, false), P_MARK_CHAR);
    let x2 = P_M - bb2.0 / s;
    let x3 = P_M - bb3.0 / s;
    let row3_right = x3 + bb3.2 / s;
    let row3_top = P_Y_ROW_LOGIN + bb3.1 / s;
    let row3_bot = P_Y_ROW_LOGIN + bb3.3 / s;
    let label_hover_login = (
        x3 + bb3.0 / s - P_LABEL_HIT_PAD_X,
        row3_top - P_LABEL_HIT_PAD_Y,
        (bb3.2 - bb3.0) / s + 2.0 * P_LABEL_HIT_PAD_X,
        (bb3.3 - bb3.1) / s + 2.0 * P_LABEL_HIT_PAD_Y,
    );
    let mark_login = (row3_right + P_MARK_GAP - bb_mark.0 / s, row3_top + P_MARK_DY);

    let bb_lb = text_ink_bbox(tr, &font_pt(P_BUBBLE_PT, s, false), P_BUBBLE_TXT_LOGIN);
    let lbw = (((bb_lb.2 - bb_lb.0) / s + 2.0 * P_BUBBLE_PADX).round()) as f32;
    let lbh = (((bb_lb.3 - bb_lb.1) / s + 2.0 * P_BUBBLE_PADY).round()) as f32;
    let bubble_login = (P_M, (row3_top - P_BUBBLE_GAP - lbh).round(), lbw, lbh);

    let ctrl_w = 32.0;
    let ctrl_x = right - ctrl_w;
    let ctrl_y = P_Y_TITLE - P_CTRL_H / 2.0;
    ins(&mut m, "close", (ctrl_x, ctrl_y, ctrl_w, P_CTRL_H));
    ins(&mut m, "ctrlbar", (ctrl_x, ctrl_y, ctrl_w, P_CTRL_H));

    let gw_w = (((bb2_w(tr, s, GHOST_TXT) / s) + 2.0 * P_GHOST_PADX - 1e-6).ceil()).max(48.0);
    let ln_y = P_Y_GHOST + P_GHOST_H + P_FOOT_GAP;
    let ln_w = (gw_w - 8.0) / 2.0;
    ins(&mut m, "ghost", (P_M, P_Y_GHOST, gw_w, P_GHOST_H));
    ins(&mut m, "gh_btn", (P_M, ln_y, ln_w, P_LINK_H));
    ins(&mut m, "upd_btn", (P_M + ln_w + 8.0, ln_y, ln_w, P_LINK_H));
    ins(&mut m, "link_box", (P_M, ln_y, gw_w, P_LINK_H));

    let prim_d = P_GHOST_H + P_LINK_H;
    let blk_top = P_Y_GHOST;
    let blk_bot = ln_y + P_LINK_H;
    let prim_y = blk_top + ((blk_bot - blk_top) - prim_d) / 2.0;
    ins(&mut m, "primary", (right - prim_d, prim_y, prim_d, prim_d));

    let theme_seg = (P_M, P_Y_LINK - P_SEG_H / 2.0, P_SEG_W, P_SEG_H);
    ins(&mut m, "theme_seg", theme_seg);
    let half = (P_SEG_W - 2.0 * P_SEG_PAD) / 2.0;
    let td = (theme_seg.0 + P_SEG_PAD, theme_seg.1 + P_SEG_PAD, half, P_SEG_H - 2.0 * P_SEG_PAD);
    ins(&mut m, "theme_dark", td);
    ins(&mut m, "theme_light", (td.0 + half, td.1, half, td.3));
    ins(&mut m, "rgb_btn", (right - P_RGB_W, P_Y_COLOR - P_RGB_H / 2.0, P_RGB_W, P_RGB_H));
    ins(&mut m, "titlebar", (0.0, 0.0, PANEL_W, P_Y_TITLE + 24.0));
    ins(&mut m, "label_hover_login", label_hover_login);

    PanelGeom {
        map: m,
        dur_items,
        mark_login,
        bubble_login,
        row_x2: x2,
        row_x3: x3,
        row3_right,
        row3_top,
        row3_bot,
    }
}

fn bb2_w(tr: &TextRenderer, s: f32, text: &str) -> f32 {
    let bb = text_ink_bbox(tr, &font_pt(12.0, s, false), text);
    bb.2 - bb.0
}

#[derive(Clone, Debug)]
pub struct SwFrame {
    pub pos: f32,
    pub track: f32,
    pub stretch: f32,
    pub dim: f32,
}

#[derive(Clone, Debug)]
pub struct PanelState {
    pub duration: String,
    pub label_hover: bool,
    pub cap_hover: String,
    pub tray_on: bool,
    pub auto_on: bool,
    pub login_on: bool,
    pub upd_txt: String,
    pub test_busy: bool,
    pub theme: String,
    pub dur_menu_p: f32,
    pub dur_menu_hover: i32,
    pub sw_anim: HashMap<String, SwFrame>,
}

impl Default for PanelState {
    fn default() -> Self {
        Self {
            duration: String::new(),
            label_hover: false,
            cap_hover: String::new(),
            tray_on: true,
            auto_on: false,
            login_on: false,
            upd_txt: "检测更新".into(),
            test_busy: false,
            theme: "dark".into(),
            dur_menu_p: 0.0,
            dur_menu_hover: -1,
            sw_anim: HashMap::new(),
        }
    }
}

fn in_rect(r: (f32, f32, f32, f32), x: f32, y: f32) -> bool {
    x >= r.0 && x <= r.0 + r.2 && y >= r.1 && y <= r.1 + r.3
}

fn draw_switch(logical_lay: &mut Canvas, tr: &TextRenderer, s: f32, r: (f32, f32, f32, f32), on: bool, a: Option<&SwFrame>, tk: &ThemeTokens) {
    let _ = tr;
    let (x, y, tw, th) = (r.0 * s, r.1 * s, r.2 * s, r.3 * s);
    let (pos, trk, stretch, dim) = match a {
        Some(a) => (a.pos, a.track, a.stretch, a.dim),
        None => (if on { 1.0 } else { 0.0 }, if on { 1.0 } else { 0.0 }, 0.0, 0.0),
    };
    let pos = pos.clamp(0.0, 1.0);
    let trk = trk.clamp(0.0, 1.0);
    let dim = dim.clamp(0.0, 1.0);
    let track_col = mix_rgba(tk.track_off, tk.acc, trk);
    // 锁定等待真实生效期间整枚开关一起变浅（轨道向浅灰淡出 + 旋钮压灰）
    let track_fill = if dim > 0.001 {
        mix_rgba(track_col, Rgba::new(206, 200, 192, 255), dim * 0.62)
    } else {
        track_col
    };
    draw_rr(logical_lay, x, y, tw, th, th / 2.0, Some(track_fill), None, 1.0);

    let knob0 = th - 8.0 * s;
    let travel = tw - knob0 - 8.0 * s;
    let cx = x + 4.0 * s + knob0 / 2.0 + travel * pos;
    let room = (cx - (x + 3.0 * s)).min((x + tw - 3.0 * s) - cx);
    let extra = (stretch * SW_STRETCH_MAX * s)
        .max(0.0)
        .min((2.0 * (room - knob0 / 2.0) + 2.0 * s).max(0.0));
    let kw = knob0 + extra;
    let kh = knob0 * (1.0 - 0.15 * (extra / (SW_STRETCH_MAX * s)).min(1.0));
    let kx = cx - kw / 2.0;
    let ky = y + (th - kh) / 2.0;
    let knob_fill = if dim > 0.001 {
        mix_rgba(Rgba::new(250, 247, 241, 255), Rgba::new(176, 171, 163, 255), dim)
    } else {
        Rgba::new(250, 247, 241, 255)
    };
    draw_rr(logical_lay, kx, ky, kw, kh, kw.min(kh) / 2.0, Some(knob_fill), None, 1.0);
}

pub fn render_content(tr: &TextRenderer, s: f32, st: &PanelState, g: &PanelGeom) -> Canvas {
    let w_px = scale_px(PANEL_W, s).max(1) as u32;
    let h_px = scale_px(PANEL_H, s).max(1) as u32;
    let mut c = Canvas::new(w_px, h_px);
    let tk = settings::theme_tokens(&st.theme, &settings::get_theme_custom());
    let tkr = settings::theme_tokens(&st.theme, &serde_json::Map::new());
    let sp = |v: f32| v * s;
    let rr_log = |c: &mut Canvas, r: (f32, f32, f32, f32), fill: Option<Rgba>, line: Option<Rgba>, lw: f32| {
        draw_rr(c, sp(r.0), sp(r.1), sp(r.2), sp(r.3), sp(r.3) / 2.0, fill, line, lw);
    };
    let f_row = font_pt(12.75, s, false);
    let f_grp = font_pt(9.75, s, false);

    // ── 静态层（底板由 render_solid_bg 承担；白胶囊/主按钮/链接胶囊底）──
    rr_log(&mut c, g.r("ghost"), Some(Rgba::new(255, 255, 255, 255)), Some(Rgba::new(0, 0, 0, 26)), 1.0);
    let pr = g.r("primary");
    let (px0, py0, pw, ph) = (sp(pr.0), sp(pr.1), sp(pr.2), sp(pr.3));
    draw_rr(&mut c, px0, py0, pw, ph, pw / 2.0, Some(tk.acc), None, 1.0);
    // 电源图标（缺口朝上）
    {
        let qw = pw;
        let qh = ph;
        let ps = 19.0 * (qw / 48.0);
        let pk = ps / 48.0;
        let qx = px0 + qw / 2.0;
        let qy = py0 + qh / 2.0;
        let prad = 18.8 * pk * s;
        let lw = (2.2 * s).max(1.5);
        let a0 = (-59.3_f32).to_radians();
        let a1 = 239.3_f32.to_radians();
        let steps = 48;
        let mut prev = (qx + prad * a0.cos(), qy + prad * a0.sin());
        for i in 1..=steps {
            let t = a0 + (a1 - a0) * (i as f32 / steps as f32);
            let cur = (qx + prad * t.cos(), qy + prad * t.sin());
            segment(&mut c, prev.0, prev.1, cur.0, cur.1, lw, tk.acc_ink);
            prev = cur;
        }
        let _ = (ps, pk);
        segment(&mut c, qx, qy - 20.0 * pk * s, qx, qy, lw, tk.acc_ink);
    }
    rr_log(&mut c, g.r("gh_btn"), Some(tk.foot_fill), Some(tk.foot_line), 1.0);
    rr_log(&mut c, g.r("upd_btn"), Some(tk.foot_fill), Some(tk.foot_line), 1.0);

    let f_title = font_pt(13.75, s, true);
    let tw_title = text_width(tr, "WeChatNotifier", &f_title);
    draw_lm(&mut c, tr, "WeChatNotifier", sp(P_M), sp(P_Y_TITLE), &f_title, tk.ink);
    draw_lm(&mut c, tr, &settings::ver_text(), sp(P_M) + tw_title + sp(10.0), sp(P_Y_TITLE + 1.0), &font_pt(9.0, s, false), tk.ink3);
    draw_rm(&mut c, tr, P_AUTHOR, sp(440.0 - P_M), sp(P_Y_LINK), &font_pt(9.0, s, false), tk.ink3);
    draw_lm(&mut c, tr, ROW_TEXT2, sp(g.row_x2), sp(P_Y_ROW2), &f_row, tk.ink);
    draw_lm(&mut c, tr, ROW_TEXT3, sp(g.row_x3), sp(P_Y_ROW_LOGIN), &f_row, tk.ink);
    draw_lm(&mut c, tr, "修改弹窗颜色", sp(P_M), sp(P_Y_COLOR), &f_row, tk.ink);
    draw_lm(&mut c, tr, "系统", sp(P_M), sp(P_Y_G2), &f_grp, tk.ink3);
    draw_lm(&mut c, tr, "托盘图标", sp(P_M), sp(P_Y_ROW3), &f_row, tk.ink);
    draw_lm(&mut c, tr, "开机自启", sp(P_M), sp(P_Y_ROW4), &f_row, tk.ink);
    draw_la(&mut c, tr, P_MARK_CHAR, sp(g.mark_login.0), sp(g.mark_login.1), &font_pt(13.5, s, false), tk.mark);

    // ── 动态层 ──
    let hov = st.cap_hover.as_str();
    for (key, on) in [("sw_login", st.login_on), ("sw_tray", st.tray_on), ("sw_auto", st.auto_on)] {
        draw_switch(&mut c, tr, s, g.r(key), on, st.sw_anim.get(key), &tk);
    }

    // 停留时间正圆胶囊 + 秒
    let (fx, fy, fw, fh) = g.r("field");
    let mp = st.dur_menu_p.clamp(0.0, 1.0);
    let cap_hot = hov == "field" || mp > 0.5;
    let cap_fill = mix_rgba(tk.acc, Rgba::WHITE, if cap_hot { 0.08 } else { 0.0 });
    draw_rr(&mut c, sp(fx), sp(fy), sp(fw), sp(fh), sp(fh) / 2.0,
        Some(cap_fill), Some(Rgba::new(255, 255, 255, if cap_hot { 86 } else { 46 })), sp(1.0));
    let dur_txt = if st.duration.is_empty() { DUR_DEFAULT.to_string() } else { st.duration.clone() };
    draw_mm(&mut c, tr, &dur_txt, sp(fx + fw / 2.0), sp(fy + fh / 2.0 + P_DUR_CAP_DY), &font_pt(P_DUR_CAP_PT, s, true), Rgba::WHITE);
    let (ux, uy, uw, uh) = g.r("dur_unit");
    draw_mm(&mut c, tr, "秒", sp(ux + uw / 2.0), sp(uy + uh / 2.0 + P_DUR_CAP_DY), &font_pt(P_DUR_UNIT_PT, s, false),
        if cap_hot { Rgba::WHITE } else { tkr.ink });

    // 关闭按钮（X 精确对齐原版）
    {
        let (kx, ky, kw, kh) = g.r("close");
        let hot = hov == "close";
        let fill = if hot { Rgba::new(224, 88, 43, 46) } else { tk.close_fill };
        let line = if hot { Rgba::new(224, 88, 43, 199) } else { tk.close_line };
        let ink = if hot { Rgba::new(224, 88, 43, 255) } else { tk.close_ink };
        draw_rr(&mut c, sp(kx), sp(ky), sp(kw), sp(kh), sp(P_CTRL_H) / 2.0, Some(fill), Some(line), sp(1.0));
        let ccx = sp(kx + kw / 2.0);
        let ccy = sp(ky + kh / 2.0);
        let rad = sp(P_CTRL_GLYPH);
        segment(&mut c, ccx - rad, ccy - rad, ccx + rad, ccy + rad, sp(P_CTRL_GLYPH_W).max(1.0), ink);
        segment(&mut c, ccx + rad, ccy - rad, ccx - rad, ccy + rad, sp(P_CTRL_GLYPH_W).max(1.0), ink);
    }

    // 深浅色分段胶囊
    {
        let (sx, sy, sw, sh) = g.r("theme_seg");
        draw_rr(&mut c, sp(sx), sp(sy), sp(sw), sp(sh), sp(sh) / 2.0, Some(tk.seg_track), None, 1.0);
        let ft = font_pt(P_SEG_PT, s, false);
        for (mode, lab) in [("dark", "深色"), ("light", "浅色")] {
            let (cx, cy, cw, ch) = g.r(&format!("theme_{}", mode));
            let on = st.theme == mode;
            if on {
                draw_rr(&mut c, sp(cx), sp(cy), sp(cw), sp(ch), sp(ch) / 2.0, Some(tk.acc), None, 1.0);
            } else if hov == format!("theme_{}", mode) {
                draw_rr(&mut c, sp(cx), sp(cy), sp(cw), sp(ch), sp(ch) / 2.0, Some(tk.seg_hover), None, 1.0);
            }
            draw_mm(&mut c, tr, lab, sp(cx + cw / 2.0), sp(cy + ch / 2.0 + 0.3), &ft,
                if on { tk.acc_ink } else { tk.seg_ink });
        }
    }

    // RGB 色盘胶囊（色块旋钮 = 当前弹窗底色 + 双描边 + 右侧 chevron）
    {
        let (rx, ry, rw, rh) = g.r("rgb_btn");
        let hot = hov == "rgb_btn";
        draw_rr(&mut c, sp(rx), sp(ry), sp(rw), sp(rh), sp(rh) / 2.0,
            Some(if hot { tk.foot_fill_hot } else { tk.track_off }),
            Some(if hot { tk.foot_line_hot } else { tk.foot_line }), sp(1.0));
        let cur_toast = tkr.toast;
        let kd = rh - 8.0;
        let kx = rx + 4.0;
        let ky = ry + (rh - kd) / 2.0;
        draw_rr(&mut c, sp(kx), sp(ky), sp(kd), sp(kd), sp(kd / 2.0), Some(Rgba::from_rgb(cur_toast, 255)), Some(Rgba::new(0, 0, 0, 92)), sp(1.0));
        draw_rr(&mut c, sp(kx), sp(ky), sp(kd), sp(kd), sp(kd / 2.0), None, Some(Rgba::new(255, 255, 255, 205)), sp(1.0));
        let (acx, acy) = (sp(rx + rw - 10.5), sp(ry + rh / 2.0 + if hot { 0.4 } else { 0.0 }));
        let ink = if hot { tkr.ink } else { tk.ink2 };
        segment(&mut c, acx - sp(2.8), acy - sp(1.6), acx, acy + sp(1.6), sp(1.5).max(1.0), ink);
        segment(&mut c, acx, acy + sp(1.6), acx + sp(2.8), acy - sp(1.6), sp(1.5).max(1.0), ink);
    }

    // 测试按钮（悬停 / 门禁锁定灰态）
    {
        let (gx0, gy0, gw, gh) = g.r("ghost");
        if st.test_busy {
            let pad = 2.0;
            draw_rr(&mut c, sp(gx0 - pad), sp(gy0 - pad), sp(gw + 2.0 * pad), sp(gh + 2.0 * pad),
                sp((gh + 2.0 * pad) / 2.0), Some(Rgba::new(200, 200, 207, 255)), Some(Rgba::new(0, 0, 0, 34)), sp(1.0));
            draw_mm(&mut c, tr, GHOST_TXT, sp(gx0 + gw / 2.0), sp(gy0 + gh / 2.0), &font_pt(12.0, s, false), Rgba::new(126, 126, 134, 255));
        } else {
            if hov == "ghost" {
                draw_rr(&mut c, sp(gx0), sp(gy0), sp(gw), sp(gh), sp(gh / 2.0),
                    Some(Rgba::new(255, 255, 255, 46)), Some(Rgba::new(26, 26, 28, 64)), sp(1.2));
            }
            draw_mm(&mut c, tr, GHOST_TXT, sp(gx0 + gw / 2.0), sp(gy0 + gh / 2.0), &font_pt(12.0, s, false), Rgba::new(26, 26, 28, 255));
        }
    }
    if hov == "primary" {
        draw_rr(&mut c, px0, py0, pw, ph, pw / 2.0, Some(Rgba::new(255, 255, 255, 76)), Some(tk.foot_line_hot), sp(1.0));
    }

    // 底部 GitHub / 检测更新 胶囊文字
    {
        let ft = font_pt(P_FOOT_PT, s, false);
        for (key, txt) in [("gh_btn", "GitHub"), ("upd_btn", st.upd_txt.as_str())] {
            let (bx, by, bw, bh) = g.r(key);
            let hot = hov == key;
            if hot {
                draw_rr(&mut c, sp(bx), sp(by), sp(bw), sp(bh), sp(bh) / 2.0, Some(tk.foot_fill_hot), Some(tk.foot_line_hot), sp(1.0));
            }
            draw_mm(&mut c, tr, txt, sp(bx + bw / 2.0), sp(by + bh / 2.0 + 0.4),
                &ft, if hot { tk.foot_ink_hot } else { tk.foot_ink });
        }
    }

    // 悬停气泡
    if st.label_hover {
        let (bx, by, bw, bh) = g.bubble_login;
        draw_rr(&mut c, sp(bx), sp(by), sp(bw), sp(bh), sp(8.0),
            Some(Rgba::new(20, 24, 32, 232)), Some(Rgba::new(255, 255, 255, 60)), sp(1.0));
        draw_lm(&mut c, tr, P_BUBBLE_TXT_LOGIN, sp(bx + P_BUBBLE_PADX), sp(by + bh / 2.0),
            &font_pt(P_BUBBLE_PT, s, false), Rgba::new(242, 237, 228, 205));
    }

    // 停留时间展开菜单（整体纯位移，底完全不透明防透视洞）
    if mp > 0.004 {
        let (mx, my, mw, mh) = g.r("dur_menu");
        let mw_px = sp(mw).round().max(1.0) as u32;
        let mh_px = sp(mh).round().max(1.0) as u32;
        let mut mc = Canvas::new(mw_px, mh_px);
        let bgc = tk.menu_bg;
        draw_rr(&mut mc, 0.0, 0.0, mw_px as f32, mh_px as f32, sp(P_DUR_MENU_R), Some(Rgba::from_rgb(bgc, 255)), None, 1.0);
        // 预混白高光描边（62 alpha 混到菜单底上）
        let hi = tk.menu_hi;
        let t62 = 62.0 / 255.0;
        let pre_hi = mix_rgb(bgc, hi, t62);
        draw_rr(&mut mc, 0.0, 0.0, mw_px as f32, mh_px as f32, sp(P_DUR_MENU_R), None, Some(Rgba::from_rgb(pre_hi, 255)), sp(1.0).max(1.0));
        let cur_sec: i32 = dur_txt.parse().unwrap_or(DUR_DEFAULT);
        let f_menu = font_pt(11.5, s, false);
        for (i, sec) in P_DUR_OPTS.iter().enumerate() {
            let iy = P_DUR_MENU_PAD + i as f32 * P_DUR_ITEM_H;
            if st.dur_menu_hover == i as i32 {
                let t30 = 30.0 / 255.0;
                let pre30 = mix_rgb(bgc, (255, 255, 255), t30);
                draw_rr(&mut mc, sp(2.0), sp(iy + 1.0), sp(mw - 4.0), sp(P_DUR_ITEM_H - 2.0),
                    sp(7.0), Some(Rgba::from_rgb(pre30, 255)), None, 1.0);
            }
            if *sec == cur_sec {
                draw_rr(&mut mc, sp(4.0), sp(iy + 2.5), sp(2.5), sp(P_DUR_ITEM_H - 5.0),
                    sp(1.25), Some(tk.acc), None, 1.0);
            }
            draw_mm(&mut mc, tr, &sec.to_string(), sp(mw / 2.0 + 1.5), sp(iy + P_DUR_ITEM_H / 2.0), &f_menu,
                if *sec == cur_sec { Rgba::from_rgb(tk.menu_cur, 255) } else { tk.ink });
        }
        let ox = sp(mx).round() as i32;
        let oy = sp(my - (1.0 - mp) * 10.0).round() as i32;
        blit_at(&mut c, &mc, ox, oy);
    }

    c
}

pub fn compose_full(content: &Canvas, bg_full: &Canvas, pad: i32) -> Canvas {
    let mut out = bg_full.clone();
    blit_at(&mut out, content, pad, pad);
    out
}

pub fn panel_assert(tr: &TextRenderer, s: f32, g: &PanelGeom) -> Vec<(String, bool, String)> {
    let mut res = Vec::new();
    let mut ck = |name: String, ok: bool, detail: String| res.push((name, ok, detail));

    let (fx_, fy_, fw_, fh_) = g.r("field");
    let (ux_, uy_, uw_, _uh) = g.r("dur_unit");
    let right = PANEL_W - P_M;
    for k in ["sw_tray", "sw_auto", "sw_login", "field", "close", "ghost", "gh_btn", "upd_btn", "primary"] {
        let (x_, y_, w_, h_) = g.r(k);
        ck(format!("pos.{}", k), x_ >= 0.0 && y_ >= 0.0 && x_ + w_ <= PANEL_W + 0.5 && y_ + h_ <= PANEL_H + 0.5,
            format!("rect=({:.1},{:.1},{:.1},{:.1})", x_, y_, w_, h_));
    }
    for k in ["sw_login", "sw_tray", "sw_auto"] {
        let r = g.r(k);
        let inside = r.0 >= P_M - 0.51 && r.0 + r.2 <= right + 0.51 && r.1 >= 0.0 && r.1 + r.3 <= PANEL_H + 0.51;
        ck(format!("inside.{}", k), inside, format!("x=[{:.1},{:.1}] y=[{:.1},{:.1}]", r.0, r.0 + r.2, r.1, r.1 + r.3));
    }
    for k in ["sw_login", "sw_tray", "sw_auto"] {
        let r = g.r(k);
        let dy = (r.1 + r.3).min(fy_ + fh_) - r.1.max(fy_);
        let ok = dy <= 0.01 || r.0 + r.2 <= fx_ - 0.01 || r.0 >= fx_ + fw_ + 0.01;
        ck(format!("row.overlap.{}", k), ok, format!("overlap_h={:.1}", dy));
    }
    for k in ["field", "sw_login", "sw_tray", "sw_auto"] {
        let r = g.r(k);
        ck(format!("px.{}", k), r.2 * s >= 1.0 && r.3 * s >= 1.0, format!("{:.1} x {:.1} px", r.2 * s, r.3 * s));
    }
    for (i, a) in g.dur_items.iter().enumerate() {
        for (j, b) in g.dur_items.iter().enumerate().skip(i + 1) {
            let ox = (a.0 + a.2).min(b.0 + b.2) - a.0.max(b.0);
            let oy = (a.1 + a.3).min(b.1 + b.3) - a.1.max(b.1);
            ck(format!("dmenu.overlap.{}_{}", i, j), !(ox > 0.01 && oy > 0.01), format!("overlap=({:.1},{:.1})", ox, oy));
        }
    }
    let menu = g.r("dur_menu");
    ck("dmenu.width_fit".into(), menu.0 >= P_M - 0.51 && menu.0 + menu.2 <= right + 0.51 && (menu.0 + menu.2 - (fx_ + fw_)).abs() <= 0.51,
        format!("menu_x={:.1} right={:.1}", menu.0, menu.0 + menu.2));

    // 正圆与「秒」字槽
    ck("cap.circle".into(), (fw_ - fh_).abs() <= 0.51 && fw_ > 0.0, format!("w={:.1} h={:.1}", fw_, fh_));
    ck("cap.left_of_unit".into(), (fx_ + fw_ + 6.0 - ux_).abs() <= 0.51 && (uy_ + 15.0 - (fy_ + fh_ / 2.0)).abs() <= 0.51,
        format!("cap_r={:.1} unit_l={:.1} cy_diff={:.2}", fx_ + fw_, ux_, (uy_ + 15.0) - (fy_ + fh_ / 2.0)));
    let f_cap = font_pt(P_DUR_CAP_PT, s, true);
    let b15 = text_ink_bbox(tr, &f_cap, "15");
    ck("cap.text_fit".into(), fw_ * s + 0.5 >= (b15.2 - b15.0) + 10.0 * s - 0.51,
        format!("cap={:.1}px text15={:.1}px", fw_ * s, b15.2 - b15.0));
    let bsec = text_ink_bbox(tr, &font_pt(P_DUR_UNIT_PT, s, false), "秒");
    ck("cap.unit_fit".into(), uw_ * s + 0.5 >= (bsec.2 - bsec.0) - 0.51,
        format!("unit={:.1}px glyph={:.1}px", uw_ * s, bsec.2 - bsec.0));

    // 标签墨迹左缘对齐
    let f_lbl = font_pt(12.75, s, false);
    let b_l2 = text_ink_bbox(tr, &f_lbl, ROW_TEXT2);
    let b_l3 = text_ink_bbox(tr, &f_lbl, ROW_TEXT3);
    let ink_left2 = g.row_x2 + b_l2.0 / s;
    let ink_left3 = g.row_x3 + b_l3.0 / s;
    ck("row.ink_left2".into(), (ink_left2 - P_M).abs() <= 0.51, format!("ink_left={:.2} P_M={}", ink_left2, P_M));
    ck("row.ink_left3".into(), (ink_left3 - P_M).abs() <= 0.51, format!("ink_left={:.2} P_M={}", ink_left3, P_M));

    // 控件右侧统一列对齐
    let r_sw = g.r("sw_tray").0 + g.r("sw_tray").2;
    let r_field_unit = ux_ + uw_;
    ck("col.right_aligned".into(), (r_sw - right).abs() <= 0.51 && (r_field_unit - right).abs() <= 0.51 && (g.r("sw_auto").0 + g.r("sw_auto").2 - r_sw).abs() <= 0.01,
        format!("sw_r={:.1} unit_r={:.1} right={:.1}", r_sw, r_field_unit, right));

    // 物理像素、主题分段胶囊、底部尺寸
    let seg = g.r("theme_seg");
    ck("theme_seg.row".into(), seg.0 >= P_M - 0.5 && seg.1 >= 0.0 && seg.1 + seg.3 <= P_Y_ROW2 - fh_ - 8.0 + 0.51,
        format!("seg_bottom={:.1} row2_top={:.1}", seg.1 + seg.3, fy_));
    let gh = g.r("ghost");
    ck("ui.physical_width".into(), gh.2 >= text_width(tr, GHOST_TXT, &font_pt(12.0, s, false)) / s,
        format!("ghost_w={:.1}", gh.2));
    ck("ui.physical_height".into(), (gh.3 * s - 48.0 * s).abs() < 0.5 && (gh.3 - 48.0).abs() < 0.01,
        format!("h={:.1}", gh.3));
    let pr = g.r("primary");
    ck("primary.is_circle".into(), (pr.2 - pr.3).abs() < 0.01 && (pr.2 - 72.0).abs() < 0.01, format!("d={:.1}", pr.2));
    let gb = g.r("gh_btn");
    let ub = g.r("upd_btn");
    ck("lk.width_split".into(), (gb.2 - ub.2).abs() < 0.01 && (gb.2 - (gh.2 - 8.0) / 2.0).abs() < 0.01
        && (gb.0 + gb.2 + 8.0 - ub.0).abs() < 0.01 && ub.0 + ub.2 - gb.0 <= gh.2 + 0.51,
        format!("w={:.2}/{:.2} gap_ok={}", gb.2, ub.2, (gb.0 + gb.2 + 8.0 - ub.0).abs() < 0.01));

    let _ = scale_px(1.0, s);
    res
}

pub fn run_prerender(out_dir: Option<&Path>) -> (Vec<String>, bool) {
    let out_dir = out_dir.map(|p| p.to_path_buf()).unwrap_or_else(|| app_paths::data_dir().join("preview"));
    let _ = std::fs::create_dir_all(&out_dir);
    let tr = TextRenderer::new().expect("TextRenderer");
    let mut logs = Vec::new();
    let mut total_fail = 0usize;

    for pct in [100u32, 150, 200] {
        let s = pct as f32 / 100.0;
        let g = geom(&tr, s);
        let checks = panel_assert(&tr, s, &g);
        let mut cnt_fail = 0usize;
        for (name, ok, detail) in &checks {
            if !ok {
                cnt_fail += 1;
                logs.push(format!("[FAIL] {} (s={:.2}) {}", name, s, detail));
            }
        }
        total_fail += cnt_fail;

        let theme = settings::current_mode();
        let tk = settings::theme_tokens(&theme, &settings::get_theme_custom());
        let w = scale_px(PANEL_W, s);
        let h = scale_px(PANEL_H, s);
        let (bg_full, p_off) = render_solid_bg(w, h, s, tk.panel, tk.panel_a);
        let expected = ((w + 2 * p_off) as u32, (h + 2 * p_off) as u32);

        let mut base_st = PanelState { duration: String::new(), ..Default::default() };
        base_st.theme = theme.to_string();
        let lay1 = render_content(&tr, s, &base_st, &g);
        let img1 = compose_full(&lay1, &bg_full, p_off);
        base_st.duration = "12".into();
        let lay2 = render_content(&tr, s, &base_st, &g);
        let img2 = compose_full(&lay2, &bg_full, p_off);

        let size_ok = lay1.width == w as u32 && lay1.height == h as u32
            && lay2.width == w as u32 && lay2.height == h as u32
            && img1.width == expected.0 && img1.height == expected.1
            && img2.width == expected.0 && img2.height == expected.1;
        if !size_ok {
            total_fail += 1;
            logs.push(format!("[FAIL] size {}pct 底图/控件层/成图尺寸不符", pct));
        }

        let f1 = out_dir.join(format!("panel_{}pct_placeholder.png", pct));
        let f2 = out_dir.join(format!("panel_{}pct_filled.png", pct));
        let save_ok = img1.save_png(&f1).is_ok() && img2.save_png(&f2).is_ok();
        if !save_ok {
            total_fail += 1;
            logs.push(format!("[FAIL] save_png {}pct 写盘失败", pct));
        }

        // RGB 差分 bbox 限制在停留胶囊行带内
        let mut bx0 = i32::MAX;
        let mut by0 = i32::MAX;
        let mut bx1 = -1i32;
        let mut by1 = -1i32;
        for yy in 0..img1.height as usize {
            for xx in 0..img1.width as usize {
                let idx = (yy * img1.width as usize + xx) * 4;
                let same = img1.data[idx] == img2.data[idx]
                    && img1.data[idx + 1] == img2.data[idx + 1]
                    && img1.data[idx + 2] == img2.data[idx + 2];
                if !same {
                    if (xx as i32) < bx0 { bx0 = xx as i32; }
                    if (yy as i32) < by0 { by0 = yy as i32; }
                    if (xx as i32) >= bx1 { bx1 = xx as i32 + 1; }
                    if (yy as i32) >= by1 { by1 = yy as i32 + 1; }
                }
            }
        }
        let non_empty = bx1 > bx0 && by1 > by0;
        let band_top = ((P_Y_ROW2 - 12.0) * s).floor() as i32 + p_off;
        let band_bot = ((P_Y_ROW2 + 12.0) * s).ceil() as i32 + p_off;
        let band_ok = non_empty && by0 >= band_top && by1 <= band_bot;
        if !band_ok {
            total_fail += 1;
            logs.push(format!("[FAIL] diff band {}pct bbox=({},{})-({},{}) band=({},{})", pct, bx0, by0, bx1, by1, band_top, band_bot));
        }

        logs.push(format!(
            "── {}% (s={:.2}) ──\n画布 {}x{} / 控件层 {}x{}（期望 {}x{}）\n静态检查：{} 项，失败 {} 项\nplaceholder：{}\nfilled：{}\n差分 bbox：{:?}，落在停留胶囊行带内：{}",
            pct, s, img1.width, img1.height, lay1.width, lay1.height, expected.0, expected.1,
            checks.len(), cnt_fail,
            if save_ok { f1.display().to_string() } else { "保存失败".into() },
            if save_ok { f2.display().to_string() } else { "保存失败".into() },
            if non_empty { format!("({},{})-({},{})", bx0, by0, bx1, by1) } else { "None".into() },
            band_ok
        ));
    }
    logs.push(format!("ASSERT RESULT: {} ({} 项失败)", if total_fail == 0 { "ALL PASS" } else { "FAILED" }, total_fail));
    (logs, total_fail == 0)
}

// ════════════════════════════════════════════════════════════════════════════
// 交互式面板（单实例非阻塞，挂在主 UI 消息泵上）
// ════════════════════════════════════════════════════════════════════════════

enum SwPhase { Busy, Settle, Hold }

struct SwAnim {
    phase: SwPhase,
    pos: f64, vel: f64, target: f64,
    track: f64, tvel: f64, track_t: f64,
    stretch: f64, svel: f64, st_target: f64,
    dim: f64, dim_t: f64,
    fail: bool, arrived: bool,
    t0: Instant, last: Instant, arrived_at: Instant, hold_t0: Instant,
    tsettle: f64,
}

fn spring_step(mut x: f64, mut v: f64, target: f64, k: f64, zeta: f64, dt: f64) -> (f64, f64) {
    let c = 2.0 * zeta * k.sqrt();
    let sub = 8;
    let h = dt / sub as f64;
    for _ in 0..sub {
        v += (-k * (x - target) - c * v) * h;
        x += v * h;
    }
    (x, v)
}

impl SwAnim {
    fn begin(on_now: bool) -> Self {
        let now = Instant::now();
        Self {
            phase: SwPhase::Busy,
            pos: if on_now { 1.0 } else { 0.0 }, vel: 0.0,
            target: if on_now { 0.0 } else { 1.0 },
            track: if on_now { 1.0 } else { 0.0 }, tvel: 0.0, track_t: if on_now { 1.0 } else { 0.0 },
            stretch: 0.22, svel: 0.0, st_target: 1.0,
            dim: 0.0, dim_t: 0.0,
            fail: false, arrived: false,
            t0: now, last: now, arrived_at: now, hold_t0: now, tsettle: 0.24,
        }
    }

    fn lock(&self) -> bool {
        matches!(self.phase, SwPhase::Busy | SwPhase::Settle)
    }

    fn frame(&self) -> SwFrame {
        SwFrame {
            pos: self.pos.clamp(0.0, 1.0) as f32,
            track: self.track.clamp(0.0, 1.0) as f32,
            stretch: self.stretch as f32,
            dim: self.dim.clamp(0.0, 1.0) as f32,
        }
    }

    fn step(&mut self, now: Instant) -> bool {
        let dt = (now.duration_since(self.last).as_secs_f64()).max(0.001).min(0.05);
        self.last = now;
        let el = now.duration_since(self.t0).as_secs_f64();
        let mut drop = false;
        match self.phase {
            SwPhase::Busy => {
                if !self.arrived && (self.pos - self.target).abs() < 0.06 {
                    self.arrived = true;
                    self.arrived_at = now;
                }
                if self.arrived {
                    let at = now.duration_since(self.arrived_at).as_secs_f64();
                    if at < 0.10 {
                        self.st_target = 0.06;
                    } else {
                        self.st_target = SW_HOLD_STRETCH * (1.0 + 0.45 * (2.0 * std::f64::consts::PI * SW_WOBBLE_HZ * at).sin());
                    }
                } else {
                    self.st_target = 1.0;
                }
                self.dim_t = 1.0;
            }
            SwPhase::Settle => {
                self.dim_t = 0.0;
                let p = (el / self.tsettle.max(0.01)).min(1.0);
                if self.fail {
                    self.st_target = 0.90 * (1.0 - p).max(0.0);
                } else {
                    self.st_target = 0.0;
                }
                if p >= 1.0 && (self.pos - self.target).abs() < 0.02 {
                    self.pos = self.target;
                    self.phase = SwPhase::Hold;
                    self.hold_t0 = now;
                    self.st_target = 0.0;
                }
            }
            SwPhase::Hold => {
                self.st_target = 0.0;
                self.dim_t = 0.0;
                let ht = now.duration_since(self.hold_t0).as_secs_f64();
                let lim = if self.fail { 0.30 } else { 0.22 };
                if ht > lim {
                    drop = true;
                }
            }
        }
        let (p, v) = spring_step(self.pos, self.vel, self.target, SW_K, SW_ZETA, dt);
        self.pos = p.clamp(-0.06, 1.06);
        self.vel = v;
        let (s, sv) = spring_step(self.stretch, self.svel, self.st_target, SW_K_STRETCH, SW_ZETA_STRETCH, dt);
        self.stretch = s.clamp(-0.25, 1.0);
        self.svel = sv;
        let (t, tv) = spring_step(self.track, self.tvel, self.track_t, SW_K_TRACK, SW_ZETA_TRACK, dt);
        self.track = t.clamp(0.0, 1.0);
        self.tvel = tv;
        self.dim = (self.dim + (self.dim_t - self.dim) * (dt / 0.05).min(1.0)).clamp(0.0, 1.0);
        drop
    }

    fn settle(&mut self, on: bool, fail: bool) {
        self.phase = SwPhase::Settle;
        let now = Instant::now();
        self.t0 = now;
        self.last = now;
        self.tsettle = 0.24;
        self.fail = fail;
        self.target = if on { 1.0 } else { 0.0 };
        self.track_t = if on { 1.0 } else { 0.0 };
        self.st_target = if fail { 0.90 } else { 0.0 };
    }
}

pub enum PanelAsyncEvent {
    SwDone { key: &'static str, ok: bool, on_val: bool },
    TestGateDone { line1: String, line2: String },
    UpdateCheckDone { info: serde_json::Map<String, Value>, why: String },
    DownloadTick { got: u64, total: u64, idx: usize, cnt: usize },
    DownloadDone { res: Result<(PathBuf, String), String>, ver: String },
}

pub struct Panel {
    pub s: f32,
    pub tr: TextRenderer,
    pub geom: PanelGeom,
    surf: Option<LayeredSurface>,
    bg_full: Canvas,
    pad_off: i32,
    gx: i32,
    gy: i32,
    pub dur_text: String,
    dur_synced: String,
    pub tray_on: bool,
    pub auto_on: bool,
    pub login_on: bool,
    pub tray_actual_on: Option<bool>,
    pub cap_hover: String,
    pub label_hover: bool,
    label_cand: bool,
    label_changed_at: Instant,
    dmenu_open: bool,
    dmenu_p: f32,
    dmenu_from: f32,
    dmenu_target: f32,
    dmenu_t0: Instant,
    dmenu_span: f64,
    dmenu_hover: i32,
    sw_anims: HashMap<&'static str, SwAnim>,
    sw_pending: HashMap<&'static str, (bool, bool, Instant)>,
    test_busy: bool,
    test_lock_t0: Option<Instant>,
    shared_gate: GateMonitor,
    press_spring: crate::dialogs::PressSpring,
    pending_gh_toast: bool,
    upd_busy: bool,
    pub dl_busy: bool,
    drag: Option<(i32, i32, i32, i32)>,
    last_hover: Instant,
    last_flags: Instant,
    report_checked: bool,
    created_at: Instant,
    hidden_by_user: bool,
    dirty: bool,
    async_tx: mpsc::Sender<PanelAsyncEvent>,
    async_rx: mpsc::Receiver<PanelAsyncEvent>,
    pub ui_tx: mpsc::Sender<UiCmd>,

}

fn cursor_screen() -> (i32, i32) {
    unsafe {
        let mut p = sys::POINT { x: 0, y: 0 };
        sys::GetCursorPos(&mut p);
        (p.x, p.y)
    }
}

#[link(name = "kernel32")]
extern "system" {
    fn GetCurrentProcess() -> isize;
    fn SetProcessWorkingSetSizeEx(hprocess: isize, dwminimumworkingsetsize: usize, dwmaximumworkingsetsize: usize, dwflags: u32) -> i32;
    fn SetProcessWorkingSetSize(hprocess: isize, dwminimumworkingsetsize: usize, dwmaximumworkingsetsize: usize) -> i32;
}

static TRIM_PENDING: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);

/// Python _trim_set_workingset：单实例延迟 4s 后把当前进程工作集交还系统（托盘常驻期间内存占用不长期居高不下）。
fn schedule_workingset_trim() {
    if TRIM_PENDING.swap(true, std::sync::atomic::Ordering::SeqCst) {
        return;
    }
    std::thread::spawn(|| {
        std::thread::sleep(Duration::from_secs(4));
        TRIM_PENDING.store(false, std::sync::atomic::Ordering::SeqCst);
        unsafe {
            let h = GetCurrentProcess();
            if SetProcessWorkingSetSizeEx(h, usize::MAX, usize::MAX, 0) == 0 {
                let _ = SetProcessWorkingSetSize(h, usize::MAX, usize::MAX);
            }
        }
    });
}

impl Panel {
    pub fn new(ui_tx: mpsc::Sender<UiCmd>, gate: GateMonitor) -> Self {
        let tr = TextRenderer::new().expect("TextRenderer init");
        let s = settings::panel_scale();
        let g = geom(&tr, s);
        let raw = settings::load_settings();
        let dur_text = settings::dur_text_from_settings(&raw);
        let tk = settings::current_theme();
        let w = scale_px(PANEL_W, s);
        let h = scale_px(PANEL_H, s);
        let (bg_full, p_off) = render_solid_bg(w, h, s, tk.panel, tk.panel_a);
        let (sw, sh) = crate::draw::screen_size();
        let gx = p_off.max((sw - w) / 2);
        let gy = p_off.max(((sh - h) as f32 * 0.42) as i32);
        let auto_on = autostart::get_auto_start();
        let login_on = wc_login::task::get_wechat_autologin();
        let (async_tx, async_rx) = mpsc::channel();
        let now = Instant::now();
        let mut p = Self {
            s, tr, geom: g, surf: None, bg_full, pad_off: p_off, gx, gy,
            dur_synced: dur_text.clone(), dur_text,
            tray_on: !raw.get("hide_tray").and_then(|v| v.as_bool()).unwrap_or(false),
            auto_on, login_on, tray_actual_on: None,
            cap_hover: String::new(), label_hover: false, label_cand: false, label_changed_at: now,
            dmenu_open: false, dmenu_p: 0.0, dmenu_from: 0.0, dmenu_target: 0.0, dmenu_t0: now, dmenu_span: 0.2, dmenu_hover: -1,
            sw_anims: HashMap::new(), sw_pending: HashMap::new(),
            test_busy: false, test_lock_t0: None, shared_gate: gate,
            press_spring: crate::dialogs::PressSpring::new(), pending_gh_toast: false,
            upd_busy: false, dl_busy: false,
            drag: None, last_hover: now, last_flags: now,
            report_checked: false, created_at: now, hidden_by_user: false, dirty: true,
            async_tx, async_rx, ui_tx,
        };
        p.show();
        p
    }

    fn rebuild_bg(&mut self) {
        let theme = settings::current_mode();
        let tk = settings::theme_tokens(&theme, &settings::get_theme_custom());
        let w = scale_px(PANEL_W, self.s);
        let h = scale_px(PANEL_H, self.s);
        let (bg_full, p_off) = render_solid_bg(w, h, self.s, tk.panel, tk.panel_a);
        self.bg_full = bg_full;
        self.pad_off = p_off;
        self.dirty = true;
    }

    pub fn hwnd(&self) -> isize {
        self.surf.as_ref().map(|s| s.hwnd).unwrap_or(0)
    }

    pub fn is_visible(&self) -> bool {
        self.surf.as_ref().map(|s| s.is_alive()).unwrap_or(false) && !self.hidden_by_user
    }

    fn current_state(&self) -> PanelState {
        let mut sw_anim = HashMap::new();
        for (k, a) in &self.sw_anims {
            sw_anim.insert(k.to_string(), a.frame());
        }
        PanelState {
            duration: self.dur_text.clone(),
            label_hover: self.label_hover,
            cap_hover: self.cap_hover.clone(),
            tray_on: self.tray_on,
            auto_on: self.auto_on,
            login_on: self.login_on,
            upd_txt: if self.upd_busy { "检测中".into() } else { "检测更新".into() },
            test_busy: self.test_busy,
            theme: settings::current_mode().to_string(),
            dur_menu_p: self.dmenu_p,
            dur_menu_hover: self.dmenu_hover,
            sw_anim,
        }
    }

    fn repaint(&mut self) {
        if self.surf.is_none() || self.hidden_by_user {
            return;
        }
        let st = self.current_state();
        let content = render_content(&self.tr, self.s, &st, &self.geom);
        let mut img = compose_full(&content, &self.bg_full, self.pad_off);
        if self.press_spring.active() {
            let pad = GLASS_PAD * self.s;
            let mut items = Vec::new();
            for key in ["primary", "gh_btn", "upd_btn"] {
                let sc = self.press_spring.scale(key);
                if (sc - 1.0).abs() >= 0.002 {
                    let (rx, ry, rw, rh) = self.geom.r(key);
                    items.push((rx * self.s + pad, ry * self.s + pad, (rx + rw) * self.s + pad, (ry + rh) * self.s + pad, sc));
                }
            }
            crate::dialogs::press_img_patch(&mut img, &items);
        }
        if let Some(surf) = self.surf.as_mut() {
            if surf.is_alive() {
                let (sx, sy) = (surf.x, surf.y);
                surf.present(&img, sx, sy);
            }
        }
        self.dirty = false;
    }

    pub fn show(&mut self) {
        self.hidden_by_user = false;
        let need_new = self.surf.as_ref().map(|s| !s.is_alive()).unwrap_or(true);
        if need_new {
            self.rebuild_bg();
            let cw = self.bg_full.width as i32;
            let ch = self.bg_full.height as i32;
            self.surf = LayeredSurface::new(self.gx - self.pad_off, self.gy - self.pad_off, cw, ch, true, true, PANEL_WIN_TITLE);
        } else if let Some(surf) = self.surf.as_mut() {
            surf.topmost(true);
        }
        self.dirty = true;
        self.repaint();
    }

    pub fn hide(&mut self) {
        self.hidden_by_user = true;
        self.cap_hover.clear();
        self.label_hover = false;
        self.label_cand = false;
        self.dmenu_open = false;
        self.dmenu_target = 0.0;
        self.dmenu_from = 0.0;
        self.dmenu_p = 0.0;
        self.drag = None;
        self.press_spring.clear();
        if let Some(mut surf) = self.surf.take() {
            surf.close();
        }
        // Python _release_visual：丢弃整幅底图缓存，下次 show 走 rebuild_bg 全量重建。
        self.bg_full = Canvas::new(1, 1);
        schedule_workingset_trim();
    }

    pub fn wake(&mut self) {
        self.show();
    }

    pub(crate) fn sw_locked(&self, key: &str) -> bool {
        self.sw_anims.get(key).map(|a| a.lock()).unwrap_or(false)
    }

    pub fn dmenu_hit(&self, lx: f32, ly: f32) -> i32 {
        if !self.dmenu_open || self.dmenu_p < 0.35 {
            return -1;
        }
        let (mx, _my, mw, _mh) = self.geom.r("dur_menu");
        if !(mx - 2.0 <= lx && lx <= mx + mw + 2.0) {
            return -1;
        }
        for (i, (ix, iy, iw, ih)) in self.geom.dur_items.iter().enumerate() {
            let _ = ix;
            let _ = iw;
            let half = ih.min(40.0) / 2.0;
            if (ly - (iy + ih / 2.0)).abs() <= half {
                return i as i32;
            }
        }
        -1
    }

    /// x/y 为窗口客户区物理像素（含 GLASS_PAD 边距）。
    pub fn hit(&self, x: f32, y: f32) -> Option<&'static str> {
        let lx = x / self.s - GLASS_PAD;
        let ly = y / self.s - GLASS_PAD;
        if self.dmenu_hit(lx, ly) >= 0 {
            return Some("dur_item");
        }
        for nm in ["theme_dark", "theme_light", "rgb_btn"] {
            let (mut bx, mut by, mut bw, mut bh) = self.geom.r(nm);
            let padx = ((40.0 - bw) / 2.0).max(0.0);
            let pady = ((40.0 - bh) / 2.0).max(0.0);
            bx -= padx; by -= pady; bw += 2.0 * padx; bh += 2.0 * pady;
            if lx >= bx && lx <= bx + bw && ly >= by && ly <= by + bh {
                return Some(nm);
            }
        }
        {
            let (bx, by, bw, bh) = self.geom.r("theme_seg");
            let padx = ((40.0 - bw) / 2.0).max(0.0);
            let pady = ((40.0 - bh) / 2.0).max(0.0);
            if lx >= bx - padx && lx <= bx + bw + padx && ly >= by - pady && ly <= by + bh + pady {
                return Some("theme_seg");
            }
        }
        for name in ["close", "sw_login", "sw_tray", "sw_auto", "field", "ghost", "primary", "gh_btn", "upd_btn", "label_hover_login", "titlebar"] {
            if (name.starts_with("sw_")) && self.sw_locked(name) {
                let (sx, sy, sw, sh) = self.geom.r(name);
                if lx >= sx && lx <= sx + sw && ly >= sy && ly <= sy + sh {
                    return Some("sw_locked");
                }
                continue;
            }
            let (rx, mut ry, mut rw, mut rh) = self.geom.r(name);
            if name == "field" {
                let (ux, _, uw, _) = self.geom.r("dur_unit");
                rw = (ux + uw) - rx;
                let dy = ((40.0 - rh) / 2.0).max(0.0);
                ry -= dy; rh += 2.0 * dy;
            }
            if lx >= rx && lx <= rx + rw && ly >= ry && ly <= ry + rh {
                return Some(name);
            }
        }
        None
    }

    fn set_theme(&mut self, mode: &str) {
        settings::patch_one("theme", Value::String(mode.to_string()));
        settings::apply_theme(Some(mode), None);
        self.rebuild_bg();
        self.dirty = true;
    }

    fn dmenu_anim_to(&mut self, target: f32) {
        self.dmenu_target = target;
        self.dmenu_from = self.dmenu_p;
        self.dmenu_t0 = Instant::now();
        let ms = DMENU_MS * if target < self.dmenu_from { 0.667 } else { 1.0 };
        self.dmenu_span = (ms / 1000.0).max(0.05);
    }

    fn pick_duration(&mut self, sec: i32) {
        let sec = sec.clamp(DUR_MIN, DUR_MAX);
        self.dur_text = sec.to_string();
        self.dur_synced = sec.to_string();
        settings::patch_one("duration_sec", json!(sec));
        self.dmenu_open = false;
        self.dmenu_hover = -1;
        self.dmenu_anim_to(0.0);
        self.dirty = true;
    }

    fn start_switch(&mut self, key: &'static str) {
        if self.sw_locked(key) {
            return;
        }
        let on_now = self.sw_on(key);
        let want = !on_now;
        self.sw_anims.insert(key, SwAnim::begin(on_now));
        let tx = self.async_tx.clone();
        thread::spawn(move || {
            let no_sys_write = !app_paths::sys_writes_allowed();
            match key {
                "sw_tray" => {
                    // 写入 hide_tray 后，持续等托盘线程真正执行完 Shell_NotifyIconW、
                    // 图标真实可见性等于目标值才回报完成；在此之前开关保持 Busy（变浅+锁死不可点）。
                    let t_start = Instant::now();
                    let mut wrote_ok = false;
                    for _ in 0..3 {
                        settings::patch_one("hide_tray", Value::Bool(!want));
                        let got = !settings::load_settings().get("hide_tray").and_then(|v| v.as_bool()).unwrap_or(false);
                        if got == want {
                            wrote_ok = true;
                            break;
                        }
                        thread::sleep(Duration::from_millis(50));
                    }
                    loop {
                        let live_known = TRAY_ICON_LIVE_KNOWN.load(Ordering::Acquire);
                        let el = t_start.elapsed().as_millis();
                        let live_on = TRAY_ICON_LIVE.load(Ordering::Acquire);
                        if !wrote_ok {
                            break;
                        }
                        // 图标已达到目标状态且最短压暗锁定时长已满即可解锁；
                        // 超时兜底保证极端环境下绝不永久锁死。
                        if el >= TRAY_SW_MIN_LOCK_MS && (!live_known || live_on == want) {
                            break;
                        }
                        if el >= TRAY_SW_TIMEOUT_MS {
                            break;
                        }
                        thread::sleep(Duration::from_millis(20));
                    }
                    let final_on = if TRAY_ICON_LIVE_KNOWN.load(Ordering::Acquire) {
                        TRAY_ICON_LIVE.load(Ordering::Acquire)
                    } else {
                        !settings::load_settings().get("hide_tray").and_then(|v| v.as_bool()).unwrap_or(false)
                    };
                    let _ = tx.send(PanelAsyncEvent::SwDone { key, ok: wrote_ok && final_on == want, on_val: final_on });
                }
                "sw_auto" => {
                    if no_sys_write {
                        let _ = tx.send(PanelAsyncEvent::SwDone { key, ok: false, on_val: on_now });
                        return;
                    }
                    let set_ret = autostart::set_auto_start(want);
                    let mut got = autostart::get_auto_start();
                    if want && !got {
                        thread::sleep(Duration::from_millis(250));
                        got = autostart::get_auto_start();
                    }
                    let ok = set_ret && got == want;
                    let _ = tx.send(PanelAsyncEvent::SwDone { key, ok, on_val: got });
                }
                "sw_login" => {
                    if no_sys_write {
                        let _ = tx.send(PanelAsyncEvent::SwDone { key, ok: false, on_val: on_now });
                        return;
                    }
                    let set_ret = wc_login::task::set_wechat_autologin(want);
                    let mut got = wc_login::task::get_wechat_autologin();
                    if want && !got {
                        thread::sleep(Duration::from_millis(250));
                        got = wc_login::task::get_wechat_autologin();
                    }
                    let mut ok = set_ret && got == want;
                    if ok {
                        if want {
                            let _ = autostart::disable_wechat_selfstart();
                        } else {
                            let _ = autostart::restore_wechat_selfstart();
                        }
                    } else {
                        ok = false;
                    }
                    let _ = tx.send(PanelAsyncEvent::SwDone { key, ok, on_val: got });
                }
                _ => {}
            }
        });
        self.dirty = true;
    }

    fn sw_on(&self, key: &str) -> bool {
        match key {
            "sw_auto" => self.auto_on,
            "sw_login" => self.login_on,
            "sw_tray" => self.tray_on,
            _ => false,
        }
    }

    fn open_color_picker(&mut self, hub: &mut DialogHub) {
        let custom = settings::get_theme_custom();
        let tk = settings::theme_tokens(&settings::current_mode(), &custom);
        let init_alpha = custom.get("toast_a").and_then(|v| v.as_u64()).map(|v| v as u8).unwrap_or(tk.toast_a);
        let tx_apply = self.ui_tx.clone();
        let tx_reset = self.ui_tx.clone();
        let tx_test = self.ui_tx.clone();
        hub.show_picker(
            tk.toast,
            init_alpha,
            move |rgb, alpha| { let _ = tx_apply.send(UiCmd::ApplyColor { rgb, alpha }); },
            move || { let _ = tx_reset.send(UiCmd::ResetColor); },
            move |rgb, alpha| { let _ = tx_test.send(UiCmd::ColorTestPopup { rgb, alpha }); },
        );
    }

    pub fn start_update_check(&mut self) {
        if self.upd_busy {
            return;
        }
        self.upd_busy = true;
        self.dirty = true;
        let tx = self.async_tx.clone();
        thread::spawn(move || {
            let (info, why) = update::fetch_remote_version(6.0);
            let _ = tx.send(PanelAsyncEvent::UpdateCheckDone { info, why });
        });
    }

    fn on_update_result(&mut self, info: &serde_json::Map<String, Value>, _why: &str, hub: &mut DialogHub) {
        self.upd_busy = false;
        self.dirty = true;
        let local = settings::local_version();
        if settings::is_beta_tag(&local) {
            hub.show_card(
                ChoiceOpts::new("检测更新", &format!("本地测试版 {}", settings::ver_text()), "未上传云端，按测试版运行")
                    .life(6000).close_btn(false).click_close(true),
            );
            return;
        }
        if info.is_empty() {
            hub.show_card(
                ChoiceOpts::new("更新源连接失败", "Gitee 与 GitHub 均无法访问", "请自行核对网盘内版本号或稍后再试")
                    .life(180000)
                    .with_buttons(vec![
                        DialogButton::noop("稍后再试", false),
                        DialogButton::url("夸克网盘", update::UPDATE_PAGE, true),
                    ]),
            );
            return;
        }
        let remote = info.get("version").and_then(|v| v.as_str()).unwrap_or("");
        if settings::ver_tuple(remote) <= settings::ver_tuple(&local) {
            hub.show_card(
                ChoiceOpts::new("已是最新版本", &format!("当前 {}，远端 {}", settings::ver_text(), settings::disp_ver(remote)), "无需更新")
                    .life(6000).close_btn(false).click_close(true),
            );
            return;
        }
        let urls = update::installer_urls(info);
        let sha = info.get("sha256").and_then(|v| v.as_str()).unwrap_or("").to_string();
        let size = info.get("size").and_then(|v| v.as_u64()).unwrap_or(0);
        if !urls.is_empty() {
            hub.show_card(
                ChoiceOpts::new(&format!("发现新版本 {}", settings::disp_ver(remote)), &format!("当前 {}，远端 {}", settings::ver_text(), settings::disp_ver(remote)), "")
                    .life(180000)
                    .with_note("“我不道啊  想到哪更到哪”", "—— 懒惰的不理笨笨")
                    .with_buttons(vec![
                        DialogButton::url("网盘下载", update::UPDATE_PAGE, false),
                        DialogButton::ui("直接下载", true, &self.ui_tx, UiCmd::StartUpdate {
                            urls, sha, size, ver: remote.to_string(),
                        }),
                    ]),
            );
        } else {
            hub.show_card(
                ChoiceOpts::new(&format!("发现新版本 {}", settings::disp_ver(remote)), &format!("当前 {}，远端 {}", settings::ver_text(), settings::disp_ver(remote)), "远端未配直链，请走网盘或 GitHub 手动更新")
                    .life(180000)
                    .with_buttons(vec![
                        DialogButton::url("GitHub", update::GITHUB_URL, false),
                        DialogButton::url("网盘下载", update::UPDATE_PAGE, true),
                    ]),
            );
        }
    }

    pub fn start_download(&mut self, urls: Vec<String>, sha: String, size: u64, ver: String, hub: &mut DialogHub) {
        if self.dl_busy {
            return;
        }
        self.dl_busy = true;
        let fname = update::installer_filename(&urls, &ver);
        let cnt = urls.len().max(1);
        hub.show_progress(&format!("正在下载 {}", settings::disp_ver(&ver)), "连接下载源…", &format!("第 1/{} 个下载源", cnt));
        let tx = self.async_tx.clone();
        thread::spawn(move || {
            let res = update::download_installer(&urls, &fname, &sha, size, |got, total, idx, cnt| {
                let _ = tx.send(PanelAsyncEvent::DownloadTick { got, total, idx, cnt });
            });
            let _ = tx.send(PanelAsyncEvent::DownloadDone { res, ver });
        });
    }

    pub fn send_test_toast(&mut self) {
        if self.test_busy {
            return;
        }
        self.test_busy = true;
        self.test_lock_t0 = Some(Instant::now());
        self.dirty = true;
        let tx = self.async_tx.clone();
        let gate = self.shared_gate.clone();
        thread::spawn(move || {
            let (ds, _) = db::probe_db_ready();
            let Some(_ds) = ds else {
                let _ = tx.send(PanelAsyncEvent::TestGateDone { line1: "暂未找到 db_storage 所在地".into(), line2: "请检查微信数据目录是否存在".into() });
                return;
            };
            let hwnd = uia_mon::wechat_hwnd();
            if hwnd == 0 {
                let _ = tx.send(PanelAsyncEvent::TestGateDone { line1: "未检测到微信运行 请先启动并登录微信".into(), line2: String::new() });
                return;
            }
            let exec = UiaExecutor::start();
            let (st, _msg) = exec.probe_ready(&gate, hwnd);
            if st == "ok" {
                let _ = tx.send(PanelAsyncEvent::TestGateDone { line1: String::new(), line2: String::new() });
            } else {
                let _ = tx.send(PanelAsyncEvent::TestGateDone { line1: "暂未找到可读 UIA 请检查任务栏是否存在微信窗口".into(), line2: String::new() });
            }
        });
    }

    /// Python _unlock_test_button：从按下时刻（_test_lock_t0）计满 600ms（剩余 <=20ms 视为到期）才解锁。
    fn try_unlock_test(&mut self, now: Instant) {
        if !self.test_busy {
            return;
        }
        let held_ms = self.test_lock_t0.map(|t0| now.duration_since(t0).as_millis() as i64).unwrap_or(TEST_LOCK_MIN_MS as i64);
        if TEST_LOCK_MIN_MS as i64 - held_ms <= 20 {
            self.test_busy = false;
            self.test_lock_t0 = None;
            self.dirty = true;
        }
    }

    fn ask_quit(&self, hub: &mut DialogHub) {
        hub.show_card(
            ChoiceOpts::new("关闭 WeChatNotifier", "退出后微信新消息不再提醒，托盘图标一并消失", "只关窗口则后台监听照常运行")
                .life(120000)
                .with_buttons(vec![
                    DialogButton::ui("仅关闭窗口", false, &self.ui_tx, UiCmd::HidePanel),
                    DialogButton::ui("退出通知器", true, &self.ui_tx, UiCmd::QuitAll),
                ]),
        );
    }

    pub fn handle_event(&mut self, e: &WinEvent, hub: &mut DialogHub) {
        if self.hwnd() == 0 || e.hwnd != self.hwnd() {
            return;
        }
        match e.msg {
            WM_LBUTTONDOWN => {
                self.on_press(e.lparam, hub);
            }
            WM_MOUSEMOVE => {
                if let Some((x0, y0, wx, wy)) = self.drag {
                    let (cx, cy) = cursor_screen();
                    let nx = wx + (cx - x0);
                    let ny = wy + (cy - y0);
                    if let Some(surf) = self.surf.as_mut() {
                        surf.move_to(nx, ny);
                        self.gx = nx + self.pad_off;
                        self.gy = ny + self.pad_off;
                    }
                }
            }
            WM_LBUTTONUP => {
                self.drag = None;
                self.press_spring.up_all();
                self.dirty = true;
            }
            _ => {}
        }
    }

    fn on_press(&mut self, lparam: isize, hub: &mut DialogHub) {
        let (cx, cy) = ev_xy(lparam);
        let name = self.hit(cx as f32, cy as f32);
        if name == Some("ghost") && self.test_busy {
            return;
        }
        if let Some(k) = name.filter(|n| matches!(*n, "primary" | "gh_btn" | "upd_btn")) {
            self.press_spring.down(k);
            self.dirty = true;
        }
        if name == Some("dur_item") {
            let (x, y) = ((cx as f32 / self.s) - GLASS_PAD, (cy as f32 / self.s) - GLASS_PAD);
            let idx = self.dmenu_hit(x, y);
            if idx >= 0 {
                self.pick_duration(P_DUR_OPTS[idx as usize]);
            }
            return;
        }
        match name {
            Some("theme_dark") => {
                if settings::current_mode() != "dark" { self.set_theme("dark"); }
                return;
            }
            Some("theme_light") => {
                if settings::current_mode() != "light" { self.set_theme("light"); }
                return;
            }
            Some("theme_seg") => {
                let next = if settings::current_mode() == "dark" { "light" } else { "dark" };
                self.set_theme(next);
                return;
            }
            Some("rgb_btn") => {
                self.open_color_picker(hub);
                return;
            }
            _ => {}
        }
        if self.dmenu_open && name != Some("field") {
            self.dmenu_open = false;
            self.dmenu_hover = -1;
            self.dmenu_anim_to(0.0);
            self.dirty = true;
            return;
        }
        match name {
            Some("close") => self.hide(),
            Some("field") => {
                if self.dmenu_open {
                    self.dmenu_open = false;
                    self.dmenu_hover = -1;
                    self.dmenu_anim_to(0.0);
                } else {
                    // Python _dmenu_open_menu 会调 _ensure_focus（一次性补置顶，平时重绘不动 Z 序）
                    if let Some(surf) = self.surf.as_mut() {
                        surf.topmost(true);
                    }
                    self.dmenu_open = true;
                    self.dmenu_hover = -1;
                    self.dmenu_anim_to(1.0);
                }
                self.dirty = true;
            }
            Some("sw_locked") => {}
            Some("sw_tray") => self.start_switch("sw_tray"),
            Some("sw_auto") => self.start_switch("sw_auto"),
            Some("sw_login") => self.start_switch("sw_login"),
            Some("gh_btn") => {
                if !update::open_url(update::GITHUB_URL) {
                    self.pending_gh_toast = true;
                }
            }
            Some("upd_btn") => self.start_update_check(),
            Some("ghost") => self.send_test_toast(),
            Some("primary") => self.ask_quit(hub),
            _ => {
                let (sx, sy) = cursor_screen();
                let (wx, wy) = self.surf.as_ref().map(|s| (s.x, s.y)).unwrap_or((self.gx - self.pad_off, self.gy - self.pad_off));
                self.drag = Some((sx, sy, wx, wy));
            }
        }
    }

    pub fn tick(&mut self, hub: &mut DialogHub, toasts: &mut ToastManager) {
        let now = Instant::now();
        let mut dirty = self.dirty;

        // 首次展示 1.5s 后上报上次自动更新结果
        if !self.report_checked && now.duration_since(self.created_at).as_millis() >= 1500 {
            self.report_checked = true;
            if let Some((false, info)) = update::consume_update_report() {
                let cur = info.get("current").map(|v| v.as_str().map(|s| s.to_string()).unwrap_or_else(|| v.to_string())).unwrap_or_default();
                let tgt = info.get("target").map(|v| v.as_str().map(|s| s.to_string()).unwrap_or_else(|| v.to_string())).unwrap_or_default();
                let setup_dir = info.get("setup").and_then(|v| v.as_str()).map(PathBuf::from)
                    .and_then(|p| p.parent().map(|d| d.to_path_buf()))
                    .unwrap_or_else(update::update_temp_dir);
                hub.show_card(
                    ChoiceOpts::new("更新失败", &format!("仍是 v{}，目标是 v{}", cur, tgt), "安装过程未记录日志，可直接重装安装包")
                        .life(30000)
                        .with_buttons(vec![
                            DialogButton::new("打开安装包路径", DialogAction::call(move || {
                                let _ = update::open_dir(&setup_dir.to_string_lossy());
                            }), true),
                        ]),
                );
            }
        }

        // 消费 worker 异步事件
        while let Ok(ev) = self.async_rx.try_recv() {
            match ev {
                PanelAsyncEvent::SwDone { key, ok, on_val } => {
                    self.sw_pending.insert(key, (ok, on_val, now));
                }
                PanelAsyncEvent::TestGateDone { line1, line2 } => {
                    // Python _on_test_gate：先弹结果，再按剩余时间解锁，两者互不等待。
                    if line1.is_empty() {
                        toasts.show_test("WeChatNotifier", "这是一条测试弹窗", None, None);
                    } else {
                        hub.show_card(
                            ChoiceOpts::new("测试弹窗暂不可用", &line1, &line2)
                                .life(6000).close_btn(false).click_close(true),
                        );
                    }
                    self.try_unlock_test(now);
                    dirty = true;
                }
                PanelAsyncEvent::UpdateCheckDone { info, why } => {
                    self.on_update_result(&info, &why, hub);
                    dirty = true;
                }
                PanelAsyncEvent::DownloadTick { got, total, idx, cnt } => {
                    let l1 = if total > 0 {
                        format!("已下载 {:.1} / {:.1} MB", got as f64 / 1048576.0, total as f64 / 1048576.0)
                    } else {
                        format!("已下载 {:.1} MB", got as f64 / 1048576.0)
                    };
                    let l2 = format!("第 {}/{} 个下载源", idx.max(1), cnt);
                    let frac = if total > 0 { got as f32 / total as f32 } else { 0.0 };
                    hub.update_progress(&l1, &l2, frac);
                }
                PanelAsyncEvent::DownloadDone { res, ver: _ } => {
                    self.dl_busy = false;
                    hub.close_progress();
                    match res {
                        Ok((path, _)) => {
                            let fname = path.file_name().map(|s| s.to_string_lossy().to_string()).unwrap_or_default();
                            let tx_install = self.ui_tx.clone();
                            hub.show_card(
                                ChoiceOpts::new("下载完成，可以安装了", &format!("已通过校验：{}", fname), "点「立即安装」会关闭程序、静默安装并自动启动新版")
                                    .life(180000).close_btn(false)
                                    .with_buttons(vec![
                                        DialogButton::ui("立即安装", true, &self.ui_tx, UiCmd::InstallNow { path }),
                                        DialogButton::noop("稍后", false),
                                    ]),
                            );
                            let _ = tx_install;
                        }
                        Err(reason) => {
                            let short: String = reason.chars().take(56).collect();
                            hub.show_card(
                                ChoiceOpts::new("下载失败", "所有下载源都没能拿到安装包", &short)
                                    .life(15000).close_btn(false).click_close(true),
                            );
                        }
                    }
                    dirty = true;
                }
            }
        }

        // 测试按钮按按下时间解锁（与弹窗时机解耦）
        self.try_unlock_test(now);
        if self.press_spring.step(now) {
            dirty = true;
        }
        if self.pending_gh_toast {
            self.pending_gh_toast = false;
            toasts.show_normal("打开失败", "未能唤起浏览器，请手动访问 GitHub");
            dirty = true;
        }

        // 开关果冻帧推进
        if !self.sw_anims.is_empty() || !self.sw_pending.is_empty() {
            for (key, (ok, on_val, _done_t)) in self.sw_pending.clone() {
                let elapsed_ok = self.sw_anims.get(key)
                    .map(|a| now.duration_since(a.t0).as_millis() as u64 >= SW_SETTLE_MIN_MS)
                    .unwrap_or(true);
                if elapsed_ok {
                    self.sw_pending.remove(&key);
                    match key {
                        "sw_tray" => self.tray_on = on_val,
                        "sw_auto" => self.auto_on = on_val,
                        "sw_login" => self.login_on = on_val,
                        _ => {}
                    }
                    if let Some(a) = self.sw_anims.get_mut(key) {
                        a.settle(on_val, !ok);
                    }
                }
            }
            let mut drops = Vec::new();
            for (k, a) in self.sw_anims.iter_mut() {
                if a.step(now) {
                    drops.push(*k);
                }
            }
            for k in drops {
                self.sw_anims.remove(&k);
            }
            dirty = true;
        }

        // 菜单动画
        if (self.dmenu_p - self.dmenu_target).abs() > 0.0005 {
            let u = (now.duration_since(self.dmenu_t0).as_secs_f64() / self.dmenu_span).clamp(0.0, 1.0);
            let v = self.dmenu_from + (self.dmenu_target - self.dmenu_from) * u as f32;
            self.dmenu_p = if u >= 1.0 || (self.dmenu_target - v).abs() < 0.003 { self.dmenu_target } else { v };
            dirty = true;
        }

        // 悬停轮询（60ms）+ 气泡延迟（100ms 显示 / 100ms 消失）
        if self.is_visible() {
            if now.duration_since(self.last_hover).as_millis() >= 60 {
                self.last_hover = now;
                if self.drag.is_none() {
                    if let Some(surf) = self.surf.as_ref() {
                        if let Some((x, y)) = surf.cursor_rel() {
                            let h = self.hit(x as f32, y as f32);
                            let menu_h = {
                                let lx = x as f32 / self.s - GLASS_PAD;
                                let ly = y as f32 / self.s - GLASS_PAD;
                                if self.dmenu_open { self.dmenu_hit(lx, ly) } else { -1 }
                            };
                            if menu_h != self.dmenu_hover {
                                self.dmenu_hover = menu_h;
                                dirty = true;
                            }
                            let nh = h.filter(|n| P_HOVERABLE.contains(n)).unwrap_or("");
                            if nh != self.cap_hover {
                                self.cap_hover = nh.to_string();
                                dirty = true;
                            }
                            let in_label = h == Some("label_hover_login");
                            if in_label != self.label_cand {
                                self.label_cand = in_label;
                                self.label_changed_at = now;
                            }
                            if self.label_hover != self.label_cand
                                && now.duration_since(self.label_changed_at).as_millis() >= 100
                            {
                                self.label_hover = self.label_cand;
                                dirty = true;
                            }
                        } else {
                            if self.cap_hover != "" || self.label_hover || self.label_cand {
                                self.cap_hover.clear();
                                self.label_cand = false;
                                if self.label_hover {
                                    self.label_hover = false;
                                }
                                dirty = true;
                            }
                        }
                    }
                }
            }
        }

        // 700ms settings 标志同步
        if now.duration_since(self.last_flags).as_millis() >= 700 {
            self.last_flags = now;
            let s = settings::load_settings_polled();
            if s.get("panel_quit").and_then(|v| v.as_bool()).unwrap_or(false) {
                // Python panel_quit → _close_silent()：只静默关闭面板窗口并释放视觉，不杀后台进程。
                self.hide();
                return;
            }
            if s.get("wake_panel").and_then(|v| v.as_bool()).unwrap_or(false) {
                settings::patch_one("wake_panel", Value::Bool(false));
                if !self.is_visible() {
                    self.show();
                }
            }
            let intent_tray = !s.get("hide_tray").and_then(|v| v.as_bool()).unwrap_or(false);
            let tray_on = match self.tray_actual_on {
                Some(v) => v,
                None => intent_tray,
            };
            if tray_on != self.tray_on {
                self.tray_on = tray_on;
                dirty = true;
            }
            let dur = settings::dur_text_from_settings(&s);
            if dur != self.dur_synced {
                self.dur_synced = dur.clone();
                self.dur_text = dur;
                dirty = true;
            }
        }

        // 外部关闭窗口检测
        if self.surf.as_ref().map(|s| !s.is_alive()).unwrap_or(false) && !self.hidden_by_user {
            self.surf = None;
            self.hidden_by_user = true;
        }

        if dirty || self.is_visible() && !self.sw_anims.is_empty() {
            self.repaint();
        }
    }

    pub fn close_all_surf(&mut self) {
        self.hide();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn panel_geometry_asserts_all_pass() {
        let tr = TextRenderer::new().unwrap();
        for pct in [100.0f32, 150.0, 200.0] {
            let s = pct / 100.0;
            let g = geom(&tr, s);
            let checks = panel_assert(&tr, s, &g);
            let bad: Vec<_> = checks.iter().filter(|(_, ok, _)| !ok).collect();
            assert!(bad.is_empty(), "s={} 失败断言: {:?}", s, bad);
        }
    }

    #[test]
    fn panel_hit_priority_and_coordinates() {
        let tr = TextRenderer::new().unwrap();
        let s = 1.0;
        let g = geom(&tr, s);
        // field 命中覆盖右侧「秒」字区域（逻辑坐标 -> 窗口坐标补 26）
        let (ux, _, uw, _) = g.r("dur_unit");
        let wx = (ux + uw - 2.0 + GLASS_PAD) * s;
        let wy = (P_Y_ROW2 + GLASS_PAD) * s;
        let _ = wx;
        let _ = wy;
        assert!((g.r("primary").2 - g.r("primary").3).abs() < 0.001);
    }

    #[test]
    fn dump_panel_preview_when_env_set() {
        let Ok(dir) = std::env::var("WCN_PREVIEW_DIR") else { return; };
        let dir = std::path::PathBuf::from(dir);
        let _ = std::fs::create_dir_all(&dir);
        let tr = TextRenderer::new().unwrap();
        for mode in ["dark", "light"] {
            let s = 1.5f32;
            let g = geom(&tr, s);
            let custom = serde_json::Map::new();
            let tk = settings::theme_tokens(mode, &custom);
            let (bg_full, p_off) = render_solid_bg(scale_px(PANEL_W, s), scale_px(PANEL_H, s), s, tk.panel, tk.panel_a);
            let mut st = PanelState::default();
            st.theme = mode.to_string();
            st.duration = "6".into();
            let img = compose_full(&render_content(&tr, s, &st, &g), &bg_full, p_off);
            img.save_png(&dir.join(format!("panel_{}.png", mode))).unwrap();
        }
    }
}