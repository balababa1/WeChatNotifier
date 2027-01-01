; WeChatNotifier 安装包脚本
; AppId 一经发布必须永远固定，改动会导致覆盖安装识别不到旧路径，变成装出两份

#define MyAppName "WeChatNotifier"
#define MyAppVersion "1.0.0"
#define MyAppExeName "WeChatNotifier.exe"
#define MyAppPublisher "balababa1"
#define SrcDir "target\release"

[Setup]
AppId={{A7F3C2E8-5B41-4D96-8E23-1C6D9B4F7A50}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
; 始终显示安装目录页，允许用户自行改路径（支持中文路径与自定义盘符）
DisableDirPage=no
; 覆盖安装时优先使用注册表中记录的旧安装目录
UsePreviousAppDir=yes
; 单用户安装，不需要管理员权限，不触发 UAC
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=commandline
; 卸载时保留用户数据目录，此处仅登记程序本体
UninstallDisplayName={#MyAppName}
UninstallDisplayIcon={app}\{#MyAppExeName}
SetupIconFile=data\wechat_new.ico
OutputDir=release
OutputBaseFilename={#MyAppName}_Setup_v{#MyAppVersion}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
; 不显示语言选择页：默认走 [Languages] 第一条（简体中文），英文条目保留不删
ShowLanguageDialog=no
; Restart Manager 一律关闭（0.3.7 起）：
; RM 一旦开启，覆盖安装时只要它认为有程序占用待更新文件，就会插入一页
; 「以下应用程序正在使用将被安装程序更新的文件」，要求用户在
; 「自动关闭应用程序 / 不要关闭应用程序」之间二选一 —— 用户把覆盖安装视为
; 默认同意，这页纯属打扰，默认项选错还会装成「exe 换新、_internal 仍旧」。
; 关闭 RM 后该页彻底消失；停旧进程全部交给 [Code] 段的自定义静默强杀。
; 0.3.8 起一律不用 taskkill 的 /T（树杀）：自动更新时本安装器就是被更新的那个
; WeChatNotifier.exe 的子进程，/T 会连自己一起结束 —— 表现为日志停在
; 「已发起 taskkill …RC=259」（STILL_ACTIVE），exe 与 _internal 一个字节都没换，
; 用户侧看到的就是「更新失败、什么都没发生」。只杀目标 PID/映像名，不动子树。
; RestartApplications 保持 no：重启时机统一由 [Code] 段 ssDone 的 ShouldAutoStart 控制
; （0.3.8 起不再用 [Run] postinstall，理由见 [Run] 段注释）。
CloseApplications=no
RestartApplications=no
; 安装日志写到 %TEMP%\Setup Log*.txt，便于事后核对停进程与删除各步的实际结果
SetupLogging=yes
; 允许任意架构安装（PyInstaller 产物为 x64，但不锁死目录解析）
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "chinesesimplified"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

; 桌面快捷方式不使用 [Tasks] 段：改为在安装完成页提供一个默认不勾选的复选框，
; 由 [Code] 段的 NextButtonClick 按用户勾选情况创建。
; 这样既不会默认往桌面塞图标，也不会在覆盖安装时因为任务未勾选而删掉已有图标。

[InstallDelete]
; 旧版 exe 名自带版本号（WeChatNotifier_vX.Y.Z.exe），升级后文件名变化，
; 不删会残留旧 exe 造成新旧双实例；[Files] 的写入在删除之后，不会自删
Type: files; Name: "{app}\WeChatNotifier*.exe"
; 旧版自启脚本（wscript + 写死版本号 exe）一并清掉，否则升级后开机仍会去跑它
Type: files; Name: "{app}\data\start_hidden.vbs"
; beta10：微信自动登录已并入主程序（计划任务改跑 WeChatNotifier.exe --wxlogin --delay-run），
; 旧版独立 exe 必须删掉，否则升级后白白残留 9.24MB，旧任务分支还可能被误拉起
Type: files; Name: "{app}\_internal\wxlogin\WeChatAutoLogin.exe"
; beta10：更新检查改走 winhttp.dll（winhttp_get.py），Python 侧 TLS 栈整体下线，
; 旧版残留的 libssl-3.dll / libcrypto-3.dll / _ssl.pyd / _hashlib.pyd 合计约 5.93MB 一并清掉
Type: files; Name: "{app}\_internal\libssl-3.dll"
Type: files; Name: "{app}\_internal\libcrypto-3.dll"
Type: files; Name: "{app}\_internal\_ssl.pyd"
Type: files; Name: "{app}\_internal\_hashlib.pyd"
; v0.3.6 瘦身：spec 已 exclude win32ui/pythonwin，并剔除 _tcl_data 的 tzdata/msgs，
; 从旧版直接升级时旧文件不会被自动覆盖消失，这里先清掉，避免升级后体积回涨
Type: files; Name: "{app}\_internal\win32ui.pyd"
Type: filesandordirs; Name: "{app}\_internal\pythonwin"
Type: filesandordirs; Name: "{app}\_internal\_tcl_data\tzdata"
Type: filesandordirs; Name: "{app}\_internal\_tcl_data\msgs"
; Rust 单文件重写：从 Python 旧版覆盖升级时，彻底清掉不再使用的 PyInstaller 运行时目录（在停旧进程之后执行）
Type: filesandordirs; Name: "{app}\_internal"
; 根目录遗留日志兜底（非专属目录跳过硬清理时也能删掉旧 update.log 等）
Type: files; Name: "{app}\*.log"

[Files]
; 程序本体
; 不带 restartreplace：该标志会让复制失败的文件登记为「重启后替换」，
; 表面安装成功、实际版本没换，属于最难排查的一种假成功。
; 旧实例已在 CurStepChanged(ssInstall) 里被静默强杀干净，文件必然可写，
; 万一仍被占用就如实报错中止，不掩盖问题。（0.3.8：强杀不再用 /T，见 [Setup] 段说明）
; Rust 单文件成品：图标与提示音内嵌于 exe（resources::ensure_extracted 运行时释放到 data），无需 _internal 目录
Source: "{#SrcDir}\{#MyAppExeName}"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
; 开始菜单快捷方式固定创建；桌面快捷方式由完成页复选框触发，见 [Code] 段
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"

[Run]
; 交互安装默认勾选启动；/SILENT 与交互安装都会启动，/VERYSILENT 只有显式 /AUTOSTART=1 才启动
; （自动更新流程由主程序拉起安装包，固定传 /SILENT /NORESTART /AUTOSTART=1）
Filename: "{app}\{#MyAppExeName}"; Description: "立即启动 {#MyAppName}"; Flags: nowait postinstall; Check: ShouldAutoStart

[UninstallDelete]
; 卸载目标：程序本体、运行依赖、快捷方式、注册表项、计划任务全部清除；
; 个人数据（settings.json / chat-records.json）与运行副产物统一放在 {app}\data 下，
; 卸载时整目录删除 —— 卸载即清空，不保留配置与聊天记录，也不再弹窗询问。
; 条目按书写顺序执行，先子后父，最后才删空目录。

; 1) 桌面快捷方式由完成页复选框创建，未在 [Icons] 登记，必须在此手动删
Type: files; Name: "{autodesktop}\{#MyAppName}.lnk"
; 2) 开始菜单快捷方式 [Icons] 已登记会自动删，这条用于兜底旧版本遗留
Type: files; Name: "{autoprograms}\{#MyAppName}.lnk"
; 3) 整个 data 目录：整目录删除。settings.json、chat-records.json、日志、诊断、
;    进程号、临时配置、托盘与预览缓存全在其中，卸载后一律不留。
;    目录由程序自己创建、路径固定为 {app}\data，不会波及安装目录外的任何位置。
Type: filesandordirs; Name: "{app}\data"
; 4) 运行依赖目录兜底：进程占用导致安装记录删不掉时，卸载阶段再整体删一遍
Type: filesandordirs; Name: "{app}\_internal"
; 5) 同目录其他版本的遗留可执行文件（只匹配本程序命名，不碰目录内其他文件）
Type: files; Name: "{app}\WeChatNotifier*.exe"
; 旧版自启脚本（wscript + 写死版本号 exe）一并清掉，否则升级后开机仍会去跑它
Type: files; Name: "{app}\data\start_hidden.vbs"
; 5.1) 软件目录下的日志兜底：旧版本自动更新会写 update.log（2026-12-09 已停写），
;      这条只用于清旧版本遗留，新版本不再产生该文件
Type: files; Name: "{app}\*.log"
; 5.2) 迁到根目录的扫码登录配置（安装时从 _internal 迁出，卸载时一并清除；
;      必须在 dirifempty 之前删掉，否则目录非空会残留整个安装文件夹）
Type: files; Name: "{app}\config.ini"
; 5.3) 自动更新留下的待验证标记（更新流程写在本目录，卸载时一并清掉）；
;      注意：此文件绝对不能加进 InstallDelete，否则自动更新核对标记会被清掉
Type: files; Name: "{app}\update_pending.json"
; 6) 安装目录自身：data 已在上面整目录删除，此处仅在已空时才删 {app}
Type: dirifempty; Name: "{app}"

