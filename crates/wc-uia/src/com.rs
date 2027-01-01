//! COM / UIAutomation 会话封装。
//!
//! 与原 Python 实现的差异（有意为之）：
//! - 原实现 `import pythoncom` 隐式在当前线程 `CoInitializeEx(APARTMENTTHREADED)`，
//!   因为 tkinter 主线程本身有消息泵，STA 才能正常收发跨进程调用。
//! - Rust 侧探针跑在后台线程，没有消息泵；STA 下跨进程 UIA 调用容易因消息泵缺失
//!   而超时。故这里统一用 `COINIT_MULTITHREADED`（MTA）：UIA 客户端在 MTA 下无需消息泵。
//! - `IUIAutomation` 是 apartment 内的 COM 指针，不可跨 apartment 传递，因此每个线程
//!   各自持有一个 [`Uia`] 实例。

use windows::core::{Error, Result};
use windows::Win32::Foundation::HWND;
use windows::Win32::System::Com::{
    CoCreateInstance, CoInitializeEx, CoUninitialize, CLSCTX_INPROC_SERVER, COINIT_MULTITHREADED,
};
use windows::Win32::UI::Accessibility::{CUIAutomation, IUIAutomation, IUIAutomationElement};

/// 持有 `IUIAutomation` 根对象；Drop 时保证「先释放接口、再反初始化 apartment」。
pub struct Uia {
    automation: Option<IUIAutomation>,
    owns_apartment: bool,
}

impl Uia {
    /// 在当前线程初始化 COM（MTA）并创建 `IUIAutomation` 实例。
    ///
    /// 线程已是 STA 时 `CoInitializeEx` 返回 `RPC_E_CHANGED_MODE`，本轮不接管
    /// 反初始化（否则会把别人初始化的 apartment 拆掉），但 UIA 仍可正常使用。
    pub fn new() -> Result<Self> {
        let owns_apartment = unsafe { CoInitializeEx(None, COINIT_MULTITHREADED).is_ok() };
        let automation: IUIAutomation =
            unsafe { CoCreateInstance(&CUIAutomation, None, CLSCTX_INPROC_SERVER)? };
        Ok(Self {
            automation: Some(automation),
            owns_apartment,
        })
    }

    #[inline]
    pub fn raw(&self) -> &IUIAutomation {
        // new() 之后字段恒为 Some，take() 只在 Drop 里发生。
        self.automation.as_ref().expect("Uia 已释放")
    }

    /// 对应 Python 的 `auto.ControlFromHandle(hwnd)`。
    pub fn element_from_handle(&self, hwnd: isize) -> Result<IUIAutomationElement> {
        unsafe { self.raw().ElementFromHandle(HWND(hwnd as *mut _)) }
    }

    /// 对应 Python 的 `auto.GetRootControl()`。
    pub fn root_element(&self) -> Result<IUIAutomationElement> {
        unsafe { self.raw().GetRootElement() }
    }
}

impl Drop for Uia {
    fn drop(&mut self) {
        // 先释放 UIA 根接口，再 CoUninitialize。
        drop(self.automation.take());
        if self.owns_apartment {
            unsafe { CoUninitialize() };
        }
    }
}

/// 判断错误是否属于「COM 已断开 / 调用被拒绝 / 元素失效」这类需要重建会话的情形。
/// 原 Python 里的典型值是 `-2147220991`（0x80040201）与 `-2147220991` 的 RPC 变体。
pub fn is_com_disconnected(err: &Error) -> bool {
    matches!(
        err.code().0 as u32,
        0x8004_0201 // UIA / RPC 元素不可用
            | 0x8007_046E // RPC_E_SERVERFAULT
            | 0x8001_0102 // RPC_E_CALL_REJECTED
            | 0x8001_0107 // RPC_E_DISCONNECTED
            | 0x8001_0108 // RPC_E_RETRY
    )
}
