//! 会话项解析：把 `mmui::ChatSessionCell` 的 UIA Name 属性拆成结构化字段。
//!
//! 纯字符串逻辑，不含 COM，便于单元测试与基准对比。
//! 逐条对应 Python 的 `_is_time_line` / `parse_session` / `_unread_num` /
//! `_legacy_msg_text` / `_is_new_msg`。判定条件按原正则语义手工展开，**不缩小**原版
//! 接受范围（例如 `13月40日` 原版也认作时间行，此处必须同样认）。
//!
//! 已知可忽略差异：Python 的 `\d` 匹配 Unicode 数字（含全角），此处按 ASCII 数字处理。
//! 微信会话列表不会出现全角数字，且 ASCII 判定更快，故不做全 Unicode 数字支持。

/// 微信会话列表可能出现的纯时间词。
const TIME_WORDS: [&str; 5] = ["昨天", "今天", "上午", "下午", "刚刚"];

/// 解析后的会话项。字段名对应 Python dict 的 user / unread / msg / time / raw。
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct Session {
    /// 会话名（群名 / 联系人备注）
    pub user: String,
    /// 未读标签原文，如 "3条未读"、"[10条] 某人: xxx"；无未读为空串
    pub unread: String,
    /// 消息预览文本
    pub msg: String,
    /// 时间标签，如 "20:30"、"昨天"、"09/22"
    pub time: String,
    /// 去掉「已置顶」与首尾空白后的原始 Name
    pub raw: String,
}

/// 判断是否为微信会话列表的时间行（整行匹配，避免消息正文里的时间词误判）。
///
/// 对应原版 8 条正则，按顺序：
/// 1. `^\d{1,2}:\d{2}$`
/// 2. 纯时间词（昨天/今天/上午/下午/刚刚）
/// 3. `^(昨天|今天|星期[一二三四五六日天])(\s+\d{1,2}:\d{2})?$`
/// 4. `^(上午|下午)\s+\d{1,2}:\d{2}$`
/// 5. `^\d{1,2}月\d{1,2}日$`（不校验月份/日期范围，与原版一致）
/// 6. `^(\d{1,2})[/-](\d{1,2})$` 且 1≤月≤12、1≤日≤31
/// 7. `^\d{4}[/-]\d{1,2}[/-]\d{1,2}$`（不校验范围）
/// 8. 日期 + 免打扰：`^(\d{1,2}[/-]\d{1,2}|\d{1,2}月\d{1,2}日)\s+(消息免打扰|免打扰)$`
pub fn is_time_line(p: &str) -> bool {
    let p = p.trim();
    if p.is_empty() {
        return false;
    }
    // 1. 纯时间
    if is_hh_mm(p) {
        return true;
    }
    // 2. 纯时间词
    if TIME_WORDS.contains(&p) {
        return true;
    }
    // 3. 昨天/今天/星期X (+ 空白 + 时间)
    if let Some(rest) = strip_prefix_any(p, &["昨天", "今天"]).or_else(|| strip_weekday(p)) {
        if rest.is_empty() {
            return true;
        }
        if rest.starts_with(char::is_whitespace)
            && is_hh_mm(rest.trim_start_matches(char::is_whitespace))
        {
            return true;
        }
    }
    // 4. 上午/下午 + 空白 + 时间
    if let Some(rest) = strip_prefix_any(p, &["上午", "下午"]) {
        if rest.starts_with(char::is_whitespace)
            && is_hh_mm(rest.trim_start_matches(char::is_whitespace))
        {
            return true;
        }
    }
    // 5. X月X日（不校验范围）
    if let Some((_, _, tail)) = split_month_day(p) {
        if tail.is_empty() {
            return true;
        }
        // 8b. X月X日 + 空白 + 免打扰
        if tail.starts_with(char::is_whitespace)
            && is_mute_label(tail.trim_start_matches(char::is_whitespace))
        {
            return true;
        }
    }
    // 6. MM/DD、M/D
    if let Some((m, d, tail)) = split_num_pair(p, &['/', '-']) {
        if tail.is_empty() {
            return (1..=12).contains(&m) && (1..=31).contains(&d);
        }
        // 8a. MM/DD + 空白 + 免打扰
        if tail.starts_with(char::is_whitespace)
            && is_mute_label(tail.trim_start_matches(char::is_whitespace))
        {
            return true;
        }
    }
    // 7. YYYY/MM/DD、YYYY-MM-DD
    is_year_month_day(p)
}