[Code]
{ ─────────────────────────────────────────────────────────────────────────────
  覆盖安装前停掉正在运行的后台实例。

  设计要点（为什么这么写）：
  1) 进程存在性判断用 Inno 内置 CheckForMutexes，不依赖任何外部程序。
     程序内部 CreateMutexW 创建了 Global\WeChatNotifier_BG_v4，随进程结束自动消失，
     比按进程名匹配可靠（进程名带版本号，跨版本对不上）。
  2) 优雅退出走程序自带的 settings.json 通道：写入 exit_requested=true 后，
     程序每 2000ms 轮询一次，命中会先 _flush_records() 落盘再退出，不丢未保存的记录。
  3) settings.json 用 UTF-8 读写（程序用 utf-8-sig 读，兼容 BOM），
     切勿用 LoadStringFromFile 按 ANSI 读，否则含中文的配置会被读坏后写穿。
  4) 全部核心逻辑只用 Inno 内置函数，任何 Windows 上都能跑；
     仅最后的强杀兜底才调用系统自带的 powershell.exe（Win7 SP1 起必有），
     绝不依赖 PowerShell 7。强杀兜底失败也不会把安装搞坏，只提示用户手动结束。
  5) 残留清理不用做：程序每次启动都会先 _patch_settings(exit_requested=False)，
     强杀留下的 true 标记会在下次启动时被自动复位。
  ───────────────────────────────────────────────────────────────────────────── }

{ 前向声明：Inno 的 Pascal Script 是单遍编译，函数必须先声明后使用。
  下面这些工具函数之间存在交叉调用（例如 QueryNotifierProcs 里用到 LastPosOf、
  WriteProbeScript 里用到 LoadJsonText / SaveJsonText），按依赖顺序排都排在前面
  会让代码可读性变差，干脆统一在此前置声明，正文里按逻辑分组实现。 }
procedure ArrPush(var A: TArrayOfString; var N: Integer; const S: String); forward;
function SplitLines(const S: String): TArrayOfString; forward;
function ParseField(const Line: String; Index: Integer): String; forward;
procedure WriteProbeScript(const Ps1, OutFile: String); forward;
function QueryNotifierProcs(): TArrayOfString; forward;
function SilentKillNotifier(const Phase: String): Boolean; forward;
procedure EarlyProbeNotifier(); forward;
function CmdToSettingsPath(const Cmd: String): String; forward;
function BuildSettingsCandidates(const Procs: TArrayOfString): TArrayOfString; forward;
function BStr(const B: Boolean): String; forward;
function LastPosOf(const Sub, S: String): Integer; forward;
function LoadJsonText(const Path: String; var S: String): Boolean; forward;
function SaveJsonText(const Path: String; const S: String): Boolean; forward;
function MarkExitRequested(const Path: String): Boolean; forward;

{ 装完是否自动启动新版：
  交互安装默认启动；/SILENT 也启动；/VERYSILENT 默认不启动，除非显式 /AUTOSTART=1。
  自动更新流程由主程序拉起安装包，固定带 /SILENT /NORESTART /AUTOSTART=1，
  实现「退出旧进程 → 静默覆盖安装 → 自动启动新版」闭环。}
function ShouldAutoStart(): Boolean;
begin
  Result := (not WizardSilent) or (ExpandConstant('{param:AUTOSTART|0}') = '1');
end;

{ 是否创建桌面快捷方式：默认不建（0）。
  自动更新固定走 /VERYSILENT，向导页根本不显示，完成页复选框永远不会出现，
  于是旧实现「默认不建」在自动更新链路是天然成立的 —— 但那也意味着静默安装
  永远没有选择权。0.3.8 起把它变成显式开关：
    - 交互安装：完成页复选框，默认不勾，用户想要自己勾；
    - 静默安装：只有命令行带 /DESKTOPICON=1 才建，不带就一个图标都不落桌面。
  这样「默认不建」是代码保证的行为，而不是靠向导页不显示这种副作用。 }
function WantDesktopIcon(): Boolean;
begin
  Result := ExpandConstant('{param:DESKTOPICON|0}') = '1';
end;

{ 是否由主程序的自动更新流程拉起：主程序 _spawn_updater_installer 固定带 /UPDATING=1。
  这是安装器分辨「谁把我拉起来的」的唯一依据，两条路径的停旧进程策略完全不同：
    - 自动更新：被更新的旧实例在拉起安装器后立刻 os._exit(0)，互斥体与 exe 句柄
      一两百毫秒内必然释放，所以只需 1 秒兜底；而且 /VERYSILENT 下 WizardForm 为 nil，
      没有任何窗口可见，写文案也没有观察者。
    - 手工双击：旧实例在托盘常驻、不会自己退，旧实现等满 15 秒纯属白等，
      用户看到的就是「点了安装卡十几秒」。这条路径等待上限为 0，直接进 ssInstall 强杀。 }
function IsAutoUpdate(): Boolean;
begin
  Result := ExpandConstant('{param:UPDATING|0}') = '1';
end;

const
  { 程序内部 MUTEX_NAME 与此一致；Global\ 需要创建全局命名空间的权限，
    普通用户态下可能创建在会话命名空间，所以两种都查一遍。
    Panel 互斥体只在「面板独立进程」模式下出现，一并纳入判定，
    避免主实例已退、面板进程还在占着 _internal 的情况 }
  NotifierMutex   = 'Global\WeChatNotifier_BG_v4,WeChatNotifier_BG_v4,Global\WeChatNotifier_Panel_v1';
  { 程序退出轮询间隔 2000ms，留足余量等它落盘（12s = 6 个轮询周期） }
  WaitTotalMs     = 12000;
  WaitSliceMs     = 250;
  { 0.3.9：安装前等旧实例自己退出，上限按「谁拉起的」分两条路径，不再一律 15s。
    自动更新：旧实例已主动 os._exit，1s 只是兜底（实测 120ms 内即释放）。
    手工双击：旧实例常驻托盘不会自退，等待上限 0，直接转 ssInstall 强杀。 }
  PreInstallWaitAutoMs   = 1000;
  PreInstallWaitManualMs = 0;
  { 强杀后最多重试 3 轮，每轮杀完再等 4s 让 mutex 释放 }
  KillRounds      = 3;
  KillWaitMs      = 4000;
  { 静默强杀后轮询互斥体释放的分片粒度，只用于确认句柄关掉，不做用户可见等待 }
  KillStepMs      = 250;
  { 安装前强杀的互斥体确认粒度：100~150ms，够密到「一个分片内就能发现已释放」，
    又不至于把 CheckForMutexes 空转到吃 CPU。实测单次探测 0.2~10ms }
  KillPollMs      = 120;
  { 安装前强杀阶段最多等这么久。taskkill 用不等待方式发起后，句柄通常在
    一两百毫秒内释放；这里只做上限保护，超出就交给安装页复检兜底 }
  KillPollCapMs   = 1500;
  AppUninstallKey = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{A7F3C2E8-5B41-4D96-8E23-1C6D9B4F7A50}_is1';

var
  { 完成页的「创建桌面快捷方式」复选框，默认不勾选 }
  DesktopShortcutCheck: TNewCheckBox;
  { 启动阶段那次探测只跑一次，结果只用于写日志 }
  EarlyProbeDone: Boolean;
  EarlyProbeFound: Boolean;
  { 停进程等待期间是否接管安装页的 StatusLabel / ProgressGauge }
  KillProgressActive: Boolean;
  { 0.3.9：等待文案同时写到窗口标题栏。原因见 BeginKillProgress 的注释：
    「正在准备安装」页的 StatusLabel 会被 Inno 自己的准备文案覆盖，
    标题栏是这页唯一能稳定显示自定义文字的位置 }
  KillCaptionBase: String;
  KillOriginalCaption: String;
  KillCaptionSaved: Boolean;

