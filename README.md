# WeChatNotifier · 微信消息通知器

**微信最小化也不会漏消息 —— 新消息直接在屏幕右下角弹出通知卡片。**

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11-lightgrey.svg)]()
[![Rust](https://img.shields.io/badge/Rust-1.100%2B-orange.svg)](https://www.rust-lang.org/)
[![Version](https://img.shields.io/badge/Version-1.0.0-blue.svg)]()

> 当前为 **1.0.0 正式版**：由原 Python 版逐函数重写为 Rust 实现，功能与界面保持一致，运行占用降至最低。

## 这是什么

一个常驻 Windows 托盘的小工具。它读取微信电脑版的会话列表，一有新消息，就在屏幕右下角弹出一张半透明通知卡片：谁发来的、几条未读、消息内容一眼看到。点一下卡片，微信窗口自动弹出。

它不调用微信的任何官方接口，不注入微信进程，不读取聊天数据库，只用 Windows 自带的 UI Automation 读取界面上已经显示出来的文字。

整个程序编译为单个 `WeChatNotifier.exe`，不依赖外部运行时，也不需要附带任何 DLL 目录。

## 界面

<p align="center"><img src="assets/01-panel.png" width="330" alt="控制面板"></p>

<p align="center"><b>控制面板</b> —— 停留时间、托盘图标、开机自启、测试弹窗与检测更新</p>

<p align="center"><img src="assets/01-panel-light.png" width="330" alt="控制面板（浅色）"></p>

<p align="center"><b>控制面板（浅色）</b> —— 同一面板的浅色模式，深色 / 浅色一键切换</p>

<p align="center"><img src="assets/02-toast.png" width="460" alt="新消息通知"></p>

<p align="center"><b>新消息通知</b> —— 联系人、未读条数、消息预览，点一下跳到微信</p>

<p align="center"><img src="assets/03-redpacket.png" width="460" alt="红包提醒"></p>

<p align="center"><b>红包提醒</b> —— 识别到红包消息时切换红包样式，并播放提示音（只提醒，不代抢）</p>

<p align="center"><img src="assets/04-popup-color-window.png" width="380" alt="修改弹窗颜色"></p>

<p align="center"><b>修改弹窗颜色</b> —— 取色盘自由选色、可调透明度，改完即时生效</p>

<p align="center"><img src="assets/05-popup-color-effect.png" width="340" alt="弹窗颜色实时测试效果"></p>

<p align="center"><b>弹窗颜色实时测试效果</b> —— 面板下方直接弹出新颜色的通知卡片，所见即所得</p>

## 主要功能

- **消息通知**：右下角半透明卡片，显示联系人与未读条数、消息预览。
- **红包提醒**：会话出现「[微信红包]」时使用红包样式卡片，并播放提示音，避免错过。
- **点击跳转**：点卡片即把微信唤到前台。
- **控制面板**：自绘玻璃质感面板，可改弹窗停留秒数、托盘图标显示、开机自启，改动立即生效。
- **浅色模式与自定义弹窗颜色**：深色 / 浅色一键切换，弹窗颜色可用取色盘自由调整。
- **托盘常驻**：托盘右键可打开面板、隐藏托盘图标、退出程序。
- **开机自启**：通过计划任务注册，登录后静默启动。
- **微信自动登录**：微信启动后停在登录窗口时，自动帮你点一次「进入微信」，不用再手动确认。不移动鼠标、不抢焦点，控制面板可随时开关。
- **测试弹窗**：一键弹一条，用来确认当前设置的效果。
- **检测更新**：对比仓库中的 `version.json`，有新版本时给出下载入口。
- **自动过滤**：公众号、服务号、文件传输助手、微信团队等系统会话不打扰。
- **单实例运行**：重复启动只保留一份，不会重复弹同一批消息。

## 快速开始

### 下载即用

在 [Releases](https://github.com/balababa1/WeChatNotifier/releases) 下载安装包 `WeChatNotifier_Setup_v1.0.0.exe`，安装或解压后运行 `WeChatNotifier.exe`。启动后托盘出现图标，双击图标打开控制面板；第一次使用建议点「发送一条测试弹窗」确认效果。

### 从源码构建

依赖已缓存在本地 Cargo 仓库，构建全程可离线完成：

```bash
git clone https://github.com/balababa1/WeChatNotifier.git
cd WeChatNotifier
cargo build --release --offline
cargo test --workspace --offline
```

产物为单文件 `target\release\WeChatNotifier.exe`（无外置 DLL、无 `_internal` 目录）。

需要打安装包时，用 Inno Setup 6 编译仓库内的脚本：

```powershell
& "C:\Users\<你>\AppData\Local\Programs\Inno Setup 6\ISCC.exe" .\WeChatNotifier_Setup.iss
```

输出 `release\WeChatNotifier_Setup_v1.0.0.exe`；安装包 AppId 与原版一致，支持覆盖升级。

## 环境要求

- Windows 10 / 11（64 位）
- 微信 for Windows 4.1.x（其他 4.x 版本可自行尝试）
- 从源码构建需要 Rust 1.100 及以上、`stable-x86_64-pc-windows-msvc` 工具链（MSVC 编译环境）
- 仅生成安装包时需要 Inno Setup 6

## 工程结构

工作区由 7 个 crate 与主程序组成，按职责拆分：

| 路径 | 职责 |
| --- | --- |
| `src/` | 主程序：参数路由、控制面板、弹窗、托盘、设置、自启、更新、取色窗等 |
| `crates/wc-common` | 公共基础：系统调用封装、DPI、GDI、线程与路径工具 |
| `crates/wc-render` | 渲染层：软件光栅化基座 + FreeType 同源文字 + 弹窗静态层 |
| `crates/wc-uia` | 微信 UI Automation 探针与窗口状态轮询 |
| `crates/wc-gate` | 微信无障碍门控：模块定位、指令扫描、单字节读写 |
| `crates/wc-login` | 微信自动登录（计划任务、诊断、优先级处理） |
| `crates/wc-tray` | 托盘图标与隐藏消息窗口 |
| `crates/wc-http` | WinHTTP 客户端，用于检测更新下载 |

文字渲染以内嵌的 FreeType 软件光栅为主路径：字体引擎在运行时按内容哈希释放到数据目录的 `bin\` 下并以绝对路径加载，因此单文件本体无需外置 DLL；FreeType 不可用时自动回退到 `ab_glyph` 并读取系统 `msyh.ttc`，回退原因写入 `debug.log`。

## 工作原理

微信的会话列表通过 Windows UI Automation 暴露成可读控件。程序定时轮询会话列表，与本地记录（`data/chat-records.json`）比对，出现新会话就弹出卡片，同一条消息不会重复弹。UIA 调用集中在独立线程的 STA 环境中，单轮异常被隔离并自动恢复，不会影响常驻进程。

微信默认不把界面控件暴露给辅助功能，所以程序启动时会检查微信进程的无障碍标志：为 0 时置为 1（只改运行中进程的这一个字节，微信重启后自然复原）。若你的微信版本依旧读不到会话，可以手动打开一次「讲述人」，重启并登录微信，登录完成后再关闭讲述人。

## 命令行参数

主程序同时是后台进程与启动器，支持以下参数：

| 参数 | 说明 |
| --- | --- |
| 无参数 | 后台已在运行则唤出面板并退出；否则拉起后台监听并显示面板，启动器随后退出 |
| `--background [--show-panel] [--hint]` | 以后台监听模式运行，可附加显示面板、显示提示 |
| `--panel` | 后台已在运行则唤醒内嵌面板，否则拉起后台并显示面板 |
| `--wxlogin ...` | 最先分流，进入微信自动登录子命令（安装 / 卸载 / 诊断） |
| `--gate-status` | 只读检查微信无障碍门控状态，不写微信内存 |
| `--db-status` | 只读打印配置与数据目录定位过程，并写 `db-status.txt` |
| `--demo-toast` | 演示弹窗：红包样式与普通样式各弹一次后退出 |
| `--prerender [目录]` | 离屏渲染 100% / 150% / 200% 三档并做几何断言，导出对比 PNG，成功退出码 0 |
| `--restore-autostart` | 卸载前回写被移走的微信自启项 |

## 隔离测试

无需改动真实配置即可做隔离测试，程序会读取以下环境变量：

| 环境变量 | 作用 |
| --- | --- |
| `WCNOTIFIER_DATA_DIR` | 指定数据目录，配置、记录与日志全部落在该目录 |
| `WCNOTIFIER_NO_SYSTEM_WRITE` | 设为 `1` 时禁止任何系统写入（计划任务、注册表、微信进程内存等） |
| `WCNOTIFIER_DEBUG` | 设为 `1` 时输出调试日志 |

```powershell
$env:WCNOTIFIER_DATA_DIR = Join-Path $env:TEMP 'wcn_test_data'
$env:WCNOTIFIER_NO_SYSTEM_WRITE = '1'
.\target\release\WeChatNotifier.exe --demo-toast
```

## 已知限制

- **微信不能缩进系统托盘**：Qt 会把 UI Automation 子树整个剪掉，读不到会话；最小化到任务栏不受影响。
- **版本敏感**：仅在微信 4.1.x 上验证，微信改界面结构后可能需要适配。
- **仅支持 Windows**：依赖 COM / UI Automation / Win32 API。

## 免责声明

本项目是独立的第三方开源项目，与腾讯、微信及其关联公司没有任何关系，也未获得其授权或认可。

- 仅通过 Windows 公开的 UI Automation 框架**只读**访问微信界面元素，不注入、不拦截、不修改微信的数据与行为；唯一例外是上述微信进程的无障碍标志单字节，仅在为 0 时置 1，且只作用于运行中的进程。
- 所有数据都留在本机 `data/` 目录，不收集、不上传任何用户信息；「检测更新」只会请求仓库中的 `version.json`。
- 使用本项目可能违反微信《软件许可及服务协议》，是否使用请自行判断并承担风险。
- 作者不对账号封禁、软件异常等任何后果承担责任。

## 开源许可

MIT License，详见 [LICENSE](LICENSE)。

## 致谢

- [windows-rs](https://github.com/microsoft/windows-rs) —— Win32 / COM / UI Automation / WinHTTP 绑定
- [iced-x86](https://github.com/icedland/iced-x86) —— 指令解码，用于微信无障碍门控的指令扫描
- [rayon](https://github.com/rayon-rs/rayon) —— 并行扫描
- [FreeType](https://freetype.org/) —— 内嵌文字光栅引擎
- [ab_glyph](https://github.com/alexheretic/ab-glyph) —— 字体回退路径
- [Inno Setup](https://jrsoftware.org/isinfo.php) —— 安装包制作