/// 解析 `mmui::ChatSessionCell` 的 Name 属性。
///
/// 格式：`"会话名\n已置顶\n[N条] 消息内容\n时间\n[标签...]"`
///
/// 对应原版流程：去「已置顶」→ 按行切分 → 第 2、3 段识别未读标签（`条未读` 会让消息段
/// 从下一段开始，`[N条]` 则保留在该段由后续正则剥掉）→ 从尾部向前找时间行 →
/// 中间段拼消息并剔除 `消息免打扰`/`免打扰`。
pub fn parse_session(cell_name: &str) -> Option<Session> {
    if cell_name.trim().is_empty() {
        return None;
    }
    let raw = cell_name.replace("已置顶", "");
    let raw = raw.trim().to_string();
    let parts: Vec<&str> = raw.split('\n').collect();
    if parts.len() < 2 {
        return None;
    }

    let user = parts[0].to_string();
    let mut start = 1usize;
    let mut unread = String::new();

    // 未读标签只可能出现在 /tmp 的第 2、3 段：range(start, min(start+2, len(parts)))
    let scan_end = std::cmp::min(start + 2, parts.len());
    for (i, p) in parts.iter().enumerate().take(scan_end).skip(start) {
        if p.contains("条未读") {
            unread = p.to_string();
            start = i + 1;
            break;
        } else if p.starts_with('[') && p.contains("条]") {
            unread = p.to_string();
        }
    }

    // 时间行：从尾部向前找第一条（range(len-1, start-1, -1)）
    let (end, time_label) = parts
        .iter()
        .enumerate()
        .skip(start)
        .rev()
        .find(|(_, p)| is_time_line(p))
        .map(|(i, p)| (i, p.trim().to_string()))
        .unwrap_or_else(|| (parts.len(), String::new()));

    // 消息段拼接：Python 切片 parts[start:end]，end<start 时为空
    let slice_end = end.max(start);
    let mut msg_parts: Vec<String> = Vec::with_capacity(slice_end.saturating_sub(start));
    for p in &parts[start..slice_end] {
        let cleaned = p.replace("消息免打扰", "").replace("免打扰", "");
        let cleaned = cleaned.trim();
        if !cleaned.is_empty() {
            msg_parts.push(cleaned.to_string());
        }
    }
    let msg = strip_bracket_count(&msg_parts.join(" "));
    let msg = msg.trim().to_string();

    Some(Session {
        user,
        unread,
        msg,
        time: time_label,
        raw,
    })
}

/// 从未读标签解析未读条数。`3条未读` → 3；`[10条] 某人: xxx` → 10；无未读 → -1。
/// 对应 `re.search(r"(\d+)\s*条", unread_text)`。
pub fn unread_num(unread_text: &str) -> i32 {
    if unread_text.is_empty() {
        return -1;
    }
    let chars: Vec<char> = unread_text.chars().collect();
    let mut i = 0usize;
    while i < chars.len() {
        if chars[i].is_ascii_digit() {
            let begin = i;
            while i < chars.len() && chars[i].is_ascii_digit() {
                i += 1;
            }
            let mut j = i;
            while j < chars.len() && chars[j].is_whitespace() {
                j += 1;
            }
            if j < chars.len() && chars[j] == '条' {
                let digits: String = chars[begin..i].iter().collect();
                return digits.parse().unwrap_or(-1);
            }
            continue;
        }
        i += 1;
    }
    -1
}

/// 兼容旧版记录格式（`时间标签|消息文本` 或纯文本），提取消息文本部分。
pub fn legacy_msg_text(stored: &str) -> Option<String> {
    if let Some((head, tail)) = stored.split_once('|') {
        if is_time_line(head) {
            return Some(tail.to_string());
        }
    }
    Some(stored.to_string())
}

