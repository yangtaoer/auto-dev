Unicode true
RequestExecutionLevel user
!include "MUI2.nsh"
!include "x64.nsh"
!include "FileFunc.nsh"
!ifdef FIXTURE
  !define NAME "AutoDev QA 工作台"
  !define TITLE "AutoDev QA · 研发工作台"
  !define RUNKEY "Software\AutoDev\TestStartup"
  !define REGKEY "Software\AutoDev\TestInstallation"
!else
  !define NAME "AutoDev 研发工作台"
  !define RUNKEY "Software\Microsoft\Windows\CurrentVersion\Run"
  !define TITLE "AutoDev · 研发工作台"
  !define REGKEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\AutoDevWorkspace"
!endif
Name "${NAME}"
OutFile "${OUTPUT}"
InstallDir "$LOCALAPPDATA\Programs\AutoDev Workspace"
InstallDirRegKey HKCU "${REGKEY}" "InstallLocation"
; Keep the film contiguous for the partial download protocol.
SetCompressor lzma
VIProductVersion "${NUMERIC}"
VIAddVersionKey "ProductName" "${NAME}"
VIAddVersionKey "FileDescription" "${NAME} 安装程序"
VIAddVersionKey "FileVersion" "${VERSION}"
VIAddVersionKey "ProductVersion" "${VERSION}"
VIAddVersionKey "LegalCopyright" "AutoDev"
!ifdef PUBLISHER
  VIAddVersionKey "CompanyName" "${PUBLISHER}"
!else
  !define PUBLISHER "AutoDev"
!endif
!define MUI_ICON "..\app\static\citrus\desktop.ico"
!define MUI_UNICON "..\app\static\citrus\desktop.ico"
!define MUI_WELCOMEPAGE_TITLE "安装 ${NAME}"
!define MUI_WELCOMEPAGE_TEXT "适用于 Windows 10 / 11 x64。下一步请选择当前用户有写入权限的安装目录。$\r$\n$\r$\n更新时保留已有登录状态与工作台偏好。"
!insertmacro MUI_PAGE_WELCOME
!define MUI_DIRECTORYPAGE_TEXT_TOP "选择 AutoDev 专用目录。登录凭据和加密缓存保存在当前 Windows 用户的个人配置中。"
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_RUN "$INSTDIR\AutoDev.exe"
!insertmacro MUI_PAGE_FINISH
!ifndef SIGNED_UNINSTALLER
  !insertmacro MUI_UNPAGE_CONFIRM
  !insertmacro MUI_UNPAGE_INSTFILES
!endif
!insertmacro MUI_LANGUAGE "SimpChinese"
!ifndef GENERATE_UNINSTALLER
Var update
Var stage
Var previous
Var oldIcon
Var appSaved
Var clipSaved
Var unSaved
Var newApp
Var newClip
Var newUn
!endif

; NSIS 3.04 predates !uninstfinalize. The first pass only writes the
; uninstaller next to this temporary generator, never to the installation.
!ifdef GENERATE_UNINSTALLER
SilentInstall silent
Section
  ClearErrors
  WriteUninstaller "$EXEDIR\Uninstall.exe"
  IfErrors 0 +2
    SetErrorLevel 1
SectionEnd
!else
Function .onInit
  SetShellVarContext current
  ${IfNot} ${RunningX64}
    MessageBox MB_ICONSTOP "此版本需要 64 位 Windows。" /SD IDOK
    Abort
  ${EndIf}
  ReadRegStr $previous HKCU "${REGKEY}" "InstallLocation"
  ReadRegStr $oldIcon HKCU "${REGKEY}" "DisplayIcon"
  ${GetParameters} $0
  ClearErrors
  ${GetOptions} $0 "/AUTODEVUPDATE" $1
  ${IfNot} ${Errors}
    StrCpy $update 1
    SetSilent silent
    ${If} $previous == ""
    ${OrIf} $previous != $INSTDIR
      SetErrorLevel 2
      Abort
    ${EndIf}
  ${EndIf}
  StrCpy $1 300
  waitForExit:
  FindWindow $0 "" "${TITLE}"
  !ifndef FIXTURE
    ${If} $0 == 0
      FindWindow $0 "AutoDev.Workspace.Windows"
    ${EndIf}
  !endif
  ${If} $0 != 0
    ${If} $update == 1
    ${AndIf} $1 > 0
      IntOp $1 $1 - 1
      Sleep 100
      Goto waitForExit
    ${EndIf}
    MessageBox MB_ICONSTOP "请先从窗口或系统托盘退出 AutoDev，再运行安装程序。" /SD IDOK
    SetErrorLevel 3
    Abort
  ${EndIf}
  ${If} $update == 1
    Sleep 500
  ${EndIf}
