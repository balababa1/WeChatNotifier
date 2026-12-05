# WeChatNotifier · 微信消息通知器

**微信最小化也不会漏消息 —— 新消息直接在屏幕右下角弹出通知卡片。**

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11-lightgrey.svg)]()
[![Python](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](https://www.python.org/)

## 这是什么

一个常驻 Windows 托盘的小工具。它读取微信电脑版的会话列表，一有新消息，就在屏幕右下角弹出一张半透明通知卡片：谁发来的、几条未读、消息内容一眼看到。点一下卡片，微信窗口自动弹出。

它不调用微信的任何官方接口，不注入微信进程，不读取聊天数据库，只用 Windows 自带的 UI Automation 读取界面上已经显示出来的文字。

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

在 [Releases](https://github.com/balababa1/WeChatNotifier/releases) 下载压缩包，解压后双击 `WeChatNotifier.exe`。启动后托盘出现图标，双击图标打开控制面板；第一次使用建议点「发送一条测试弹窗」确认效果。

### 从源码运行

```bash
git clone https://github.com/balababa1/WeChatNotifier.git
cd WeChatNotifier
pip install -r requirements.txt
python wechat_notifier.py
```

## 环境要求

- Windows 10 / 11（64 位）
- 微信 for Windows 4.1.x（其他 4.x 版本可自行尝试）
- 从源码运行需要 Python 3.10 及以上

## 工作原理

微信的会话列表通过 Windows UI Automation 暴露成可读控件。程序定时轮询会话列表，与本地记录（`data/chat-records.json`）比对，出现新会话就弹出卡片，同一条消息不会重复弹。

微信默认不把界面控件暴露给辅助功能，所以程序启动时会检查微信进程的无障碍标志：为 0 时置为 1（只改运行中进程的这一个字节，微信重启后自然复原）。若你的微信版本依旧读不到会话，可以手动打开一次「讲述人」，重启并登录微信，登录完成后再关闭讲述人。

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

- [uiautomation](https://github.com/yinkaisheng/Python-UIAutomation-for-Windows) —— Windows UI Automation 的 Python 绑定
- [Pillow](https://python-pillow.org/) —— 弹窗图像渲染
