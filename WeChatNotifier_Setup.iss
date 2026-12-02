; WeChatNotifier 安装包脚本
; AppId 一经发布必须永远固定，改动会导致覆盖安装识别不到旧路径，变成装出两份

#define MyAppName "WeChatNotifier"
#define MyAppVersion "0.3.5"
#define MyAppExeName "WeChatNotifier.exe"
#define MyAppPublisher "balababa1"
#define SrcDir "dist\WeChatNotifier"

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
; 关闭 Inno 自带的 Restart Manager 自动关程序：
; 本程序是无窗口后台进程，Restart Manager 找不到可见窗口会弹一个用户看不见的等待框，
; 改由 [Code] 段的 PrepareToInstall 主动走优雅退出通道停掉后台实例。
CloseApplications=no
RestartApplications=no
; 允许任意架构安装（PyInstaller 产物为 x64，但不锁死目录解析）
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "chinesesimplified"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

; 桌面快捷方式不使用 [Tasks] 段：改为在安装完成页提供一个默认不勾选的复选框，
; 由 [Code] 段的 CurPageChanged / NextButtonClick 按用户勾选情况创建。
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

[Files]
; 程序本体
Source: "{#SrcDir}\{#MyAppExeName}"; DestDir: "{app}"; Flags: ignoreversion
; 运行依赖（含 _internal\data 内的图标与提示音等资源）
; 注意：此处只打包 _internal 子树，顶层的 data\ 是用户配置目录，绝不进安装包
Source: "{#SrcDir}\_internal\*"; DestDir: "{app}\_internal"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
; 开始菜单快捷方式固定创建；桌面快捷方式由完成页复选框触发，见 [Code] 段
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"

[Run]
; 交互安装默认勾选启动；/SILENT 与交互安装都会启动，/VERYSILENT 只有显式 /AUTOSTART=1 才启动
; （自动更新流程由主程序拉起安装包，固定传 /SILENT /NORESTART /AUTOSTART=1）
Filename: "{app}\{#MyAppExeName}"; Description: "立即启动 {#MyAppName}"; Flags: nowait postinstall; Check: ShouldAutoStart

[UninstallDelete]
; 卸载目标：零残留。程序本体、运行依赖、用户数据（配置/记录/日志/自启脚本/usb 图标）、
; 快捷方式、注册表项、计划任务全部清除，卸载后不留任何可被再次拉起的东西。
; 条目按书写顺序执行，先子后父，最后才删空目录。

; 1) 桌面快捷方式由完成页复选框创建，未在 [Icons] 登记，必须在此手动删
Type: files; Name: "{autodesktop}\{#MyAppName}.lnk"
; 2) 开始菜单快捷方式 [Icons] 已登记会自动删，这条用于兜底旧版本遗留
Type: files; Name: "{autoprograms}\{#MyAppName}.lnk"
; 3) 用户数据目录：settings.json / chat-records.json / debug.log / debug.log.1 /
;    error.log / bg_pid.txt / start_hidden.vbs / tray_icon.ico / preview 一律清除
Type: filesandordirs; Name: "{app}\data"
; 4) 运行依赖目录兜底：进程占用导致安装记录删不掉时，卸载阶段再整体删一遍
Type: filesandordirs; Name: "{app}\_internal"
; 5) 同目录其他版本的遗留可执行文件（只匹配本程序命名，不碰目录内其他文件）
Type: files; Name: "{app}\WeChatNotifier*.exe"
; 旧版自启脚本（wscript + 写死版本号 exe）一并清掉，否则升级后开机仍会去跑它
Type: files; Name: "{app}\data\start_hidden.vbs"
; 5.1) 自动更新写入软件目录的安装日志（update.log），卸载时一并清除
Type: files; Name: "{app}\*.log"
; 6) 目录自身：仅在已空时删除，防止用户把安装目录选成已有目录时误删其内容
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

{ 装完是否自动启动新版：
  交互安装默认启动；/SILENT 也启动；/VERYSILENT 默认不启动，除非显式 /AUTOSTART=1。
  自动更新流程由主程序拉起安装包，固定带 /SILENT /NORESTART /AUTOSTART=1，
  实现「退出旧进程 → 静默覆盖安装 → 自动启动新版」闭环。}
