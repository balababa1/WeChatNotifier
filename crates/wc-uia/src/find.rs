//! 带深度限制与超时的控件树搜索。
//!
//! UIA 原生的 `FindFirst(TreeScope, condition)` 不支持深度限制；uiautomation 库的
//! `searchDepth` 是它自己在客户端用 TreeWalker 逐层遍历实现的。这里做等价移植：
//! 前置序深度优先（先判断当前元素，再深入子元素），深度定义与 uiautomation 一致——
//! 起始元素为 0 层，其直接子元素为 1 层，`max_depth` 为允许搜索的最大层数。
//!
//! 超时语义同样对齐 `auto.SetGlobalSearchTimeout(1)`：搜索过程中超过 deadline 即
//! 返回未找到（Python 侧表现为返回 None 而非抛异常），不阻塞后台线程。

use std::time::{Duration, Instant};
use windows::Win32::UI::Accessibility::{
    IUIAutomation, IUIAutomationElement, IUIAutomationTreeWalker,
};
use windows::core::Result;

/// 搜索预算：深度上限 + 超时。
#[derive(Clone, Copy)]
pub struct Budget {
    pub max_depth: u32,
    pub timeout: Duration,
}

impl Budget {
    pub fn new(max_depth: u32, timeout_ms: u64) -> Self {
        Self {
            max_depth,
            timeout: Duration::from_millis(timeout_ms),
        }
    }
}

impl Default for Budget {
    /// 与原代码实测值一致：会话表真实深度 14 层，searchDepth=20 一次到位；超时 1 秒。
    fn default() -> Self {
        Self::new(20, 1000)
    }
}

/// 搜索结果附带统计，便于把「没找到」区分为超时 / 深度耗尽 / 真的不存在。
#[derive(Debug, Clone, Copy, Default)]
pub struct SearchStat {
    pub visited: u32,
    pub timed_out: bool,
}

/// 在 `root` 及其后代中查找第一个满足 `pred` 的元素。
///
/// `pred` 收到元素引用，需自行读取属性判断；返回 true 即命中。
pub fn find_first<F>(
    automation: &IUIAutomation,
    root: &IUIAutomationElement,
    budget: Budget,
    mut pred: F,
) -> (Option<IUIAutomationElement>, SearchStat)
where
    F: FnMut(&IUIAutomationElement) -> bool,
{
    let mut stat = SearchStat::default();
    let walker = match unsafe { automation.ControlViewWalker() } {
        Ok(w) => w,
        Err(_) => return (None, stat),
    };
    let deadline = Instant::now() + budget.timeout;

    // 显式栈替代递归：微信控件树在会话多时层级不深但节点可达上千，
    // 递归容易触发线程栈压力，栈式遍历也更方便按节点数检查超时。
    let mut stack: Vec<(IUIAutomationElement, u32)> = vec![(root.clone(), 0)];
    while let Some((el, depth)) = stack.pop() {
        if stat.visited % 64 == 0 && Instant::now() >= deadline {
            stat.timed_out = true;
            return (None, stat);
        }
        stat.visited += 1;
        if pred(&el) {
            return (Some(el), stat);
        }
        if depth >= budget.max_depth {
            continue;
        }
        // 逆序压栈，保证弹出顺序与 uiautomation 的前置序 DFS 一致。
        let mut kids = collect_children(&walker, &el);
        while let Some(kid) = kids.pop() {
            stack.push((kid, depth + 1));
        }
    }
    (None, stat)
}

/// 枚举直接子元素（对应 Python 的 `elem.GetChildren()`）。
pub fn collect_children(
    walker: &IUIAutomationTreeWalker,
    el: &IUIAutomationElement,
) -> Vec<IUIAutomationElement> {
    let mut out = Vec::new();
    let mut cur: Result<IUIAutomationElement> = unsafe { walker.GetFirstChildElement(el) };
    while let Ok(child) = cur {
        cur = unsafe { walker.GetNextSiblingElement(&child) };
        out.push(child);
    }
    out
}

/// 用 ControlViewWalker 取直接子元素（供上层调用方复用，省一次 walker 创建）。
pub fn children_of(
    automation: &IUIAutomation,
    el: &IUIAutomationElement,
) -> Vec<IUIAutomationElement> {
    match unsafe { automation.ControlViewWalker() } {
        Ok(w) => collect_children(&w, el),
        Err(_) => Vec::new(),
    }
}