{ 0.3.7 起：安装器启动阶段只探测、只记日志，不做任何终止动作。
  用户在向导第一页之前双击安装包，可能只是想看看版本然后取消安装；
  此时若把旧实例杀掉就是纯副作用。真正的结束动作挪到用户点「安装」之后
  （CurStepChanged(ssInstall) 的 InstallPhaseKill），并在安装页上显示进度。
  这里只回答「启动那一刻有没有旧实例在跑」，写进安装日志供事后核对。 }
procedure EarlyProbeNotifier();
begin
  if EarlyProbeDone then Exit;
  EarlyProbeDone := True;
  EarlyProbeFound := CheckForMutexes(NotifierMutex);
  if EarlyProbeFound then
    Log('WeChatNotifier[启动探测]: 检测到旧实例在运行（互斥体被占用）；本阶段不结束进程，等用户点「安装」后再处理')
  else
    Log('WeChatNotifier[启动探测]: 未检测到旧实例在运行，无需停进程');
end;

{ 完成页追加一个默认不勾选的桌面快捷方式复选框。
  不用 [Tasks] 段的原因：任务勾选状态在覆盖安装时若为未选，Inno 会把上次
  由该任务创建的桌面图标当作不再需要的文件删掉，用户会莫名少一个图标；
  放到完成页由用户当场决定，就不存在这个副作用。 }
procedure InitializeWizard();
begin
  { 0.3.7 起启动阶段只探测、不杀进程：这里只留一条日志，允许用户看完就取消 }
  EarlyProbeNotifier();

  DesktopShortcutCheck := TNewCheckBox.Create(WizardForm);
  DesktopShortcutCheck.Parent := WizardForm.FinishedPage;
  DesktopShortcutCheck.Left := WizardForm.FinishedLabel.Left;
  DesktopShortcutCheck.Top := WizardForm.FinishedLabel.Top + WizardForm.FinishedLabel.Height + ScaleY(10);
  DesktopShortcutCheck.Width := WizardForm.FinishedPage.Width - ScaleX(16);
  DesktopShortcutCheck.Height := ScaleY(17);
  DesktopShortcutCheck.Caption := '在桌面创建快捷方式';
  DesktopShortcutCheck.Checked := WantDesktopIcon();
  { 完成页原有的「立即启动」复选框往下让位，避免和上面的复选框重叠 }
  WizardForm.RunList.Top := DesktopShortcutCheck.Top + DesktopShortcutCheck.Height + ScaleY(14);
end;

{ 用 Windows 自带的 WScript.Shell 建快捷方式，不依赖任何第三方工具 }
function CreateDesktopShortcut(): Boolean;
var
  Wsh, Lnk: Variant;
  LnkPath, Target: String;
begin
  Result := False;
  LnkPath := ExpandConstant('{autodesktop}\{#MyAppName}.lnk');
  Target := ExpandConstant('{app}\{#MyAppExeName}');
  try
    Wsh := CreateOleObject('WScript.Shell');
    Lnk := Wsh.CreateShortcut(LnkPath);
    Lnk.TargetPath := Target;
    Lnk.WorkingDirectory := ExpandConstant('{app}');
    Lnk.IconLocation := Target + ',0';
    Lnk.Description := '{#MyAppName}';
    Lnk.Save;
    Result := True;
  except
    Result := False;
  end;
end;

{ 点「完成」时按勾选情况建快捷方式；静默安装不经过此页，即不会建，符合默认不勾选的语义 }
function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if CurPageID = wpFinished then
  begin
    if DesktopShortcutCheck.Checked then
    begin
      if not CreateDesktopShortcut() then
        MsgBox('创建桌面快捷方式失败，可稍后手动创建。', mbInformation, MB_OK);
    end;
  end;
end;

{ 定位正在运行的那一份实例的 settings.json：
  优先用注册表记录的旧安装目录（运行中的可能是旧版本、装在旧路径），
  读不到再退回本次安装目录。
  注意：这只是「候选之一」，运行实例未必是这个路径，见 BuildSettingsCandidates }
function NotifierSettingsPath(): String;
var
  PrevDir: String;
begin
  PrevDir := '';
  RegQueryStringValue(HKA, AppUninstallKey, 'InstallLocation', PrevDir);
  if (PrevDir = '') or (not FileExists(AddBackslash(PrevDir) + 'data\settings.json')) then
    PrevDir := ExpandConstant('{app}');
  Result := AddBackslash(PrevDir) + 'data\settings.json';
end;

{ ── 运行实例发现机制（0.3.6beta2 新增）─────────────────────────────────

  beta1 覆盖安装失败的根因：
  停进程链路的两条腿都只认「安装版」形态，一旦运行实例不是安装版就全失效。
    腿一 优雅退出：只往注册表 InstallLocation 指向的 data\settings.json 写
         exit_requested，可运行的进程读的是它自己所在目录的配置 —— 源码模式
         跑 pythonw.exe wechat_notifier.py 时读的是源码目录那份，退出标记
         写进了没人监视的文件，白等 9 秒。
    腿二 强杀兜底：只按进程名 WeChatNotifier_v* / WeChatNotifier 匹配，
        源码模式的进程名是 pythonw.exe，永远匹配不到，Stop-Process 空跑。
  两条腿都失效后只能弹窗要求用户手动结束进程，覆盖安装就此卡死。
  （0.3.7 起改为不等待、直接按真实 PID 静默强杀，见 SilentKillNotifier。）

  修复思路：不再猜路径和进程名，改为「先问系统」—— 枚举真正持有本程序
  特征的进程（名字匹配或命令行含 wechat_notifier.py），从它们的可执行
  目录与命令行反推配置路径，再按 PID 精确结束。 }
procedure ArrPush(var A: TArrayOfString; var N: Integer; const S: String);
begin
  if N >= GetArrayLength(A) then
    SetArrayLength(A, N + 8);
  A[N] := S;
  N := N + 1;
end;

function SplitLines(const S: String): TArrayOfString;
var
  T: String;
  P, N: Integer;
  A: TArrayOfString;