function ShouldAutoStart(): Boolean;
begin
  Result := (not WizardSilent) or (ExpandConstant('{param:AUTOSTART|0}') = '1');
end;

const
  { 程序内部 MUTEX_NAME 与此一致；Global\ 需要创建全局命名空间的权限，
    普通用户态下可能创建在会话命名空间，所以两种都查一遍 }
  NotifierMutex   = 'Global\WeChatNotifier_BG_v4,WeChatNotifier_BG_v4';
  { 程序退出轮询间隔 2000ms，留足余量等它落盘 }
  WaitTotalMs     = 9000;
  WaitSliceMs     = 250;
  AppUninstallKey = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{A7F3C2E8-5B41-4D96-8E23-1C6D9B4F7A50}_is1';

var
  { 完成页的「创建桌面快捷方式」复选框，默认不勾选 }
  DesktopShortcutCheck: TNewCheckBox;

{ 完成页追加一个默认不勾选的桌面快捷方式复选框。
  不用 [Tasks] 段的原因：任务勾选状态在覆盖安装时若为未选，Inno 会把上次
  由该任务创建的桌面图标当作不再需要的文件删掉，用户会莫名少一个图标；
  放到完成页由用户当场决定，就不存在这个副作用。 }
procedure InitializeWizard();
begin
  DesktopShortcutCheck := TNewCheckBox.Create(WizardForm);
  DesktopShortcutCheck.Parent := WizardForm.FinishedPage;
  DesktopShortcutCheck.Left := WizardForm.FinishedLabel.Left;
  DesktopShortcutCheck.Top := WizardForm.FinishedLabel.Top + WizardForm.FinishedLabel.Height + ScaleY(10);
  DesktopShortcutCheck.Width := WizardForm.FinishedPage.Width - ScaleX(16);
  DesktopShortcutCheck.Height := ScaleY(17);
  DesktopShortcutCheck.Caption := '在桌面创建快捷方式';
  DesktopShortcutCheck.Checked := False;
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
  读不到再退回本次安装目录 }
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

function RequestGracefulExit(): Boolean;
var
  Path, S, Pre, Ins: String;
  Brace: Integer;
begin
  Result := False;
  Path := NotifierSettingsPath();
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

{ 轮询等后台进程自己退出 }
function WaitNotifierExit(): Boolean;
var
  Elapsed: Longint;
begin
  Elapsed := 0;
  while Elapsed < WaitTotalMs do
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

{ 最后的强杀兜底：只用系统自带 powershell.exe，不用 pwsh 7。
  匹配规则刻意避开安装器自己：安装包进程名是 WeChatNotifier_Setup_vX.Y.Z，
  若用 WeChatNotifier* 通配，powershell 会把正在运行的安装器一并杀掉，
  现象是安装以 -1 直接退出且没有任何提示。
  所以只匹配主程序的两种命名：带版本号的 WeChatNotifier_v* 与无版本号的 WeChatNotifier。 }
function ForceKillNotifier(): Boolean;
var
  RC: Integer;
  PsExe: String;
begin
  Result := False;
  PsExe := ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe');
  if not FileExists(PsExe) then Exit;

  Exec(PsExe,
    '-NoProfile -NonInteractive -WindowStyle Hidden -Command ' +
    '"Get-Process -Name ''WeChatNotifier_v*'',''WeChatNotifier'' -ErrorAction SilentlyContinue | Stop-Process -Force"',
    '', SW_HIDE, ewWaitUntilTerminated, RC);
  Sleep(800);
  Result := not CheckForMutexes(NotifierMutex);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  SettingsFile: String;
  OK: Boolean;
