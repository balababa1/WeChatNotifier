# beta12：
#   ① 检测更新各弹窗按钮位次统一：主操作（强调色实心）恒定最右，次操作（白色）排其左
#   ② 微信自动登录等待 20s -> 10s（旧默认 20 视作未自定义，已装机用户跟随新默认）
#   ③ 开关动效逐帧重绘：轨道矩形内用纯玻璃底擦一次，消除原地白色旋钮残影
# -*- mode: python ; coding: utf-8 -*-
# beta2：
#   ① 补回 pos/stretch/track 三路弹簧积分（上一版删拖影代码时被误删，导致所有开关完全不动）
#   ② 逐帧局部重绘改为「干净基准 + 先擦后贴 + 居中偏移」，消除错位与残影
#   ③ 开关下方新增结果短横（绿=成功 2s，琥珀=失败常驻），肉眼可确认是否生效
# beta130：exe 固定名 WeChatNotifier.exe（不带版本号，自启/快捷方式/升级都不再断链）；
#          内置微信自动登录程序 _internal\wxlogin\WeChatAutoLogin.exe；红包虚影修复；日志白名单
# beta11：
#   ① 开关动效：强调色改为「真实生效后」才上，锁定时长按生效耗时解锁
#   ② 开关逐帧局部重绘的擦除源改用完整成图，修下排按钮被抹掉一角的错位
#   ③ 检测更新只走 api.github.com，失败给「夸克网盘 / 稍后再试」两条路
# beta10：
#   ① 微信自动登录并入主程序（计划任务跑 WeChatNotifier.exe --wxlogin --delay-run），
#      删掉 _internal\wxlogin\WeChatAutoLogin.exe，省 9.24MB
#   ② 更新检查改用 winhttp.dll（winhttp_get.py），排除 ssl/_ssl/_hashlib，再省 5.93MB
from PyInstaller.utils.hooks import collect_all

# beta2：
#   ① 补回 pos/stretch/track 三路弹簧积分（上一版删拖影代码时被误删，导致所有开关完全不动）
#   ② 逐帧局部重绘改为「干净基准 + 先擦后贴 + 居中偏移」，消除错位与残影
#   ③ 开关下方新增结果短横（绿=成功 2s，琥珀=失败常驻），肉眼可确认是否生效
# beta130：内置自动登录 exe + 默认 config.ini 一起进 _internal\wxlogin
datas = [
    ('data/notify.wav', 'data'),
    ('data/wechat_new.ico', 'data'),
    ('wxlogin_build/config.ini', 'wxlogin'),
]
binaries = []
hiddenimports = ['pythoncom', 'PIL', 'PIL.Image', 'PIL.ImageDraw', 'PIL.ImageFont', 'wechat_uia', 'PIL.PngImagePlugin', 'PIL.ImageFile', 'PIL.ImagePalette', 'PIL._imaging',
                 # beta10：微信自动登录并入主程序（--wxlogin 分支），这些必须一起收
                 'wxlogin_core', 'wx_uia_gate', 'winhttp_get',
                 'win32api', 'win32con', 'win32gui', 'win32process', 'comtypes',
                 # _hashlib 被排除后 hashlib.sha256 走内置实现，这几个必须显式带上
                 '_sha256', '_sha512', '_sha1', '_md5']
tmp_ret = collect_all('uiautomation')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]

