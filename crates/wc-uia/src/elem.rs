//! 元素属性读取封装。
//!
//! 原 Python 里直接读 `elem.Name` / `elem.ClassName` / `elem.ControlTypeName` / `elem.Exists(0)`，
//! 这里逐一对应。注意 UIA 的 `Current*` 属性在元素失效时会返回错误而不是空字符串，
//! 与 uiautomation 库的「失败即抛、调用方捕获」语义一致，故统一返回 `Result`。

use windows::core::{Result, BSTR};
use windows::Win32::UI::Accessibility::{IUIAutomationElement, UIA_CONTROLTYPE_ID};

/// 读取元素 Name；空指针按空串处理（微信部分匿名控件 Name 为空）。
pub fn name(el: &IUIAutomationElement) -> Result<String> {
    unsafe { el.CurrentName() }.map(bstr_to_string)
}

/// 读取元素 ClassName。
pub fn class_name(el: &IUIAutomationElement) -> Result<String> {
    unsafe { el.CurrentClassName() }.map(bstr_to_string)
}

/// 读取元素控件类型 ID。
pub fn control_type(el: &IUIAutomationElement) -> Result<UIA_CONTROLTYPE_ID> {
    unsafe { el.CurrentControlType() }
}

/// 读取元素所属进程 PID。
pub fn process_id(el: &IUIAutomationElement) -> Result<u32> {
    unsafe { el.CurrentProcessId() }.map(|v| v as u32)
}

/// 读取元素是否有窗口句柄（用于判断顶层窗口）。
pub fn native_window_handle(el: &IUIAutomationElement) -> Result<isize> {
    unsafe { el.CurrentNativeWindowHandle() }.map(|h| h.0 as isize)
}

/// 对应 Python 的 `elem.Exists(0)`：0 超时意味着只做一次即时探测。
///
/// UIA 没有 Exists，uiautomation 库的做法是通过 `CurrentIsOffscreen` 之外的方式判断——
/// 实际是读一次属性，只要不抛异常且元素指针非空即视为存在。这里等价实现。
pub fn exists(el: &IUIAutomationElement) -> bool {
    unsafe { el.CurrentControlType().is_ok() }
}

/// 控件类型 ID → uiautomation 库风格的 `ControlTypeName` 字符串。
/// 只覆盖本项目用到的类型，其余返回 `Unknown`。
pub fn control_type_name(id: UIA_CONTROLTYPE_ID) -> &'static str {
    match id.0 {
        50000 => "ButtonControl",
        50001 => "CalendarControl",
        50002 => "CheckBoxControl",
        50003 => "ComboBoxControl",
        50004 => "EditControl",
        50005 => "HyperlinkControl",
        50006 => "ImageControl",
        50007 => "ListItemControl",
        50008 => "ListControl",
        50009 => "MenuControl",
        50010 => "MenuBarControl",
        50011 => "MenuItemControl",
        50012 => "ProgressBarControl",
        50013 => "RadioButtonControl",
        50014 => "ScrollBarControl",
        50015 => "SliderControl",
        50016 => "SpinnerControl",
        50017 => "StatusBarControl",
        50018 => "TabControl",
        50019 => "TabItemControl",
        50020 => "TextControl",
        50021 => "ToolBarControl",
        50022 => "ToolTipControl",
        50023 => "TreeControl",
        50024 => "TreeItemControl",
        50025 => "CustomControl",
        50026 => "GroupControl",
        50027 => "ThumbControl",
        50028 => "DataGridControl",
        50029 => "DataItemControl",
        50030 => "DocumentControl",
        50031 => "SplitButtonControl",
        50032 => "WindowControl",
        50033 => "PaneControl",
        50034 => "HeaderControl",
        50035 => "HeaderItemControl",
        50036 => "TableControl",
        50037 => "TitleBarControl",
        50038 => "SeparatorControl",
        _ => "Unknown",
    }
}

/// BSTR → String，去掉尾随 NUL。
fn bstr_to_string(b: BSTR) -> String {
    let len = b.len();
    let slice: &[u16] = unsafe { std::slice::from_raw_parts(b.as_ptr(), len) };
    String::from_utf16_lossy(slice).trim_end_matches('\0').to_string()
}