begin
  Result := '';
  NeedsRestart := False;

  SettingsFile := NotifierSettingsPath();
  Log('WeChatNotifier: 检测互斥体 = ' + BStr(CheckForMutexes(NotifierMutex)));
  Log('WeChatNotifier: 配置文件路径 = ' + SettingsFile);
  Log('WeChatNotifier: 配置文件存在 = ' + BStr(FileExists(SettingsFile)));

  { 没在跑就直接装，首次安装走这条 }
  if not CheckForMutexes(NotifierMutex) then
  begin
    Log('WeChatNotifier: 进程未运行，直接安装');
    Exit;
  end;

  { 在跑：先给它一个体面退场的机会 }
  OK := RequestGracefulExit();
  Log('WeChatNotifier: 写退出标记结果 = ' + BStr(OK));
  if OK then
  begin
    if WaitNotifierExit() then
    begin
      Log('WeChatNotifier: 程序已优雅退出');
      Exit;
    end;
    Log('WeChatNotifier: 优雅退出超时');
  end;

  { 优雅退出没成功（配置目录异常 / 程序卡死）：强杀 }
  OK := ForceKillNotifier();
  Log('WeChatNotifier: 强杀结果 = ' + BStr(OK));
  if OK then Exit;

  { 还是不行就停下来，别让用户装到一半才失败回滚 }
  Result := '检测到 WeChatNotifier 后台进程仍在运行，无法继续安装。' + #13#10 + #13#10 +
            '请在任务栏托盘右键退出「WeChatNotifier」（或在任务管理器中结束 WeChatNotifier 进程）后重新运行安装程序。';
end;

{ ═══════════════════════ 卸载阶段：做到零残留 ═══════════════════════

  为什么以前卸载会剩一大堆：
  1) 安装包只在 PrepareToInstall 里停进程，卸载流程完全没有停进程逻辑。
     后台实例只要在跑，它就把 WeChatNotifier_vX.Y.Z.exe 和 _internal 下的
     python3xx.dll、tcl/tk 等 DLL 全占着，卸载器删除必然失败；Inno 遇到
     删不掉的文件会跳过并弹「有部分内容未能被删除，但您可以手动删除它们」，
     结果就是整个 _internal 目录原样留下。
  2) 卸载删除清单里只有桌面快捷方式一条，data 目录从未登记删除。
  3) 程序「开机自启」是靠 schtasks 建的计划任务 WeChatNotifier（ONLOGON，
     跑 data\start_hidden.vbs），这是程序自己建的，Inno 完全不知道，
     卸载后任务还在，下次登录 wscript 会去拉起一个已经不存在的程序。
  4) 旧版本还把自启写在 HKCU 的 Run 值里，同样不属于 Inno 管辖。

  下面三段全部只用 Inno 内置函数与系统自带 exe，不依赖 PowerShell 7。 }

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
    GraceOK := WaitNotifierExit();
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

{ usUninstall 在卸载器开始删除文件之前触发，是停进程的唯一正确时机：
  放晚了文件已被占用，放早了这个回调还不存在。 }
{ 卸载收尾自检：删不干净时明确告知，而不是静默留一堆尾巴。
  这个函数只在发现残留时弹窗，干净卸载不会打扰用户。 }
procedure ReportResidueIfAny();
var
  RC: Integer;
  Left1, Left2: Boolean;
  SchTasks: String;
begin
  SchTasks := ExpandConstant('{sys}\schtasks.exe');
  Left1 := False;
  Left2 := False;
  if FileExists(SchTasks) then
  begin
    if Exec(SchTasks, '/query /tn WeChatNotifier', '', SW_HIDE,
            ewWaitUntilTerminated, RC) then
      Left1 := (RC = 0);
    if Exec(SchTasks, '/query /tn WeChatAutoLogin', '', SW_HIDE,
            ewWaitUntilTerminated, RC) then
      Left2 := (RC = 0);
  end;
  if Left1 or Left2 or RegKeyExists(HKCU, 'Software\WeChatNotifier') or
     RegValueExists(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Run',
                    'WeChatNotifier') then
    MsgBox('程序主体已删除，但系统里仍留下了自启动项或注册表项。' + #13#10#13#10 +
           '请右键「以管理员身份运行」本程序目录下的 unins000.exe 再卸载一次，'
           + '或手动删除计划任务 WeChatNotifier / WeChatAutoLogin。',
           mbInformation, MB_OK);
end;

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