begin
  SetArrayLength(A, 0);
  N := 0;
  T := S;
  StringChangeEx(T, #13#10, #10, True);
  StringChangeEx(T, #13, #10, True);
  while T <> '' do
  begin
    P := Pos(#10, T);
    if P = 0 then
    begin
      ArrPush(A, N, T);
      T := '';
    end
    else
    begin
      ArrPush(A, N, Copy(T, 1, P - 1));
      T := Copy(T, P + 1, Length(T) - P);
    end;
  end;
  SetArrayLength(A, N);
  Result := A;
end;

{ 取一行里第 Index 个 | 之后、下一个 | 之前的字段（Index 从 1 开始） }
function ParseField(const Line: String; Index: Integer): String;
var
  P, I, StartPos, EndPos: Integer;
begin
  Result := '';
  StartPos := 1;
  for I := 1 to Index do
  begin
    P := Pos('|', Copy(Line, StartPos, Length(Line) - StartPos + 1));
    if P = 0 then
    begin
      { 最后一个字段没有右边界：整段剩余都算 }
      Result := Copy(Line, StartPos, Length(Line) - StartPos + 1);
      Exit;
    end;
    EndPos := StartPos + P - 1;
    if I = Index then
    begin
      Result := Copy(Line, StartPos, EndPos - StartPos);
      Exit;
    end;
    StartPos := EndPos + 1;
  end;
end;

{ 把探测脚本写到临时目录。脚本内容全 ASCII，路径由参数传入并转义单引号，
  避免中文安装路径在 ANSI/UTF-8 之间转换出错。 }
procedure WriteProbeScript(const Ps1, OutFile: String);
var
  S, Q: String;
begin
  { PowerShell 单引号字符串里，单引号本身用两个单引号转义 }
  Q := OutFile;
  StringChangeEx(Q, '''', '''''', True);
  S :=
    '$out = ''' + Q + '''' + #13#10 +
    'if (Test-Path -LiteralPath $out) { Remove-Item -LiteralPath $out -Force -ErrorAction SilentlyContinue }' + #13#10 +
    '$rows = New-Object System.Collections.ArrayList' + #13#10 +
    'foreach ($p in @(Get-CimInstance Win32_Process)) {' + #13#10 +
    '  $nm = '''' ; if ($p.Name) { $nm = $p.Name }' + #13#10 +
    '  $cmd = '''' ; if ($p.CommandLine) { $cmd = $p.CommandLine }' + #13#10 +
    '  $dir = '''' ; if ($p.ExecutablePath) { $dir = Split-Path -Parent $p.ExecutablePath }' + #13#10 +
    '  $hit = $false' + #13#10 +
    '  if (($nm -like ''WeChatNotifier*'') -and ($nm -notlike ''*Setup*'') -and ($nm -notlike ''unins*'')) { $hit = $true }' + #13#10 +
    '  if ($cmd -like ''*wechat_notifier.py*'') { $hit = $true }' + #13#10 +
    '  if ($hit) { [void]$rows.Add((''{0}|{1}|{2}'' -f $p.ProcessId, $dir, $cmd)) }' + #13#10 +
    '}' + #13#10 +
    '$rows | Set-Content -LiteralPath $out -Encoding UTF8' + #13#10;
  SaveJsonText(Ps1, S);
end;

{ 枚举候选进程，返回每行 PID|可执行目录|完整命令行 }
function QueryNotifierProcs(): TArrayOfString;
var
  PsExe, Ps1, OutFile, S: String;
  RC: Integer;
begin
  SetArrayLength(Result, 0);
  PsExe := ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe');
  if not FileExists(PsExe) then Exit;
  Ps1 := ExpandConstant('{tmp}\wn_procs.ps1');
  OutFile := ExpandConstant('{tmp}\wn_procs.txt');
  DeleteFile(OutFile);
  WriteProbeScript(Ps1, OutFile);
  if not FileExists(Ps1) then Exit;
  Exec(PsExe,
    '-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File "' + Ps1 + '"',
    '', SW_HIDE, ewWaitUntilTerminated, RC);
  S := '';
  if FileExists(OutFile) and LoadJsonText(OutFile, S) then
    Result := SplitLines(S);
  Log('WeChatNotifier: 进程探测到 ' + IntToStr(GetArrayLength(Result)) + ' 条记录');
end;

{ 从命令行里的 wechat_notifier.py 反推源码模式的配置路径 }
function CmdToSettingsPath(const Cmd: String): String;
var
  P, Q: Integer;
  S: String;
begin
  Result := '';
  if Cmd = '' then Exit;
  P := Pos('wechat_notifier.py', Cmd);
  if P <= 0 then Exit;
  S := Copy(Cmd, 1, P + Length('wechat_notifier.py') - 1);
  { 去掉前面的解释器路径：取最后一个空格之后的部分，再去掉引号 }
  Q := LastPosOf(' ', S);
  if Q > 0 then
    S := Copy(S, Q + 1, Length(S) - Q);
  S := RemoveQuotes(Trim(S));
  if S = '' then Exit;
  Result := AddBackslash(ExtractFileDir(S)) + 'data\settings.json';
  { 只接受确实存在的文件，避免拼出无意义路径 }
  if not FileExists(Result) then
    Result := '';
end;

{ 汇总所有可能的配置文件路径：注册表旧目录、本次安装目录、用户态默认位置、
  以及从每个候选进程反推出的路径。任一存在即可用于写退出标记。 }
function BuildSettingsCandidates(const Procs: TArrayOfString): TArrayOfString;
var
  Raw, Out2: TArrayOfString;
  N, M, I, K: Integer;
  PrevDir, P, CmdP, Line: String;
  Dup: Boolean;
begin
  SetArrayLength(Raw, 0);
  N := 0;

  PrevDir := '';
  if RegQueryStringValue(HKA, AppUninstallKey, 'InstallLocation', PrevDir) and (PrevDir <> '') then
    ArrPush(Raw, N, AddBackslash(PrevDir) + 'data\settings.json');
  ArrPush(Raw, N, ExpandConstant('{app}\data\settings.json'));
  ArrPush(Raw, N, ExpandConstant('{localappdata}\Programs\{#MyAppName}\data\settings.json'));
  ArrPush(Raw, N, ExpandConstant('{userappdata}\{#MyAppName}\data\settings.json'));

  for I := 0 to GetArrayLength(Procs) - 1 do
  begin
    Line := Trim(Procs[I]);
    if Line = '' then Continue;
    { 字段 2 = 可执行目录，字段 3 = 命令行 }
    P := ParseField(Line, 2);
    if P <> '' then
    begin
      CmdP := AddBackslash(P) + 'data\settings.json';
      if FileExists(CmdP) then ArrPush(Raw, N, CmdP);
    end;
    CmdP := CmdToSettingsPath(ParseField(Line, 3));
    if CmdP <> '' then ArrPush(Raw, N, CmdP);
  end;

  { 去重并只保留真实存在的文件 }
  SetArrayLength(Out2, 0);
  M := 0;
  for I := 0 to N - 1 do
  begin
    P := Raw[I];
    if not FileExists(P) then Continue;
    Dup := False;
    for K := 0 to M - 1 do
      if CompareText(Out2[K], P) = 0 then
      begin
        Dup := True;
        Break;
      end;
    if Dup then Continue;
    ArrPush(Out2, M, P);
  end;
  SetArrayLength(Out2, M);
  Log('WeChatNotifier: 候选配置 ' + IntToStr(M) + ' 个');
  for I := 0 to M - 1 do
    Log('WeChatNotifier:   候选[' + IntToStr(I) + '] = ' + Out2[I]);
  Result := Out2;
end;

{ 往 settings.json 里塞入 exit_requested = true
  实现方式是定位最后一个右花括号，在它前面插入字段，避免引入 JSON 解析器。
  文件不存在 / 解析不出结构就返回 False，交给强杀兜底 }
{ 注意：Pascal 的花括号注释遇到第一个右花括号就结束，
  所以注释正文里不能出现任何花括号字符 }
function BStr(const B: Boolean): String;
begin
  if B then Result := 'True' else Result := 'False';
end;

function LastPosOf(const Sub, S: String): Integer;
var
  I: Integer;
begin
  Result := 0;
  if Sub = '' then Exit;
  for I := Length(S) - Length(Sub) + 1 downto 1 do
    if Copy(S, I, Length(Sub)) = Sub then
    begin
      Result := I;
      Exit;
    end;
end;

{ 按 UTF-8 读写文本。
  Inno 6.7 的内置 LoadStringFromFile / SaveStringToFile 只接受 AnsiString（按系统
  代码页），没有带代码页参数的版本，用它处理含中文的 JSON 会写坏。这里改走
  Windows 自带的 ADODB.Stream，能显式指定 utf-8，不依赖任何第三方组件。
  ADODB 写 UTF-8 会带 BOM，读回时剥掉；程序侧用 utf-8-sig 读，带 BOM 也能识别。
  任一步失败都返回 False，调用方退回强杀兜底，不会把配置写坏。 }
function LoadJsonText(const Path: String; var S: String): Boolean;
var
  Stream: Variant;
begin
  Result := False;
  S := '';
  try
    Stream := CreateOleObject('ADODB.Stream');
    Stream.Charset := 'utf-8';
    Stream.Open;
    Stream.LoadFromFile(Path);
    S := Stream.ReadText(-1);
    Stream.Close;
    if (Length(S) > 0) and (S[1] = #$FEFF) then
      Delete(S, 1, 1);
    Result := True;
  except
    Result := False;
  end;
end;

function SaveJsonText(const Path: String; const S: String): Boolean;
var
  Stream: Variant;
begin
  Result := False;
  try
    Stream := CreateOleObject('ADODB.Stream');
    Stream.Charset := 'utf-8';
    Stream.Open;
    Stream.WriteText(S);
    Stream.SaveToFile(Path, 2);
    Stream.Close;
    Result := True;
  except
    Result := False;
  end;
end;

{ 往单个 settings.json 写 exit_requested=true。
  抽成独立函数，是为了让 RequestGracefulExit 能对「多个候选配置」逐个写 ——
  beta1 只写注册表 InstallLocation 那一份，运行的实例读的却是自己目录那份，
  退出标记等于写进了空处。 }
function MarkExitRequested(const Path: String): Boolean;
var
  S, Pre, Ins: String;
  Brace: Integer;
begin
  Result := False;
  if not FileExists(Path) then Exit;

  { settings.json 由程序以 UTF-8 写入，这里也必须按 UTF-8 读写。
    hotkey_key 等字段可能被面板写入中文（例如关掉热键时存的是「关闭」），
    所以不能假设配置是纯 ASCII，更不能按系统 ANSI 代码页读写 ——
    在非 936 代码页或 UTF-8 Beta 选项开启的机器上会把中文写坏。 }
  if not LoadJsonText(Path, S) then Exit;

  Brace := LastPosOf('}', S);
  if Brace = 0 then Exit;

  { 先把右花括号之前的内容去掉尾部空白，再在它后面补逗号并换行追加新成员，
    这样逗号不会掉到下一行行首，写回去的 JSON 保持正常缩进 }
  Pre := TrimRight(Copy(S, 1, Brace - 1));
  if (Pre <> '') and (Pre[Length(Pre)] <> '{') then
    Ins := ',' + #13#10 + '  "exit_requested": true' + #13#10
  else
    Ins := '"exit_requested": true' + #13#10;

  S := Pre + Ins + Copy(S, Brace, Length(S) - Brace + 1);
  Result := SaveJsonText(Path, S);
end;

{ 通知所有可能的运行实例退出：先枚举进程，再对每个真实存在的候选配置写标记。
  返回 True 表示至少成功写入一处（后续还要靠 WaitNotifierExit 确认真的退了）。 }
function RequestGracefulExit(): Boolean;
var
  Procs, Paths: TArrayOfString;
  I, Hit: Integer;
begin
  Result := False;
  Procs := QueryNotifierProcs();
  Paths := BuildSettingsCandidates(Procs);

  if GetArrayLength(Paths) = 0 then
  begin
    { 一个候选都没有：多半是进程以别的方式启动、配置在别处。
      这里不放弃，退回原逻辑再试一次注册表/安装目录那份 }
    if MarkExitRequested(NotifierSettingsPath()) then
    begin
      Log('WeChatNotifier: 无候选，退回单路径写标记成功');
      Result := True;
    end
    else
      Log('WeChatNotifier: 无候选且单路径写标记失败');
    Exit;
  end;

  Hit := 0;
  for I := 0 to GetArrayLength(Paths) - 1 do
  begin
    if MarkExitRequested(Paths[I]) then
    begin
      Hit := Hit + 1;
      Result := True;
      Log('WeChatNotifier: 已写入退出标记 -> ' + Paths[I]);
    end
    else
      Log('WeChatNotifier: 写退出标记失败 -> ' + Paths[I]);
  end;
  Log('WeChatNotifier: 退出标记命中 ' + IntToStr(Hit) + ' 处');
end;

{ 轮询等后台进程自己退出。TotalMs 可配，优雅退出与强杀后等 mutex 释放
  用不同时长：后者只需要确认句柄关掉，不必等满 12 秒 }
function WaitNotifierExit(const TotalMs: Integer): Boolean;
var
  Elapsed: Longint;
begin
  Elapsed := 0;
  while Elapsed < TotalMs do
  begin
    if not CheckForMutexes(NotifierMutex) then
    begin
      Result := True;
      Exit;
    end;
    Sleep(WaitSliceMs);
    Elapsed := Elapsed + WaitSliceMs;
  end;
  Result := not CheckForMutexes(NotifierMutex);
end;

{ 强杀兜底：按 PID 精确结束，不再依赖进程名。
  beta1 的做法是 Get-Process -Name 'WeChatNotifier_v*','WeChatNotifier' | Stop-Process，
  只要运行实例不叫这个名（源码模式是 pythonw.exe、或用户改过 exe 名）就一个都杀不到。
  现在改为：
    1) 用 QueryNotifierProcs 枚举（进程名匹配 + 命令行含 wechat_notifier.py 双条件）；
    2) taskkill /F /PID 逐个杀，不树杀子进程（0.3.8 起去掉 /T，理由见 [Setup] 段：
       自动更新时安装器本身是目标进程的子进程，/T 会连带把自己结束）；
    3) 每轮杀完等 KillWaitMs 让互斥体句柄真正释放，最多 KillRounds 轮。
  仍然不用 -Name 通配：安装器自身进程名以 WeChatNotifier 开头，通配会把自己杀穿，
  表现为安装以 -1 静默退出、无任何提示。 }
function ForceKillNotifier(): Boolean;
var
  Procs: TArrayOfString;
  Line, PidStr, TaskKill: String;
  I, Round, RC, Killed: Integer;
begin
  Result := False;
  TaskKill := ExpandConstant('{sys}\taskkill.exe');
  if not FileExists(TaskKill) then Exit;

  for Round := 1 to KillRounds do
  begin
    Procs := QueryNotifierProcs();
    Killed := 0;
    for I := 0 to GetArrayLength(Procs) - 1 do
    begin
      Line := Trim(Procs[I]);
      if Line = '' then Continue;
      PidStr := Trim(ParseField(Line, 1));
      if PidStr = '' then Continue;
      if Exec(TaskKill, '/F /PID ' + PidStr, '', SW_HIDE, ewWaitUntilTerminated, RC) then
      begin
        Killed := Killed + 1;
        Log('WeChatNotifier: 强杀 PID ' + PidStr + ' rc=' + IntToStr(RC));
      end
      else
        Log('WeChatNotifier: 调用 taskkill 失败 PID ' + PidStr);
    end;
    Log('WeChatNotifier: 第 ' + IntToStr(Round) + ' 轮强杀 ' + IntToStr(Killed) + ' 个');

    if not CheckForMutexes(NotifierMutex) then
    begin
      Result := True;
      Exit;
    end;
    if WaitNotifierExit(KillWaitMs) then
    begin
      Result := True;
      Exit;
    end;
    if Killed = 0 then
      Sleep(WaitSliceMs);
  end;
  Result := not CheckForMutexes(NotifierMutex);
end;


{ ── 等待期间的进度反馈（0.3.7 新增）────────────────────────────────────

  停旧进程的等待只有几百毫秒，但哪怕 300ms 的完全静止也会被感知成「点了安装没反应」。
  这里把等待切成 KillPollMs（120ms）一片，每片都把已等毫秒数写进安装页的
  ProgressGauge.Position，并把 StatusLabel 换成本动作的文案，让等待表现为进度推进。
  只用 WizardForm 上已存在的两个控件做纯属性赋值，不做任何字符串解析或时间取值，
  每个分片后调一次 WizardForm.Update 立即重绘（Inno 脚本不支持 Application.ProcessMessages，
  Update 会同步处理挂起的重绘消息，效果等同）。

  0.3.9 修正：实测「正在准备安装」页上 StatusLabel 写完会被 Inno 自己的准备文案
  立刻覆盖（两次覆盖安装实测 15.7s 内画面像素差分仅 0~26，肉眼无任何字），
  所以在窗口标题栏也写同一句话 —— 标题栏不被该页文案刷新影响，
  任务栏悬停与 Alt+Tab 都能看出安装器在工作。EndKillProgress 会恢复原标题。 }
procedure SetKillText(const Text: String);
begin
  KillCaptionBase := Text;
  if WizardForm = nil then Exit;
  if not KillCaptionSaved then
  begin
    KillOriginalCaption := WizardForm.Caption;
    KillCaptionSaved := True;
  end;
  WizardForm.Caption := Text;
  WizardForm.StatusLabel.Caption := Text;
  WizardForm.Update;
end;

procedure BeginKillProgress(const Text: String);
begin
  KillProgressActive := True;
  if WizardForm = nil then Exit;
  SetKillText(Text);
  WizardForm.ProgressGauge.Min := 0;
  WizardForm.ProgressGauge.Max := KillPollCapMs;
  WizardForm.ProgressGauge.Position := 0;
  WizardForm.Update;
end;

procedure StepKillProgress(const Elapsed: Integer);
begin
  if not KillProgressActive then Exit;
  if WizardForm = nil then Exit;
  if Elapsed > WizardForm.ProgressGauge.Max then
    WizardForm.ProgressGauge.Max := Elapsed;
  WizardForm.ProgressGauge.Position := Elapsed;
  WizardForm.Update;
end;

{ 交还给安装流程：进度条复位成中性状态，随后 Inno 复制文件时会自己重设 Max/Position，
  这里不留下「满格进度条」这种假象 }
procedure EndKillProgress();
begin
  if not KillProgressActive then Exit;
  KillProgressActive := False;
  if WizardForm = nil then Exit;
  WizardForm.ProgressGauge.Min := 0;
  WizardForm.ProgressGauge.Max := 100;
  WizardForm.ProgressGauge.Position := 0;
  if KillCaptionSaved then
  begin
    WizardForm.Caption := KillOriginalCaption;
    KillCaptionSaved := False;
  end;
  WizardForm.Update;
end;

{ 安装路径专用的无条件静默强杀（最简实现，只调用实战验证过的接口）。
   覆盖安装被用户视为默认同意，这里不写退出标记、不等优雅退出、不弹任何询问框：
     - taskkill /F /IM WeChatNotifier.exe 用 ewNoWait 发起，立刻返回不阻塞；
       按映像名精确命中安装态实例（安装器自己是 WeChatNotifier_Setup_vXXX.exe，
       与目标名不同，不会被自己杀穿）。
       0.3.8 起不带 /T：自动更新时本安装器是被更新的 WeChatNotifier.exe 拉起来的
       子进程，树杀会把安装器自己一起结束 —— 这正是 0.3.7 覆盖升级「进程被杀、
       文件没换、日志无收尾」的根因。不带 /T 只结束目标进程本身，安装器活着继续装。
     - 发完之后按 KillPollMs（120ms）粒度轮询 CheckForMutexes，上限 KillPollCapMs（1500ms），
       互斥体一释放就返回 True。
     - 只有互斥体仍被占用才回落慢通道 QueryNotifierProcs 按 PID 精确强杀兜底
       （源码模式跑的是 pythonw.exe、或用户改过 exe 名时，按映像名杀不到）。
   Phase 只用于日志区分调用点（0.3.7 起只有 ssInstall 阶段的「安装阶段」一处）。 }
function SilentKillNotifier(const Phase: String): Boolean;
var
  TaskKill, PidStr: String;
  Procs: TArrayOfString;
  I, RC, Elapsed: Integer;
begin
  Result := True;
  if not CheckForMutexes(NotifierMutex) then
  begin
    Log('WeChatNotifier[' + Phase + ']: 互斥体未被占用，无需停进程');
    Exit;
  end;

  TaskKill := ExpandConstant('{sys}\taskkill.exe');
  if not FileExists(TaskKill) then
  begin
    Log('WeChatNotifier[' + Phase + ']: 找不到 taskkill.exe');
    Result := False;
    Exit;
  end;

  { B改 0.3.8：绝不带 /T。自动更新时本安装器是主程序拉起的子进程，/T 树杀会把
    安装器自己一起结束，导致「日志断在 taskkill、exe 没换、无 Log closed」的假升级 }
  if Exec(TaskKill, '/F /IM {#MyAppExeName}', '', SW_HIDE, ewNoWait, RC) then
    Log('WeChatNotifier[' + Phase + ']: 已发起 taskkill /F /IM {#MyAppExeName}（不带 /T），RC=' + IntToStr(RC))
  else
    Log('WeChatNotifier[' + Phase + ']: 发起 taskkill 失败，RC=' + IntToStr(RC));

  Elapsed := 0;
  while Elapsed < KillPollCapMs do
  begin
    Sleep(KillPollMs);
    Elapsed := Elapsed + KillPollMs;
    { 每片推进一次安装页进度条：等待 12 片封顶，肉眼可见地在走 }
    StepKillProgress(Elapsed);
    if not CheckForMutexes(NotifierMutex) then
    begin
      Log('WeChatNotifier[' + Phase + ']: 互斥体已释放，轮询耗时 ' + IntToStr(Elapsed) + 'ms');
      Result := True;
      Exit;
    end;
  end;

  Log('WeChatNotifier[' + Phase + ']: ' + IntToStr(KillPollCapMs) + 'ms 内互斥体仍被占用，回落按 PID 强杀');
  if KillProgressActive then
    SetKillText('正在强制结束 WeChatNotifier 的残留进程…');
  Procs := QueryNotifierProcs();
  for I := 0 to GetArrayLength(Procs) - 1 do
  begin
    PidStr := Trim(ParseField(Procs[I], 1));
    if PidStr = '' then Continue;
    if Exec(TaskKill, '/F /PID ' + PidStr, '', SW_HIDE, ewWaitUntilTerminated, RC) then
      Log('WeChatNotifier[' + Phase + ']: 强杀 PID ' + PidStr + ' rc=' + IntToStr(RC))
    else
      Log('WeChatNotifier[' + Phase + ']: 调用 taskkill 失败 PID ' + PidStr);
  end;

  Elapsed := 0;
  while Elapsed < KillPollCapMs do
  begin
    Sleep(KillPollMs);
    Elapsed := Elapsed + KillPollMs;
    StepKillProgress(Elapsed);
    if not CheckForMutexes(NotifierMutex) then
    begin
      Result := True;
      Exit;
    end;
  end;
  Result := not CheckForMutexes(NotifierMutex);
end;

{ 0.3.7 起 PrepareToInstall 不做任何强杀，但 0.3.8 起在这里补一段「等旧实例自己退出」：
   主程序点了「立即安装」后把安装器拉起来就 os._exit，正常几十到几百毫秒内释放
   互斥体与 exe 句柄；旧实现（0.3.7）却要在 2.5 秒动画之后才退出，安装器进来时
   旧实例必然还活着，只能靠 taskkill 硬来 —— 时序完全对撞。
   现在两边都改：主程序立刻退（B改），安装器在这里先等（A补），等待期让安装页
   进度条照常走，用户看到的是「正在结束旧版」，不是卡死。
   0.3.9 修正：A补的 15s 上限只有自动更新路径受用，手工双击时旧实例常驻不该等，
   因此改由 /UPDATING=1 分流（自动更新 1s 兜底 / 手工双击 0s 直接强杀）。
   返回空串表示永不中止安装：真杀不掉也不弹窗，交给后续 ssInstall 与文件复制报错。 }
// 升级前把旧 Python 安装残留的 _internal\wxlogin\config.ini 迁到根目录：
// 安装删除步骤（InstallDelete）会整删旧 _internal 目录，而 Rust 版 base_dir() 在无 _internal\wxlogin 时读安装根目录的 config.ini。
// 本函数在 PrepareToInstall 最开头调用，确保其后续多个 Exit 分支都不会跳过迁移。
procedure PreserveWxLoginConfig();
var
  SrcCfg, DstCfg: String;
begin
  SrcCfg := ExpandConstant('{app}\_internal\wxlogin\config.ini');
  DstCfg := ExpandConstant('{app}\config.ini');
  if FileExists(SrcCfg) and (not FileExists(DstCfg)) then
  begin
    if CopyFile(SrcCfg, DstCfg, False) then
      Log('WeChatNotifier[配置迁移]: 已把 _internal\wxlogin\config.ini 保存到 config.ini')
    else
      Log('WeChatNotifier[配置迁移]: config.ini 复制失败，继续安装');
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Elapsed, WaitMs: Integer;
begin
  Result := '';
  NeedsRestart := False;
  PreserveWxLoginConfig;
  if not CheckForMutexes(NotifierMutex) then
  begin
    Log('WeChatNotifier[安装前探测]: 互斥体未被占用，无需停进程');
    Exit;
  end;

  { 0.3.9：上限按拉起方分流。旧实现一律 15000ms，导致手工双击安装包时
    用户对着「正在准备安装」干等 15 秒，而旧实例根本不会自己退出。 }
  if IsAutoUpdate() then
    WaitMs := PreInstallWaitAutoMs
  else
    WaitMs := PreInstallWaitManualMs;

  if WaitMs <= 0 then
  begin
    Log('WeChatNotifier[安装前探测]: 手工安装且旧实例仍占用互斥体，等待上限 0，直接转入 ssInstall 强杀');
    Exit;
  end;

  Log('WeChatNotifier[安装前探测]: 自动更新路径，等旧实例自行退出（上限 ' + IntToStr(WaitMs) + 'ms）');
  BeginKillProgress('正在结束旧版 WeChatNotifier…');
  try
    Elapsed := 0;
    while Elapsed < WaitMs do
    begin
      Sleep(WaitSliceMs);
      Elapsed := Elapsed + WaitSliceMs;
      StepKillProgress(Elapsed);
      if not CheckForMutexes(NotifierMutex) then
      begin
        Log('WeChatNotifier[安装前等待]: 旧实例已自行退出，耗时 ' + IntToStr(Elapsed) + 'ms，本次升级无需强杀');
        Exit;
      end;
    end;
    Log('WeChatNotifier[安装前等待]: ' + IntToStr(WaitMs) + 'ms 内旧实例未退出，转入 ssInstall 阶段强杀');
  finally
    EndKillProgress();
  end;
end;

{ 用户点「安装」之后真正结束旧实例的地方。
  时机：向导已切到安装页、文件尚未开始复制，此时窗口是活的，改 StatusLabel
  与 ProgressGauge 用户能立刻看到；动作本身仍是 taskkill 不等待发起 +
  120ms 粒度轮询 CheckForMutexes（上限 1500ms）+ 超时才回落按 PID 精确强杀，
  全程无询问框、无选择框。 }
procedure InstallPhaseKill();
begin
  if not CheckForMutexes(NotifierMutex) then
  begin
    Log('WeChatNotifier[安装阶段]: 互斥体未被占用，无需停进程');
    Exit;
  end;
  BeginKillProgress('正在关闭已运行的 WeChatNotifier…');
  if SilentKillNotifier('安装阶段') then
    Log('WeChatNotifier[安装阶段]: 旧实例已结束，继续安装')
  else
    Log('WeChatNotifier[安装阶段]: 旧实例未能结束，互斥体仍被占用；交由安装流程按文件占用情况报错');
  EndKillProgress();
end;

{ Rust 单文件覆盖安装：在 ssInstall 强杀旧进程、PrepareToInstall 迁移 config.ini 之后，
  于新文件复制前清掉安装目录里除用户数据与必要记录外的全部旧程序残留。
  保留：data（settings.json / 聊天记录等用户数据）、config.ini（微信自动登录配置）、
        unins*（Inno 自身卸载器登记文件，由 Inno 在安装收尾自行维护更新）。
  归属保护：仅当目录名是 WeChatNotifier、或目录里存在旧 WeChatNotifier.exe / _internal /
  注册表登记的安装路径正是该目录时才执行；若用户把程序装进混放其他文件的共享目录则跳过，
  宁可留给常规 InstallDelete 清理也不误删用户自己的文件。 }
function IsDedicatedAppDirForClean(AppDir: String): Boolean;
var
  PrevPath: String;
  NormApp: String;
begin
  Result := False;
  if not DirExists(AppDir) then
    Exit;
  NormApp := RemoveBackslashUnlessRoot(AppDir);
  if Length(NormApp) <= 3 then
    Exit;
  if CompareText(ExtractFileName(NormApp), 'WeChatNotifier') = 0 then
  begin
    Result := True;
    Exit;
  end;
  if FileExists(AddBackslash(AppDir) + 'WeChatNotifier.exe') or
     DirExists(AddBackslash(AppDir) + '_internal') then
  begin
    Result := True;
    Exit;
  end;
  if RegQueryStringValue(HKCU, AppUninstallKey, 'Inno Setup: App Path', PrevPath) or
     RegQueryStringValue(HKLM, AppUninstallKey, 'Inno Setup: App Path', PrevPath) then
  begin
    if CompareText(RemoveBackslashUnlessRoot(PrevPath), NormApp) = 0 then
      Result := True;
  end;
end;

procedure CleanAppDirForRustInstall();
var
  AppDir, FullPath: String;
  FindRec: TFindRec;
begin
  AppDir := ExpandConstant('{app}');
  if not IsDedicatedAppDirForClean(AppDir) then
  begin
    Log('WeChatNotifier[目录清理]: 目录非专属安装目录特征（可能混放其他文件），跳过白名单清场: ' + AppDir);
    Exit;
  end;
  if not FindFirst(AddBackslash(AppDir) + '*', FindRec) then
    Exit;
  try
    repeat
      if (FindRec.Name <> '.') and (FindRec.Name <> '..') and
         (CompareText(FindRec.Name, 'data') <> 0) and
         (CompareText(FindRec.Name, 'config.ini') <> 0) and
         (CompareText(FindRec.Name, 'update_pending.json') <> 0) and
         (Pos('unins', Lowercase(FindRec.Name)) <> 1) then
      begin
        FullPath := AddBackslash(AppDir) + FindRec.Name;
        if (FindRec.Attributes and FILE_ATTRIBUTE_DIRECTORY) <> 0 then
        begin
          if DelTree(FullPath, True, True, True) then
            Log('WeChatNotifier[目录清理]: 已清掉旧目录 ' + FullPath)
          else
            Log('WeChatNotifier[目录清理]: 目录未完全删除（可能被外部占用）' + FullPath);
        end
        else
        begin
          if DeleteFile(FullPath) then
            Log('WeChatNotifier[目录清理]: 已清掉残留文件 ' + FullPath)
          else
            Log('WeChatNotifier[目录清理]: 文件删除失败（可能被外部占用）' + FullPath);
        end;
      end;
    until not FindNext(FindRec);
  finally
    FindClose(FindRec);
  end;
end;

{ ssInstall 是「文件开始复制之前」的钩子，配合 PrepareToInstall 完成停旧进程；
  ssDone 是安装收尾（文件已复制、注册表与快捷方式已落盘、向导即将进入完成页）。

  0.3.8 起新版启动从 [Run] postinstall 挪到这里的 ssDone，并且三个动作全部写日志：
    1) 桌面快捷方式（仅在静默安装且显式 /DESKTOPICON=1 时建，默认不建）；
    2) 按 ShouldAutoStart 启动新版；
    3) 记录 Exec 成败与 RC，让「装完没起来」这件事下次可以从安装日志里查到。 }
