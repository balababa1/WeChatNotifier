# WeChatNotifier Rust 单文件版构建与验收说明

本目录（`WeChatNotifier` 仓库根目录）为 Rust 重写工作副本，版本 `1.0.0`（Rust 全量重写正式版）。
图标与提示音已通过 `include_bytes!` / 资源内嵌进 exe，运行时在 `data/` 释放，无 `_internal` 目录。

## 产物

- 单文件主程序：`target\release\WeChatNotifier.exe`（3,697,664 B，约 3.53 MB，release GUI 子系统，内嵌 FreeType 2.14.3 DLL，不弹黑窗）
- Inno Setup 安装包：`release\WeChatNotifier_Setup_v1.0.0.exe`（3,593,110 B，约 3.43 MB，AppId 与原版一致，支持覆盖安装，升级前自动迁移旧 `_internal\wxlogin\config.ini`）

## 重新构建

```powershell
cd WeChatNotifier
cargo build --release --offline
cargo test --workspace --offline
& "C:\Users\<你>\AppData\Local\Programs\Inno Setup 6\ISCC.exe" .\WeChatNotifier_Setup.iss
```

`WeChatNotifier_Setup.iss` 仅打包 `target\release\WeChatNotifier.exe`；从 Python 旧版覆盖安装时，
`[InstallDelete]` 会在停旧进程后清理旧 `_internal` 目录。卸载保留原版行为（停进程 → 回写微信自启备份 → 清计划任务与注册表 → 删 `{app}\data`）。

## 支持的命令行参数（与原版 main() 顺序一致）

- `--wxlogin ...`：最先分流，剥离所有 `--wxlogin` 后转 `wc_login::cli_main`，`os._exit` 式退出码收尾。
- `--background [--show-panel] [--hint]`：后台监听（单实例互斥体 `Global\WeChatNotifier_BG_v4`、`bg_pid.txt`、目录监听唤醒 + burst 扫描、连败 gate 复核/深扫/重置退避、会话判重与 5s 合并原子落盘、红包/普通弹窗、托盘与面板双向同步、2s 轮询 `exit_requested`）。
- `--panel`：后台活着则唤醒内嵌面板（`wake_panel` 标记 + FindWindow 置前）；否则拉起后台并亮面板。
- 无参数：后台活着直接唤面板退出；否则拉起 `--background --show-panel [--hint]`，最多等 6s 确认 `bg_pid.txt` 存活后启动器退出；拉起失败本进程兜底接管。
- `--prerender [out_dir]`：100%/150%/200% 三档离屏几何断言（每档 47 项）与占位/填充对比 PNG 导出，成功退出码 0。
- `--gate-status`：只读检查微信 gate（`dry_run=true`），不写微信内存。
- `--db-status`：只读打印配置与 `db_storage` 定位过程，并在数据目录写 `db-status.txt`（UTF-8 BOM）。
- `--demo-toast`：300ms 红包演示、1200ms 普通弹窗演示，按停留时长 + 余量自动退出。
- `--restore-autostart`：卸载前回写移走的微信自启项（仅备份存在时动作，受 `WCNOTIFIER_NO_SYSTEM_WRITE` 保护）。

## 安全隔离测试约定

测试或试运行一律设置独立数据目录并禁止系统写入，避免改动本机自启、微信自启/gate 或正式配置：

```powershell
$env:WCNOTIFIER_DATA_DIR = Join-Path $env:TEMP 'wcn_test_data'
$env:WCNOTIFIER_NO_SYSTEM_WRITE = '1'
```

（`settings::patch_one` 仍会写入该临时目录下的 `settings.json`，所以 `WCNOTIFIER_DATA_DIR` 不可省略。）

## 本次验收结果

- `cargo test --workspace --offline`：全工作区 158 项测试通过、0 失败。
- `--prerender`：三档 47 项静态断言全过，`duration` 差分框落在停留行带内。
- 真机隔离冒烟（临时 DATA_DIR + `NO_SYSTEM_WRITE=1`）：
  - 单 exe 脱离工程目录独立运行，图标与提示音自动释放；
  - 真实微信只读 `--gate-status` 返回 `already`（gate=1，未改内存），`--db-status` 正常定位 `session`/`message`；
  - `--demo-toast` 正常展示并按时退出；
  - 后台 + 内嵌面板真窗口可见，点击「发送一条测试弹窗」门禁 dry-run 后成功弹出测试弹窗；
  - 点击打开取色窗、关闭按钮、点击关机按钮弹出退出确认卡均正常；期间修复了取色窗/选择卡/进度卡底板 `render_solid_bg` 重复 `blit_at` 偏移 26px 的绘制 bug；
  - `exit_requested=true` 与 `--panel` 二次启动行为验证通过，退出自动删除 `bg_pid.txt`。