FunctionEnd

Function .onVerifyInstDir
  ${GetRoot} "$INSTDIR" $0
  ${If} $0 == ""
  ${OrIf} $INSTDIR == $0
  ${OrIf} $INSTDIR == "$0\"
  ${OrIf} $INSTDIR == "$WINDIR"
  ${OrIf} $INSTDIR == "$SYSDIR"
    Abort
  ${EndIf}
FunctionEnd

!endif

!ifndef SIGNED_UNINSTALLER
Function un.onInit
  SetShellVarContext current
  FindWindow $0 "" "${TITLE}"
  ${If} $0 != 0
    MessageBox MB_ICONSTOP "请先从窗口或系统托盘退出 AutoDev。" /SD IDOK
    Abort
  ${EndIf}
FunctionEnd

!endif

!ifndef GENERATE_UNINSTALLER
; Stage on the selected volume. Only replace the three files owned by this product.
!macro Replace file saved written
  ${If} ${FileExists} "$INSTDIR\${file}"
    Rename "$INSTDIR\${file}" "$stage\old-${file}"
    IfErrors rollback
    StrCpy ${saved} 1
  ${EndIf}
  Rename "$stage\${file}" "$INSTDIR\${file}"
  IfErrors rollback
  StrCpy ${written} 1
!macroend
!macro Restore file saved written
  ${If} ${written} == 1
    Delete "$INSTDIR\${file}"
  ${EndIf}
  ${If} ${saved} == 1
    Rename "$stage\old-${file}" "$INSTDIR\${file}"
    IfErrors recovery
  ${EndIf}
!macroend