procedure CurStepChanged(CurStep: TSetupStep);
var
  RC: Integer;
  ExePath: String;
begin
  if CurStep = ssInstall then
  begin
    InstallPhaseKill();
    CleanAppDirForRustInstall();
  end;

  if CurStep = ssDone then
  begin
    if WizardSilent and WantDesktopIcon() then
    begin
      CreateDesktopShortcut();
      Log('WeChatNotifier[安装收尾]: 已按 /DESKTOPICON=1 创建桌面快捷方式');
    end
    else
      Log('WeChatNotifier[安装收尾]: 未创建桌面快捷方式（静默安装默认不建，需显式 /DESKTOPICON=1）');

    if ShouldAutoStart() then
    begin
      ExePath := ExpandConstant('{app}\{#MyAppExeName}');
      if Exec(ExePath, '', ExpandConstant('{app}'), SW_SHOWNORMAL, ewNoWait, RC) then
        Log('WeChatNotifier[安装收尾]: 已启动新版 ' + ExePath + '，RC=' + IntToStr(RC))
      else
        Log('WeChatNotifier[安装收尾]: 启动新版失败，RC=' + IntToStr(RC) + '，路径=' + ExePath);
    end
    else
      Log('WeChatNotifier[安装收尾]: ShouldAutoStart=False，本次不自动启动新版');
  end;
