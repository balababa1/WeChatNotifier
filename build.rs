use winresource::{VersionInfo, WindowsResource};

fn main() {
    println!("cargo:rerun-if-changed=data/wechat_new.ico");
    println!("cargo:rerun-if-changed=build.rs");
    println!("cargo:rerun-if-env-changed=RC_PATH");
    // 显式定位 rc.exe，避免 winresource 调 reg.exe 查询 SDK（沙箱黑名单会拦截 reg.exe）
    if std::env::var_os("RC_PATH").is_none() {
        let bin_root = r"C:\Program Files (x86)\Windows Kits\10\bin";
        let mut candidates: Vec<std::path::PathBuf> = std::fs::read_dir(bin_root)
            .into_iter()
            .flatten()
            .flatten()
            .map(|e| e.path().join("x64\\rc.exe"))
            .filter(|p| p.is_file())
            .collect();
        candidates.sort();
        if let Some(last) = candidates.pop() {
            std::env::set_var("RC_PATH", last);
        }
    }
    let manifest = env!("CARGO_MANIFEST_DIR");
    let icon = format!("{manifest}/data/wechat_new.ico");
    if std::path::Path::new(&icon).is_file() {
        // 版本号单一真源：从 Cargo.toml 的 version 推导 FileVersion / ProductVersion，
        // 避免 1.0.0 打包只改 Cargo.toml 而 exe 版本资源仍是旧版本导致更新核对误判。
        let mut nums = env!("CARGO_PKG_VERSION")
            .trim_start_matches(['v', 'V'])
            .split('.')
            .map(|seg| seg.chars().take_while(|c| c.is_ascii_digit()).collect::<String>().parse::<u64>().unwrap_or(0));
        let a = nums.next().unwrap_or(0);
        let b = nums.next().unwrap_or(0);
        let c = nums.next().unwrap_or(0);
        let ver_str = format!("{a}.{b}.{c}.0");
        let ver_pack: u64 = (a << 48) | (b << 32) | (c << 16);
        let mut res = WindowsResource::new();
        res.set_icon(&icon);
        res.set("FileDescription", "微信消息通知器");
        res.set("CompanyName", "balababa1");
        res.set("ProductName", "WeChatNotifier");
        res.set("OriginalFilename", "WeChatNotifier.exe");
        res.set("FileVersion", &ver_str);
        res.set("ProductVersion", &ver_str);
        res.set("InternalName", "WeChatNotifier");
        res.set("LegalCopyright", "balababa1");
        res.set_version_info(VersionInfo::FILEVERSION, ver_pack);
        res.set_version_info(VersionInfo::PRODUCTVERSION, ver_pack);
        if let Err(e) = res.compile() {
            panic!("winresource compile failed: {e}");
        }
    }
}
