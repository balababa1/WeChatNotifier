//! UIA 探针：识别窗口 UIA 类名、定位「进入微信」按钮。
//!
//! 与 Python `wxlogin_core.py` 对齐：
//! - `uia_class(hwnd)` ← `ControlFromHandle(hwnd).ClassName`
//! - `find_login_button(hwnd)` ← `ButtonControl(Name="进入微信", searchFromControl=root)`：
//!   必须是 Button 控件类型、名称精确相等、`IsEnabled` 为真、`IsOffscreen` 为假，矩形宽高均 >0；
//! - 点击不在 UIA 层做 Invoke（Python `run()` 统一走 `win::post_click` 坐标消息），
//!   `invoke()` 仅保留供诊断备用。

use crate::consts::{BTN_NAME, UIA_BUTTON_CONTROL_TYPE};
use windows::core::BSTR;
use windows::Win32::Foundation::{HWND, RECT};
use windows::Win32::System::Com::{
    CoCreateInstance, CoInitializeEx, CoUninitialize, CLSCTX_INPROC_SERVER, COINIT_MULTITHREADED,
};
use windows::Win32::UI::Accessibility::{
    CUIAutomation, IUIAutomation, IUIAutomationElement, IUIAutomationInvokePattern,
    IUIAutomationLegacyIAccessiblePattern, TreeScope_Descendants, UIA_InvokePatternId,
    UIA_LegacyIAccessiblePatternId,
};

/// 定位到的登录按钮。
pub struct Btn {
    pub name: String,
    pub rect: (i32, i32, i32, i32),
    /// 屏幕物理中心坐标（`(left+right)/2, (top+bottom)/2`），交给 `win::post_click` 换算客户区。
    pub center: (i32, i32),
    el: IUIAutomationElement,
}

impl Btn {
    pub fn size(&self) -> (i32, i32) {
        (self.rect.2 - self.rect.0, self.rect.3 - self.rect.1)
    }
}

pub struct Probe {
    uia: Option<IUIAutomation>,
    owns_com: bool,
}

impl Drop for Probe {
    fn drop(&mut self) {
        // 先释放 UIA 接口指针，再 CoUninitialize。
        drop(self.uia.take());
        if self.owns_com {
            unsafe { CoUninitialize() };
        }
    }
}

fn hwnd_of(h: isize) -> HWND {
    HWND(h as *mut core::ffi::c_void)
}

fn rect_tuple(r: &RECT) -> (i32, i32, i32, i32) {
    (r.left, r.top, r.right, r.bottom)
}

fn bstr_to_string(b: &BSTR) -> String {
    b.display().to_string()
}

impl Probe {
    /// 建立 UIA 实例。当前线程以 MTA 初始化 COM；若线程已是 STA 则不接管反初始化。
    pub fn new() -> Option<Probe> {
        unsafe {
            let owns = CoInitializeEx(None, COINIT_MULTITHREADED).is_ok();
            match CoCreateInstance(&CUIAutomation, None, CLSCTX_INPROC_SERVER) {
                Ok(uia) => Some(Probe { uia: Some(uia), owns_com: owns }),
                Err(_) => {
                    if owns {
                        CoUninitialize();
                    }
                    None
                }
            }
        }
    }

    fn raw(&self) -> Option<&IUIAutomation> {
        self.uia.as_ref()
    }

    fn element_from_handle(&self, hwnd: isize) -> Option<IUIAutomationElement> {
        unsafe { self.raw()?.ElementFromHandle(hwnd_of(hwnd)) }.ok()
    }

    /// 该窗口的 UIA 类名（`mmui::LoginWindow` 之类）。
    pub fn uia_class(&self, hwnd: isize) -> Option<String> {
        let el = self.element_from_handle(hwnd)?;
        let name = unsafe { el.CurrentClassName() }.ok()?;
        let s = bstr_to_string(&name);
        if s.is_empty() { None } else { Some(s) }
    }

    /// 窗口标题（诊断用）。
    pub fn uia_name(&self, hwnd: isize) -> Option<String> {
        let el = self.element_from_handle(hwnd)?;
        Some(unsafe { el.CurrentName() }.map(|b| bstr_to_string(&b)).unwrap_or_default())
    }

    /// 在窗口里找 Name=`进入微信` 的可用 Button，返回其屏幕矩形与屏幕中心点。
    pub fn find_login_button(&self, hwnd: isize) -> Option<Btn> {
        let root = self.element_from_handle(hwnd)?;
        let uia = self.raw()?;
        let cond = unsafe { uia.CreateTrueCondition() }.ok()?;
        let arr = unsafe { root.FindAll(TreeScope_Descendants, &cond) }.ok()?;
        let len = unsafe { arr.Length() }.unwrap_or(0);
        for i in 0..len {
            let Ok(el) = (unsafe { arr.GetElement(i) }) else { continue };
            if let Ok(ct) = unsafe { el.CurrentControlType() } {
                if ct.0 != UIA_BUTTON_CONTROL_TYPE as i32 {
                    continue;
                }
            } else {
                continue;
            }
            let name = unsafe { el.CurrentName() }
                .map(|b| bstr_to_string(&b))
                .unwrap_or_default();
            if name != BTN_NAME {
                continue;
            }
            if let Ok(en) = unsafe { el.CurrentIsEnabled() } {
                if !en.as_bool() {
                    continue;
                }
            }
            if let Ok(off) = unsafe { el.CurrentIsOffscreen() } {
                if off.as_bool() {
                    continue;
                }
            }
            let Ok(r) = (unsafe { el.CurrentBoundingRectangle() }) else { continue };
            let rect = rect_tuple(&r);
            if rect.2 <= rect.0 || rect.3 <= rect.1 {
                continue;
            }
            let center = ((rect.0 + rect.2) / 2, (rect.1 + rect.3) / 2);
            return Some(Btn { name, rect, center, el });
        }
        None
    }

    /// 触发按钮（Invoke → LegacyIAccessible.DoDefaultAction）。主流程默认不走这里，
    /// 而是与 Python 原版一致使用 `win::post_click`；保留用于后续诊断扩展。
    pub fn invoke(&self, btn: &Btn) -> bool {
        unsafe {
            if let Ok(p) = btn.el.GetCurrentPatternAs::<IUIAutomationInvokePattern>(UIA_InvokePatternId) {
                if p.Invoke().is_ok() {
                    return true;
                }
            }
            if let Ok(p) = btn.el.GetCurrentPatternAs::<IUIAutomationLegacyIAccessiblePattern>(UIA_LegacyIAccessiblePatternId) {
                if p.DoDefaultAction().is_ok() {
                    return true;
                }
            }
        }
        false
    }

    /// 元素是否仍然存活。
    pub fn alive(&self, btn: &Btn) -> bool {
        unsafe { btn.el.CurrentName() }.is_ok()
    }
}