end;


{ 卸载前把后台实例停干净，顺序和安装前一致：优雅退出优先，强杀兜底。
  返回 True 表示确认已无实例在跑。 }
function StopNotifierForUninstall(): Boolean;
var
  GraceOK: Boolean;
begin
  Result := True;
  if not CheckForMutexes(NotifierMutex) then
  begin
    Log('WeChatNotifier: 卸载前检查，后台未运行');
    Exit;
  end;

  Log('WeChatNotifier: 卸载前检测到后台在运行，走优雅退出');
  GraceOK := RequestGracefulExit();
  if GraceOK then
    GraceOK := WaitNotifierExit(WaitTotalMs);
  if GraceOK then
  begin
    Log('WeChatNotifier: 卸载前后台已优雅退出');
    Exit;
  end;

  Log('WeChatNotifier: 优雅退出失败，改用强杀');
  Result := ForceKillNotifier();
  Log('WeChatNotifier: 卸载前强杀结果 = ' + BStr(Result));
end;

{ 清除程序自己在系统里留下的自启动痕迹与注册表项。
  1) 计划任务 WeChatNotifier：程序开「开机自启」时用 schtasks 建，必须删，
     否则卸载后每次登录都会由 wscript 尝试拉起已删除的程序。
  2) HKCU 的 Run 值 WeChatNotifier：旧版本的自启写法，删掉不留隐患。
  3) HKCU 的 Software 键：当前版本不写，作为兜底连同子键一起删。
  删除失败不影响卸载继续，只记日志。 }