Section
  ${If} $oldIcon != "$INSTDIR\AutoDev.exe"
    IfFileExists "$INSTDIR\AutoDev.exe" occupied
    IfFileExists "$INSTDIR\login.mjpg" occupied
    IfFileExists "$INSTDIR\Uninstall.exe" occupied
  ${EndIf}
  System::Call 'kernel32::GetCurrentProcessId() i.r0'
  StrCpy $stage "$INSTDIR\.autodev-stage-$0"
  IfFileExists "$stage\*.*" occupied
  ClearErrors
  SetOutPath "$stage"
  IfErrors failed
  SetOverwrite off
  File /oname=AutoDev.exe "${APP}"
  IfErrors failed
  SetCompress off
  File /oname=login.mjpg "${CLIP}"
  SetCompress auto
  IfErrors failed
  !ifdef SIGNED_UNINSTALLER
    File /oname=Uninstall.exe "${SIGNED_UNINSTALLER}"
  !else
    WriteUninstaller "$stage\Uninstall.exe"
  !endif
  IfErrors failed
  SetOutPath "$INSTDIR"
  IfErrors failed
  !insertmacro Replace "AutoDev.exe" $appSaved $newApp
  !insertmacro Replace "login.mjpg" $clipSaved $newClip
  !insertmacro Replace "Uninstall.exe" $unSaved $newUn
  ${If} $update == 1
    ClearErrors
    Exec '"$INSTDIR\AutoDev.exe"'
    IfErrors rollback
    StrCpy $1 300
    starting:
    Sleep 100
    FindWindow $0 "" "${TITLE}"
    ${If} $0 == 0
      IntOp $1 $1 - 1
      IntCmp $1 0 rollback rollback starting
    ${EndIf}
  ${EndIf}
  !ifndef FIXTURE
    CreateShortcut "$SMPROGRAMS\${NAME}.lnk" "$INSTDIR\AutoDev.exe"
    CreateShortcut "$DESKTOP\${NAME}.lnk" "$INSTDIR\AutoDev.exe"
    ${If} $oldIcon == "$INSTDIR\AutoDev.exe"
      Delete "$INSTDIR\WebView2Loader.dll"
    ${EndIf}
  !endif
  ; Move an existing opt-in only if the value points to our former installation.
  ${If} $previous != ""
  ${AndIf} $previous != $INSTDIR
    ReadRegStr $0 HKCU "${RUNKEY}" "AutoDevWorkspace"
    ${If} $0 == '"$previous\AutoDev.exe" --startup'
      WriteRegStr HKCU "${RUNKEY}" "AutoDevWorkspace" '"$INSTDIR\AutoDev.exe" --startup'
    ${ElseIf} $0 == '"$previous\AutoDev.exe" --startup-tray'
      WriteRegStr HKCU "${RUNKEY}" "AutoDevWorkspace" '"$INSTDIR\AutoDev.exe" --startup-tray'
    ${EndIf}
  ${EndIf}
  WriteRegStr HKCU "${REGKEY}" "DisplayName" "${NAME}"
  WriteRegStr HKCU "${REGKEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "${REGKEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${REGKEY}" "DisplayIcon" "$INSTDIR\AutoDev.exe"
  WriteRegStr HKCU "${REGKEY}" "Publisher" "${PUBLISHER}"
  WriteRegStr HKCU "${REGKEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegDWORD HKCU "${REGKEY}" "NoModify" 1
  WriteRegDWORD HKCU "${REGKEY}" "NoRepair" 1
  Delete "$stage\old-AutoDev.exe"
  Delete "$stage\old-login.mjpg"
  Delete "$stage\old-Uninstall.exe"
  RMDir "$stage"
  SetErrorLevel 0
  Goto done
  occupied:
    MessageBox MB_ICONSTOP "目录内存在同名文件，请选择另一个空目录。" /SD IDOK
    SetErrorLevel 4
    Abort
  rollback:
    ClearErrors
    !insertmacro Restore "Uninstall.exe" $unSaved $newUn
    !insertmacro Restore "login.mjpg" $clipSaved $newClip
    !insertmacro Restore "AutoDev.exe" $appSaved $newApp
  failed:
    SetOutPath "$TEMP"
    Delete "$stage\AutoDev.exe"
    Delete "$stage\login.mjpg"
    Delete "$stage\Uninstall.exe"
    RMDir "$stage"
    ${If} $update == 1
      Exec '"$INSTDIR\AutoDev.exe"'
      MessageBox MB_ICONEXCLAMATION "未能完成更新，保留原版本。请检查安装目录权限和磁盘空间。"
    ${Else}
      MessageBox MB_ICONEXCLAMATION "安装未完成，请检查目录权限和磁盘空间。" /SD IDOK
    ${EndIf}
    SetErrorLevel 5
    Abort
  recovery:
    MessageBox MB_ICONSTOP "部分文件被占用。旧文件已保留在 $stage ，请关闭工作台后再试。" /SD IDOK
    SetErrorLevel 6
    Abort
  done:
SectionEnd
!endif

!ifndef SIGNED_UNINSTALLER
Section "Uninstall"
  ReadRegStr $1 HKCU "${RUNKEY}" "AutoDevWorkspace"
  ${If} $1 == '"$INSTDIR\AutoDev.exe" --startup'
  ${OrIf} $1 == '"$INSTDIR\AutoDev.exe" --startup-tray'
    DeleteRegValue HKCU "${RUNKEY}" "AutoDevWorkspace"
  ${EndIf}
  Delete "$INSTDIR\AutoDev.exe"
  Delete "$INSTDIR\login.mjpg"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
  ReadRegStr $0 HKCU "${REGKEY}" "InstallLocation"
  ${If} $0 == $INSTDIR
    DeleteRegKey HKCU "${REGKEY}"
    !ifndef FIXTURE
      Delete "$SMPROGRAMS\${NAME}.lnk"
      Delete "$DESKTOP\${NAME}.lnk"
      System::Call 'advapi32::CredDeleteW(w "AutoDev.Workspace/auto.yangtaoer.com.cn", i 1, i 0) i.r0'
      Delete "$LOCALAPPDATA\AutoDev\Workspace\Native\workspace.sqlite3"
      Delete "$LOCALAPPDATA\AutoDev\Workspace\Native\window.json"
      RMDir "$LOCALAPPDATA\AutoDev\Workspace\Native"
      Delete "$LOCALAPPDATA\AutoDev\Workspace\window.json"
      RMDir "$LOCALAPPDATA\AutoDev\Workspace"
    !endif
  ${EndIf}
SectionEnd
!endif
