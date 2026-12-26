Unicode true
RequestExecutionLevel user
!include "MUI2.nsh"
!include "x64.nsh"
!define NAME "AutoDev 研发工作台"
!define REGKEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\AutoDevWorkspace"
Name "${NAME}"
OutFile "${OUTPUT}"
InstallDir "$LOCALAPPDATA\Programs\AutoDev Workspace"
SetCompressor /SOLID lzma
VIProductVersion "${NUMERIC}"
VIAddVersionKey "ProductName" "${NAME}"
VIAddVersionKey "FileDescription" "${NAME} 安装程序"
VIAddVersionKey "FileVersion" "${VERSION}"
VIAddVersionKey "ProductVersion" "${VERSION}"
VIAddVersionKey "LegalCopyright" "AutoDev"
!define MUI_ICON "..\app\static\brand\favicon.ico"
!define MUI_UNICON "..\app\static\brand\favicon.ico"
!define MUI_WELCOMEPAGE_TITLE "安装 ${NAME}"
!define MUI_WELCOMEPAGE_TEXT "适用于 Windows 10 / 11 x64，首次登录需要联网，支持离线查看已缓存的任务。$\r$\n$\r$\n使用现有管理员或项目经理账号登录。程序仅为当前 Windows 用户安装，从原网页版客户端升级后请重新登录一次。"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_RUN "$INSTDIR\AutoDev.exe"
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"

!macro CheckRunning PREFIX
Function ${PREFIX}.onInit
  SetShellVarContext current
  ${IfNot} ${RunningX64}
    MessageBox MB_ICONSTOP "此版本需要 64 位 Windows。" /SD IDOK
    Abort
  ${EndIf}
  FindWindow $0 "AutoDev.Workspace.Windows"
  ${If} $0 == 0
    FindWindow $0 "" "AutoDev · 研发工作台"
  ${EndIf}
  ${If} $0 != 0
    MessageBox MB_ICONSTOP "请先退出 AutoDev 研发工作台。如已驻留托盘，请右键托盘图标并选择退出。" /SD IDOK
    Abort
  ${EndIf}
FunctionEnd
!macroend
!insertmacro CheckRunning ""
!insertmacro CheckRunning "un"

Section
  SetOutPath "$INSTDIR"
  File /oname=AutoDev.exe "${APP}"
  Delete "$INSTDIR\WebView2Loader.dll"
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  CreateShortcut "$SMPROGRAMS\${NAME}.lnk" "$INSTDIR\AutoDev.exe"
  CreateShortcut "$DESKTOP\${NAME}.lnk" "$INSTDIR\AutoDev.exe"
  WriteRegStr HKCU "${REGKEY}" "DisplayName" "${NAME}"
  WriteRegStr HKCU "${REGKEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "${REGKEY}" "DisplayIcon" "$INSTDIR\AutoDev.exe"
  WriteRegStr HKCU "${REGKEY}" "Publisher" "AutoDev"
  WriteRegStr HKCU "${REGKEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegDWORD HKCU "${REGKEY}" "NoModify" 1
  WriteRegDWORD HKCU "${REGKEY}" "NoRepair" 1
SectionEnd

Section "Uninstall"
  Delete "$SMPROGRAMS\${NAME}.lnk"
  Delete "$DESKTOP\${NAME}.lnk"
  Delete "$INSTDIR\AutoDev.exe"
  Delete "$INSTDIR\WebView2Loader.dll"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
  DeleteRegKey HKCU "${REGKEY}"
  RMDir /r "$LOCALAPPDATA\AutoDev\Workspace\WebView2"
  System::Call 'advapi32::CredDeleteW(w "AutoDev.Workspace/auto.yangtaoer.com.cn", i 1, i 0) i.r0'
  Delete "$LOCALAPPDATA\AutoDev\Workspace\Native\workspace.sqlite3"
  Delete "$LOCALAPPDATA\AutoDev\Workspace\Native\window.json"
  RMDir "$LOCALAPPDATA\AutoDev\Workspace\Native"
  Delete "$LOCALAPPDATA\AutoDev\Workspace\window.json"
  RMDir "$LOCALAPPDATA\AutoDev\Workspace"
SectionEnd