/// 判断该会话本轮是否来了新消息（决定要不要弹窗）。
///
/// `prev_unread` 为 `None` 表示首次见到该会话：此时只要有未读就弹一次建立基准，
/// 不能因「上一轮无记录」而拒收——否则程序启动后第一条消息永远不弹。
pub fn is_new_msg(prev_unread: Option<i32>, cur_unread: i32) -> bool {
    match prev_unread {
        None => cur_unread >= 1,
        Some(prev) => cur_unread > prev,
    }
}

// ───────────────────────── 内部小工具 ─────────────────────────

/// `^\d{1,2}:\d{2}$`
fn is_hh_mm(p: &str) -> bool {
    let Some((h, m)) = p.split_once(':') else {
        return false;
    };
    if h.is_empty() || h.len() > 2 || !h.chars().all(|c| c.is_ascii_digit()) {
        return false;
    }
    m.len() == 2 && m.chars().all(|c| c.is_ascii_digit())
}

fn strip_prefix_any<'a>(p: &'a str, prefixes: &[&str]) -> Option<&'a str> {
    for pre in prefixes {
        if let Some(rest) = p.strip_prefix(pre) {
            return Some(rest);
        }
    }
    None
}

/// `星期[一二三四五六日天]` 前缀
fn strip_weekday(p: &str) -> Option<&str> {
    for d in ["一", "二", "三", "四", "五", "六", "日", "天"] {
        let pat = format!("星期{d}");
        if let Some(rest) = p.strip_prefix(&pat) {
            return Some(rest);
        }
    }
    None
}

/// 解析 `X月X日`，返回 (月, 日, 余下部分)。
fn split_month_day(p: &str) -> Option<(u32, u32, &str)> {
    let (left, rest) = p.split_once('月')?;
    let (right, tail) = rest.split_once('日')?;
    if left.is_empty() || right.is_empty() || left.len() > 2 || right.len() > 2 {
        return None;
    }
    if !left.chars().all(|c| c.is_ascii_digit()) || !right.chars().all(|c| c.is_ascii_digit()) {
        return None;
    }
    Some((left.parse().ok()?, right.parse().ok()?, tail))
}

/// 解析 `A<sep>B`，返回 (A, B, 余下部分)；sep 为 `seps` 中任一字符。
fn split_num_pair<'a>(p: &'a str, seps: &[char]) -> Option<(u32, u32, &'a str)> {
    let sep_pos = p.find(|c| seps.contains(&c))?;
    let (left, rest) = p.split_at(sep_pos);
    let rest = &rest[1..];
    let num_end = rest
        .find(|c: char| !c.is_ascii_digit())
        .unwrap_or(rest.len());
    let right = &rest[..num_end];
    let tail = &rest[num_end..];
    if left.is_empty() || right.is_empty() || left.len() > 4 || right.len() > 2 {
        return None;
    }
    if !left.chars().all(|c| c.is_ascii_digit()) {
        return None;
    }
    Some((left.parse().ok()?, right.parse().ok()?, tail))
}

/// `^\d{4}[/-]\d{1,2}[/-]\d{1,2}$`
fn is_year_month_day(p: &str) -> bool {
    let mut it = p.split(['/', '-']);
    let (Some(y), Some(m), Some(d), None) = (it.next(), it.next(), it.next(), it.next()) else {
        return false;
    };
    y.len() == 4 && digits_len(m, 1, 2) && digits_len(d, 1, 2)
}

/// 全为 ASCII 数字且长度落在 `[min, max]`。
fn digits_len(s: &str, min: usize, max: usize) -> bool {
    s.len() >= min && s.len() <= max && !s.is_empty() && s.bytes().all(|b| b.is_ascii_digit())
}

fn is_mute_label(p: &str) -> bool {
    matches!(p, "消息免打扰" | "免打扰")
}