a = Analysis(
    ['wechat_notifier.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=[
        # beta8 瘦身：原参数名误写为 exclude（PyInstaller 只认 excludes），整段排除从未生效，
        # numpy 26MB / AVIF 7.5MB 等一直被打进包里。此处更正拼写并逐项核对源码用法：
        # ImageGrab 是 _gdi_grab 的兜底路径、ImageMath 被滤镜链引用、PyAccess 被像素访问引用，故不再排除。
        'numpy', 'numpy.core', 'numpy.libs', 'numpy.random', 'numpy.fft', 'numpy.linalg', 'scipy', 'pandas', 'matplotlib', 'sympy',
        'xml', 'xml.etree.ElementTree', 'xml.parsers.expat', '_elementtree', 'pyexpat',
        'unittest', 'doctest', 'pydoc', 'lib2to3', 'distutils', 'setuptools', 'pkg_resources', 'html',
        'tkinter.tix', 'tkinter.turtle', 'tkinter.dnd', 'tkinter.messagebox', 'tkinter.filedialog', 'tkinter.simpledialog', 'tkinter.colorchooser', 'tkinter.scrolledtext',
        # beta9 修正：select 被 selectors/http.client 依赖（缺则检查更新永久「连接中」）；
        # decimal 被 comtypes.automation 顶层 import（缺则 UIA 全崩、弹窗永不触发）。两者必须保留。
        'bz2', 'lzma', '_bz2', '_lzma',
        # beta10 第二刀：更新检查改走 winhttp.dll，Python 侧不再需要 TLS 栈，
        # 排除后 libssl-3.dll / libcrypto-3.dll / _ssl.pyd / _hashlib.pyd 共约 5.93MB 不再入包。
        # hashlib 仍保留：它缺 _hashlib 会自动回退到内置 _sha256，安装包 sha256 校验不受影响。
        'ssl', '_ssl', '_hashlib',
        'PIL._avif', 'PIL._webp', 'PIL._imagingcms', 'PIL.ImageCms', 'PIL.PdfParser', 'PIL.MpoImagePlugin', 'PIL.ImageQt', 'PIL.ImageTk', 'PIL.ImageShow', 'PIL.FitsImagePlugin', 'PIL.Jpeg2KImagePlugin', 'PIL.TiffImagePlugin',
        # v0.3.6 瘦身第一刀：win32ui / pythonwin 是 pywin32 的 MFC 窗口扩展与 PythonWin IDE 组件，
        # 只服务图形 IDE；本程序界面全部 tkinter + GDI 自绘，全工程零 import（win32com 仍需保留，
        # wxlogin_core 用 win32com.client 走 UIA）。排除后少 1.07MB。
        'win32ui', 'pythonwin', 'pywin32_testutil'
    ]
)
pyz = PYZ(a.pure)


# 32 位 UIAutomation 代理 DLL（64 位不加载）
def _drop(items, pred, what):
    keep = []
    for it in items:
        try:
            p = it[0]
        except Exception:
            p = ''
        if pred(p):
            continue
        keep.append(it)
    return keep


a.binaries = _drop(a.binaries, lambda p: "UIAutomationClient_VC140_X86" in p, "32位 UIAutomation DLL")

# v0.3.6 瘦身第二刀（兜底）：win32ui / pythonwin 若仍被 hook 收进来，按路径剔除
a.binaries = _drop(a.binaries,
                   lambda p: ("win32ui" in p.lower()) or ("pythonwin" in p.lower()),
                   "pywin32 IDE 组件")

# v0.3.6 瘦身第三刀：Tcl 的 tzdata（609 个文件，只服务 clock -timezone）
# 与 msgs（127 个文件，只服务 Tcl 错误信息本地化）。本程序 tk 只当窗口容器，
# 不调用 clock format、不显示 Tcl 原生报错文本，两者确定用不上。
a.datas = _drop(a.datas,
                lambda p: ("_tcl_data/tzdata/" in p.replace("\\", "/"))
                          or ("_tcl_data/msgs/" in p.replace("\\", "/")),
                "Tcl tzdata / msgs")

exe = EXE(
    pyz, a.scripts, [], exclude_binaries=True, name='WeChatNotifier', debug=False, bootloader_ignore_signals=False, strip=False, upx=True, console=False, disable_windowed_traceback=False, argv_emulation=False, target_arch=None, codesign_identity=None, entitlements_file=None, icon=['data\\wechat_new.ico'], version='version_info_beta025d.txt'
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=True, upx_exclude=[], name='WeChatNotifier')