- 安装器仅由 ISCC 编译生成，**未运行安装器**。v0.4.1 旧版 Release 原样保留；Rust 1.0.0 已发布到 GitHub 与 Gitee。

## 2026-12-31 差异修复与文字引擎同源化补充

- 文字引擎：`wc-render/src/text.rs` 改为内嵌 FreeType 2.14.3 软件光栅主路径（`include_bytes!` 内嵌 `libfreetype.dll`，运行时按内容哈希释放到 `<data>/bin/libfreetype-<hash>.dll` 并以绝对路径 `LoadLibraryW` 加载，单文件 exe 无需外置 DLL）；FreeType 不可用时回退 `ab_glyph`（读取系统 `msyh.ttc`/`msyhbd.ttc`）并向 `debug.log` 与 stderr 显式记录原因，不静默。文字绘制全程零 DIB/DC/D2D/COM，锚点与 `ink_box` 对齐 Pillow（`lm` 墨迹框、`lt` 基线=`y+max(bitmap_top)`）。字形混色统一走非预乘 src-over（修复旧 `blit_max` 在已画不透明胶囊/按钮底上丢字的问题）。
- 超采样下采样默认使用真 Lanczos（与 Pillow 12.3.0 同中间量化口径，`WC_PANEL_DS=box` 仅留作实验回退）。`PANEL_MARK_DY = -2.0`（FreeType 精确墨迹框实测下 `-2` 使星号 bbox 与参考图完全重合；+2 会偏低约 3px）。同机同口径对 `assets/01-panel.png`：`diff-png` 整体 MAE 1.33、结构区 1.18、文字区 2.94；`panel_s3_diff` canvas MAE 1.331；17 项文字 `item_attr` MEAN 4.45（优于 DWrite 旧值 1.574 / 6.38，持平 C FreeType 参考）。`diff-png` 门禁工具保留在 `wc-render/src/bin/diff_png.rs`。
- 功能对齐 Python 原版：测试按钮按按下时刻计 600ms 锁与弹窗解耦并共享后台 `GateMonitor`；托盘真实可见状态同步与 tooltip 带版本；深扫 `join(timeout=per_budget+1s)` 快照；`panel_quit` 关面板不杀后台；隐藏面板清 `bg_full` 缓存 + 单实例 4s 后裁剪工作集；GitHub 打开失败弹提示；`launch_background` 优先 `CREATE_BREAKAWAY_FROM_JOB` 失败回退；按钮按压回弹按原版 `_PressSpring`（0.96/K=2400/ζ=0.65）挂接范围实现；卡片与取色窗互不关闭；`peek_gate` 状态码与 `read_sessions` 缓存/根窗口分支对齐；`duration_sec` 严格解析与 `note_err` 前缀表/日志轮转对齐。安装器在 `PrepareToInstall` 最前迁移旧 `config.ini`。
- 验收：`cargo test --workspace --offline` 全工作区 158 项通过、0 失败；隔离 `--prerender` 三档 `ASSERT RESULT: ALL PASS (0 项失败)`（exit code 0）；ISCC 编译安装器零警告通过。

## 1.0.0 发布记录

- 主程序 `target\release\WeChatNotifier.exe`：3,697,664 B，sha256 `8d5c7153126544ada4a61aa8a0c16c90790276fed8dec14b2c00ae5639843503`
- 安装包 `release\WeChatNotifier_Setup_v1.0.0.exe`：3,593,110 B，sha256 `c5f55caa6601e1d08f2c6f1cd637d32e85faa649630a9402be950519b29db8c3`
- 发布方式：仓库 `main` 重建为纯 Rust 源码树（不含 Python 文件与旧交接文档），Python 旧版保留在 `v0.4.1` 及更早标签；GitHub 与 Gitee 同步创建 `v1.0.0` Release 并上传安装包。