procedure DeleteSystemArtifacts();
var
  RC: Integer;
  SchTasks: String;
begin
  SchTasks := ExpandConstant('{sys}\schtasks.exe');
  if FileExists(SchTasks) then
  begin
    if Exec(SchTasks, '/delete /tn WeChatNotifier /f', '', SW_HIDE,
            ewWaitUntilTerminated, RC) then
      Log('WeChatNotifier: 删除计划任务退出码 = ' + IntToStr(RC))
    else
      Log('WeChatNotifier: 调用 schtasks 失败');
    { 微信自动登录任务由本程序开关创建，卸载必须一并清除 }
    if Exec(SchTasks, '/delete /tn WeChatAutoLogin /f', '', SW_HIDE,
            ewWaitUntilTerminated, RC) then
      Log('WeChatNotifier: 删除自动登录任务退出码 = ' + IntToStr(RC))
    else
      Log('WeChatNotifier: 删除自动登录任务调用失败');
  end;

  { beta10 起自动登录已并入主程序（WeChatNotifier.exe --wxlogin），不再有独立进程；
    但覆盖升级时旧版可能仍有 WeChatAutoLogin.exe 在跑，它不持有主程序 mutex，
    StopNotifierForUninstall 抓不到，会让 Inno 删不掉 _internal，故保留这一步兜底。 }
  if Exec(ExpandConstant('{sys}\taskkill.exe'),
          '/F /IM WeChatAutoLogin.exe /T', '', SW_HIDE,
          ewWaitUntilTerminated, RC) then
    Log('WeChatNotifier: 结束自动登录进程退出码 = ' + IntToStr(RC));
  Sleep(300);

  if RegDeleteValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Run',
                    'WeChatNotifier') then
    Log('WeChatNotifier: 已删除 Run 自启值')
  else
    Log('WeChatNotifier: Run 自启值不存在或删除失败');

  { 微信自动登录程序可能被写成 Run 值（历史写法，程序运行时会主动清理），
    卸载同样要清掉，否则残留一个指向已删除 exe 的自启项 }
  if RegDeleteValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Run',
                    'WeChatAutoLogin') then
    Log('WeChatNotifier: 已删除自动登录 Run 自启值')
  else
    Log('WeChatNotifier: 自动登录 Run 自启值不存在或删除失败');

  { 程序以管理员身份运行过时会把自启写到 HKLM（含 WOW 重定向分支），
    只清 HKCU 会留下一条指向已删路径的机器级自启 —— 这是旧版卸载漏掉的第二处。 }
  if IsWin64 then
  begin
    RegDeleteValue(HKLM, 'Software\Wow6432Node\Microsoft\Windows\CurrentVersion\Run',
                   'WeChatNotifier');
    RegDeleteValue(HKLM, 'Software\Wow6432Node\Microsoft\Windows\CurrentVersion\Run',
                   'WeChatAutoLogin');
    RegDeleteKeyIncludingSubkeys(HKLM, 'Software\Wow6432Node\WeChatNotifier');
  end;
  if not RegDeleteValue(HKLM, 'Software\Microsoft\Windows\CurrentVersion\Run',
                        'WeChatNotifier') then
    Log('WeChatNotifier: HKLM Run 值不存在或无权限删除（需要管理员卸载才能清）')
  else
    Log('WeChatNotifier: 已删除 HKLM Run 自启值');
  RegDeleteValue(HKLM, 'Software\Microsoft\Windows\CurrentVersion\Run',
                 'WeChatAutoLogin');
  RegDeleteKeyIncludingSubkeys(HKLM, 'Software\WeChatNotifier');

  if RegDeleteKeyIncludingSubkeys(HKCU, 'Software\WeChatNotifier') then
    Log('WeChatNotifier: 已删除 HKCU Software 键')
  else
    Log('WeChatNotifier: HKCU Software 键不存在或删除失败');

  { 自动更新把安装包下载到 %TEMP%\WeChatNotifier_Update 再拉起，
    程序自己只在「下次启动」时清理已装上的包；用户卸载后不会再启动，
    这个目录会一直躺在临时区换。属于运行缓存、不是用户资产，卸载时直接删。 }
  if DelTree(ExpandConstant('{%TEMP}\WeChatNotifier_Update'), True, True, True) then
    Log('WeChatNotifier: 已清理临时更新包目录')
  else
    Log('WeChatNotifier: 临时更新包目录不存在或删除失败');
