//! gate 探针：只读查看当前微信进程的 Accessibility gate 状态。
//!
//! 用途：排障 / 版本升级后核对候选地址，不参与打包。
//!
//! ```text
//! cargo run --offline --example gate_probe                # 自动找 Weixin.exe，只读
//! cargo run --offline --example gate_probe -- --pid 1234  # 指定 PID
//! cargo run --offline --example gate_probe -- --write     # 真的写 1（默认不写）
//! cargo run --offline --example gate_probe -- --cache D:\tmp\gate_cache.json --fresh
//! ```
//!
//! `--fresh` 忽略已有缓存强制重扫（扫 198MB，几秒到十几秒）。

use std::path::PathBuf;
use std::time::Instant;

use wc_gate::{cache, check_and_activate, peek_gate, proc, scan, GateResult};

struct Args {
    pid: Option<u32>,
    write: bool,
    cache: Option<PathBuf>,
    fresh: bool,
    dll: Option<PathBuf>,
}

fn parse_args() -> Args {
    let mut args = Args {
        pid: None,
        write: false,
        cache: None,
        fresh: false,
        dll: None,
    };
    let mut it = std::env::args().skip(1);
    while let Some(arg) = it.next() {
        match arg.as_str() {
            "--pid" => args.pid = it.next().and_then(|v| v.parse().ok()),
            "--write" => args.write = true,
            "--fresh" => args.fresh = true,
            "--cache" => args.cache = it.next().map(PathBuf::from),
            "--dll" => args.dll = it.next().map(PathBuf::from),
            "-h" | "--help" => {
                println!("用法: gate_probe [--pid N] [--write] [--cache PATH] [--fresh]");
                std::process::exit(0);
            }
            other => {
                eprintln!("未知参数: {other}");
                std::process::exit(2);
            }
        }
    }
    args
}

/// 只扫磁盘上的 Weixin.dll，不碰进程。
fn file_only(dll: &std::path::Path, cache_path: Option<&std::path::Path>) {
    println!("模式 = 纯文件扫描");
    println!("目标 = {}", dll.display());
    if !dll.is_file() {
        println!("文件不存在。");
        return;
    }
    let size = std::fs::metadata(dll).map(|m| m.len()).unwrap_or(0);
    println!("大小 = {:.1} MB", size as f64 / 1048576.0);
    println!("缓存键 = {}", cache::dll_identity(dll));

    let started = Instant::now();
    let candidates = scan::candidates_for(dll, cache_path);
    let elapsed = started.elapsed();
    println!(
        "候选 RVA（{} 个，耗时 {:.2} ms）：",
        candidates.len(),
        elapsed.as_secs_f64() * 1000.0
    );
    for (index, rva) in candidates.iter().enumerate() {
        println!("  [{index}] 0x{rva:08X}");
    }
    if candidates.is_empty() {
        println!("没扫到，也没有该版本的兜底表项。");
    }
}

fn main() {
    let args = parse_args();

    // 纯文件模式：微信未登录 / 未运行时也能核对特征扫描结果。
    if let Some(dll) = args.dll.clone() {
        file_only(&dll, args.cache.as_deref());
        return;
    }

    let pid = match args.pid.or_else(|| proc::find_pid_by_name("Weixin.exe")) {
        Some(pid) => pid,
        None => {
            println!("未找到运行中的 Weixin.exe，请先登录微信后重试。");
            return;
        }
    };
    println!("pid = {pid}");

    let Some(module) = proc::weixin_module(pid) else {
        println!("该进程未加载 Weixin.dll（未登录 / 位数不一致）。");
        return;
    };
    println!("Weixin.dll 基址 = 0x{:X}", module.base);
    println!("Weixin.dll 大小 = {:.1} MB", f64::from(module.size) / 1048576.0);
    println!("Weixin.dll 路径 = {}", module.path);

    let identity = cache::dll_identity(std::path::Path::new(&module.path));
    let cache_path = args
        .cache
        .clone()
        .unwrap_or_else(cache::default_cache_path);
    println!("缓存文件 = {}", cache_path.display());
    println!(
        "缓存键 = {}",
        if identity.is_empty() { "（目录名解析失败）" } else { &identity }
    );

    let started = Instant::now();
    let rvas = scan::candidates_for(std::path::Path::new(&module.path), args.cache.as_deref());
    let scan_ms = started.elapsed().as_millis();
    if args.fresh {
        println!("提示：--fresh 需要先删缓存才会真正重扫，本次仍走了缓存或常规路径");
    }
    println!("候选 RVA（{} 个，耗 {} ms）：", rvas.len(), scan_ms);
    for (index, rva) in rvas.iter().enumerate() {
        println!("  [{index}] 0x{rva:X}");
    }
    if rvas.is_empty() {
        println!("该版本未匹配到 gate 特征，也无版本兜底表项。");
    }

    let peek = peek_gate(pid, args.cache.as_deref());
    println!(
        "peek: state={} value={:?} rva={:?} msg={}",
        peek.state, peek.value, peek.rva, peek.msg
    );

    let log = |line: &str| println!("[gate] {line}");
    let result: GateResult = check_and_activate(
        pid,
        Some(&log),
        false,
        None,
        None,
        args.cache.as_deref(),
        !args.write,
    );
    println!(
        "check: state={} value={:?} rva={:?} msg={}",
        result.state, result.value, result.rva, result.msg
    );
    println!(
        "结论 = {}",
        if result.is_ready() {
            "控件树应可用"
        } else {
            "控件树不可用 / 未确认"
        }
    );
}
