//! wc-render：WeChatNotifier 的软件光栅化渲染基座（第一阶段：toast 静态层）。
//!
//! 纯 Rust 依赖（`png` / `windows`），不引入任何 Python 运行时。
//! 通道口径统一为**非预乘 RGBA8888**，与 PIL `RGBA` 内存布局一致，便于逐像素 diff。

pub mod blur;
pub mod canvas;
pub mod color;
pub mod geom;
pub mod glass;
pub mod paint;
pub mod panel;
pub mod panel_controls;
pub mod panel_content;
pub mod text;
pub mod theme;
pub mod toast;

pub use canvas::Canvas;
pub use color::Rgba;
pub use geom::RoundedRect;
pub use glass::{paint_glass, paint_shadow, FrameProfile, HaloProfile};
pub use paint::Fill;
pub use panel::{
    panel_layout_box, render_panel_layer, render_panel_over, PanelLayoutBox, PanelOptions,
};
pub use panel_content::{
    panel_text_items, px_per_pt, render_panel_content_over, render_panel_text_layer, PanelContent,
    TextItem, PANEL_SS,
};
pub use panel_controls::render_panel_controls_layer;
pub use text::{FontSpec, InkBox, TextAnchor, TextRenderer};
pub use toast::{
    render_bg, render_text_layer, render_toast, text_layout_box, toast_static, TextLayoutBox,
    ToastOptions, ToastStatic, ToastTextColors,
};