end;

{ 卸载前把当初移走的微信自身自启项回写（只在备份存在时动作，缺的不补、不新建）。
  必须在删除 data 目录之前执行；回写成功后程序自己会清掉备份文件。 }
procedure RestoreWechatSelfStart();
var
  RC: Integer;
  Exe: String;
begin
  Exe := ExpandConstant('{app}\WeChatNotifier.exe');
  if not FileExists(Exe) then
  begin
    Log('WeChatNotifier: 主程序不存在，跳过微信自启回写');
    Exit;
  end;
  if not FileExists(ExpandConstant('{app}\data\wechat_autostart_backup.txt')) then
  begin
    Log('WeChatNotifier: 无微信自启备份，跳过回写');
    Exit;
  end;
  if Exec(Exe, '--restore-autostart', ExpandConstant('{app}'), SW_HIDE,
          ewWaitUntilTerminated, RC) then
    Log('WeChatNotifier: 微信自启回写退出码 = ' + IntToStr(RC))
  else
    Log('WeChatNotifier: 调用微信自启回写失败');
end;

{ 卸载收尾自检：删不干净时明确告知，而不是静默留一堆尾巴。
  这个函数只在发现残留时弹窗，干净卸载不会打扰用户。 }
procedure ReportResidueIfAny();
var
  RC: Integer;
  Left1, Left2, Left3, Left4: Boolean;
  SchTasks: String;
begin
  SchTasks := ExpandConstant('{sys}\schtasks.exe');
  Left1 := False;
  Left2 := False;
  Left3 := False;
  Left4 := False;
  if FileExists(SchTasks) then
  begin
    if Exec(SchTasks, '/query /tn WeChatNotifier', '', SW_HIDE,
            ewWaitUntilTerminated, RC) then
      Left1 := (RC = 0);
    if Exec(SchTasks, '/query /tn WeChatAutoLogin', '', SW_HIDE,
            ewWaitUntilTerminated, RC) then
      Left2 := (RC = 0);
  end;

  { 机器级自启项：程序以管理员身份运行过就会写到 HKLM（含 32 位重定向分支），
    普通权限卸载删不掉，旧版自检只查 HKCU 会漏报，这里补齐 }
  if RegValueExists(HKLM, 'Software\Microsoft\Windows\CurrentVersion\Run',
                    'WeChatNotifier') or
     RegValueExists(HKLM, 'Software\Microsoft\Windows\CurrentVersion\Run',
                    'WeChatAutoLogin') or
     RegValueExists(HKLM, 'Software\Wow6432Node\Microsoft\Windows\CurrentVersion\Run',
                    'WeChatNotifier') or
     RegKeyExists(HKLM, 'Software\WeChatNotifier') or
     RegKeyExists(HKLM, 'Software\Wow6432Node\WeChatNotifier') then
    Left3 := True;

  { 临时区的更新包缓存 }
  if DirExists(ExpandConstant('{%TEMP}\WeChatNotifier_Update')) then
    Left4 := True;

  if Left1 or Left2 or Left3 or Left4 or
     RegKeyExists(HKCU, 'Software\WeChatNotifier') or
     RegValueExists(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Run',
                    'WeChatNotifier') then
  begin
    if Left3 then
      Log('WeChatNotifier: 卸载自检发现机器级残留（需要管理员权限才能清除）');
    if Left4 then
      Log('WeChatNotifier: 卸载自检发现临时更新包目录残留');
    MsgBox('程序主体已删除，但系统里仍留下了自启动项、注册表项或临时文件。' + #13#10#13#10 +
           '请右键「以管理员身份运行」本程序目录下的 unins000.exe 再卸载一次，'
           + '或手动删除计划任务 WeChatNotifier / WeChatAutoLogin，'
           + '以及临时目录下的 WeChatNotifier_Update 文件夹。',
           mbInformation, MB_OK);
  end;
end;

{ usUninstall 在卸载器开始删除文件之前触发，是停进程的唯一正确时机：
  放晚了文件已被占用，放早了这个回调还不存在。
  三步顺序有依赖，不可调换：
    1) 停进程 —— 不停则后续删除必失败；
    2) 回写微信自启 —— 依赖 data\wechat_autostart_backup.txt，必须先于
       任何删 data 的动作；
    3) 清计划任务与注册表项 —— 与 data 无依赖，放最后。 }
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then
  begin
    StopNotifierForUninstall();
    RestoreWechatSelfStart();
    DeleteSystemArtifacts();
    Log('WeChatNotifier: 卸载前置清理完成，开始删除文件');
  end;
  if CurUninstallStep = usPostUninstall then
    ReportResidueIfAny();
end;

