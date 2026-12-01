# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_all

# v0.3.2：移除全局热键，关闭态点击托盘不再激活微信
datas = [('data/notify.wav', 'data'), ('data/wechat_new.ico', 'data')]
binaries = []
hiddenimports = ['pythoncom', 'PIL', 'PIL.Image', 'PIL.ImageDraw', 'PIL.ImageFont',
                 # gate 判定层是函数内延迟 import，显式声明避免被裁掉
                 'wechat_uia']
tmp_ret = collect_all('uiautomation')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]


a = Analysis(
    ['wechat_notifier.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # 弹窗抗锯齿需要 Pillow，不再整体排除 PIL；
    # 仅裁剪与渲染无关的模块/插件以控制体积（保留 _imaging / _imagingft 等核心）
    excludes=[
        'PIL.ImageQt', 'PIL.ImageTk', 'PIL.ImageShow', 'PIL.ImageGrab',
        'PIL._avif', 'PIL._webp', 'PIL.ImageSequence', 'PIL.PdfParser',
        'PIL.ImageMath', 'PIL.MpoImagePlugin', 'PIL.PyAccess',
        # v0.3.1：以下模块源码从未导入，PyInstaller 误收（warn 文件确认无真实引用）
        'xml', 'xml.etree.ElementTree', 'xml.parsers.expat', '_elementtree',
        'unittest', 'doctest', 'pydoc', 'lib2to3', 'test',
        'tkinter.tix', 'tkinter.turtle', 'tkinter.dnd',
        'tkinter.messagebox', 'tkinter.filedialog', 'tkinter.simpledialog',
        'tkinter.colorchooser', 'tkinter.scrolledtext',
        # 注意：select（subprocess/selectors 依赖）、decimal（comtypes.automation 依赖）、
        # bz2/lzma（zipfile/shutil 条件依赖）、PIL.ImageCms（PIL.Image 引用）
        # 均不可排除，否则打包态运行时会 ImportError。
        'numpy', 'scipy', 'numpy.core', 'numpy.libs',
    ],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

# _tk_data/images 是 Tk 发行版自带示例图（logo*.gif 等），运行时不加载，剔除
def _drop(seq, pred, label):
    keep = [d for d in seq if not pred(str(d[0]).replace("\\", "/"))]
    print("[spec] 剔除 %s %d 项" % (label, len(seq) - len(keep)))
    return keep


a.datas = _drop(a.datas, lambda p: p.startswith("_tk_data/images"), "_tk_data/images")
# Tcl 时区库：程序不使用 Tcl 的 clock 命令
a.datas = _drop(a.datas, lambda p: "/tzdata/" in p or p.endswith("/tzdata"), "Tcl tzdata")
# Tcl 本地化错误消息：缺失时自动回退英文
a.datas = _drop(a.datas, lambda p: "/msgs/" in p and p.lower().endswith(".msg"), "Tcl msgs")
# Tcl 测试包（tcltest-*.tm）
a.datas = _drop(a.datas, lambda p: p.lower().endswith(".tm"), "Tcl 测试包")
# 32 位 UIAutomation 代理 DLL：本程序为 64 位，永不加载
a.binaries = _drop(a.binaries, lambda p: "UIAutomationClient_VC140_X86" in p, "32位 UIAutomation DLL")

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='WeChatNotifier_v0.3.2',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    # GUI 子系统：避免双击时先闪一个控制台窗口
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['data\\wechat_new.ico'],
    # v0.3.1：写入 exe 版本资源，「检测更新」在打包态读的就是这里的版本
    version='version_info_v0.3.2.txt',
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='WeChatNotifier_v0.3.2',
)