/// 删除形如 `[10条]` 的未读前缀（对应 `re.sub(r"\[\d+条\]", "", msg)`）。
fn strip_bracket_count(s: &str) -> String {
    let chars: Vec<char> = s.chars().collect();
    let mut out = String::with_capacity(s.len());
    let mut i = 0usize;
    while i < chars.len() {
        if chars[i] == '[' {
            let mut j = i + 1;
            while j < chars.len() && chars[j].is_ascii_digit() {
                j += 1;
            }
            if j > i + 1 {
                let rest: String = chars[j..].iter().collect();
                if rest.starts_with("条]") {
                    i = j + 2;
                    continue;
                }
            }
        }
        out.push(chars[i]);
        i += 1;
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn time_line_basics() {
        assert!(is_time_line("20:30"));
        assert!(is_time_line("9:05"));
        assert!(is_time_line("昨天"));
        assert!(is_time_line("刚刚"));
        assert!(is_time_line("昨天 20:30"));
        assert!(is_time_line("星期一"));
        assert!(is_time_line("星期三 8:00"));
        assert!(is_time_line("上午 9:05"));
        assert!(is_time_line("12月30日"));
        assert!(is_time_line("09/22"));
        assert!(is_time_line("9/2"));
        assert!(is_time_line("2026/12/30"));
        assert!(is_time_line("2026-12-30"));
        assert!(is_time_line("09/22 消息免打扰"));
        assert!(is_time_line("12月30日 免打扰"));
        assert!(!is_time_line(""));
        assert!(!is_time_line("今天下午开会"));
        assert!(!is_time_line("13/45"));
        assert!(!is_time_line("你好"));
        assert!(!is_time_line("下午2:30"));
        assert!(!is_time_line("20:30 消息免打扰"));
    }

    /// 原版不校验月/日范围，这里锁定该行为，防止「修正过度」。
    #[test]
    fn time_line_no_range_check() {
        assert!(is_time_line("13月40日"));
        assert!(is_time_line("9999/99/99"));
    }

    #[test]
    fn parse_basic() {
        let s = parse_session("张三\n[3条] 你好\n20:30").unwrap();
        assert_eq!(s.user, "张三");
        assert_eq!(s.unread, "[3条] 你好");
        assert_eq!(s.msg, "你好");
        assert_eq!(s.time, "20:30");
    }

    #[test]
    fn parse_unread_label_variant() {
        let s = parse_session("张三\n3条未读\n你好\n20:30").unwrap();
        assert_eq!(s.user, "张三");
        assert_eq!(s.unread, "3条未读");
        assert_eq!(s.msg, "你好");
        assert_eq!(s.time, "20:30");
    }

    #[test]
    fn parse_pinned_and_mute() {
        let s = parse_session("项目组\n已置顶\n3条未读\n李四: 明天见\n09/22 消息免打扰").unwrap();
        assert_eq!(s.user, "项目组");
        assert_eq!(s.unread, "3条未读");
        assert_eq!(s.msg, "李四: 明天见");
        assert_eq!(s.time, "09/22 消息免打扰");
    }

    #[test]
    fn parse_none_when_single_line() {
        assert!(parse_session("只有一行").is_none());
        assert!(parse_session("   ").is_none());
    }

    #[test]
    fn unread_parse() {
        assert_eq!(unread_num("3条未读"), 3);
        assert_eq!(unread_num("[10条] 某人: xxx"), 10);
        assert_eq!(unread_num(""), -1);
        assert_eq!(unread_num("免打扰"), -1);
        assert_eq!(unread_num("99 条"), 99);
    }

    #[test]
    fn new_msg_rules() {
        assert!(is_new_msg(None, 1));
        assert!(!is_new_msg(None, 0));
        assert!(!is_new_msg(None, -1));
        assert!(is_new_msg(Some(1), 2));
        assert!(!is_new_msg(Some(2), 2));
        assert!(!is_new_msg(Some(3), 1));
    }

    #[test]
    fn legacy_format() {
        assert_eq!(legacy_msg_text("20:30|你好").unwrap(), "你好");
        assert_eq!(legacy_msg_text("你好").unwrap(), "你好");
        assert_eq!(legacy_msg_text("abc|def").unwrap(), "abc|def");
    }

    #[test]
    fn message_with_pipe_not_split() {
        // 首个时间行判定失败时该段整串保留（与 Python 逐段拼接一致）
        let s = parse_session("群\n昨天\n你好\n昨天").unwrap();
        assert_eq!(s.time, "昨天");
        assert_eq!(s.msg, "昨天 你好");
    }
}
