Unicode true
RequestExecutionLevel user
!include "MUI2.nsh"
!include "x64.nsh"
!include "FileFunc.nsh"
!define ROOT_KEY "Software\Luciole Studio\Misaka"
!define UNINSTALL_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\Misaka-${SLOT}"
!ifdef RELEASE_CERT
  !define PRODUCT "Misaka ${APP_VERSION}"
  !uninstfinalize '"${SIGNTOOL}" sign /sha1 ${RELEASE_CERT} /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 "%1"' = 0
!else
  !define PRODUCT "Misaka ${APP_VERSION} (Pilot)"
!endif
Name "${PRODUCT}"
OutFile "${OUTPUT}"
InstallDir "$LOCALAPPDATA\Programs\Misaka"
InstallDirRegKey HKCU "${ROOT_KEY}" "InstallBase"
ShowInstDetails nevershow
ShowUninstDetails nevershow
!ifdef RELEASE_COMPRESSION
  SetCompressor /SOLID lzma
  SetCompressorDictSize 32
!else
  SetCompressor /SOLID zlib
!endif
BrandingText "Misaka"
Icon "misaka.ico"
UninstallIcon "misaka.ico"
!define MUI_ICON "misaka.ico"
!define MUI_UNICON "misaka.ico"
!ifdef RELEASE_CERT
  !define MUI_WELCOMEPAGE_TEXT "$(Welcome)"
!else
  !define MUI_WELCOMEPAGE_TEXT "$(Unsigned)$\r$\n$\r$\n$(Welcome)"
!endif
!define MUI_FINISHPAGE_RUN "$INSTDIR\Misaka.exe"
!define MUI_FINISHPAGE_RUN_TEXT "$(Start)"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"
!insertmacro MUI_LANGUAGE "SimpChinese"
!insertmacro MUI_LANGUAGE "Japanese"

LangString Unsigned ${LANG_ENGLISH} "Unsigned pilot. Verify the installer source and checksum."
LangString Unsigned ${LANG_SIMPCHINESE} "未签名内测版。请核对安装包来源和摘要。"
LangString Unsigned ${LANG_JAPANESE} "未署名の試用版です。配布元とチェックサムを確認してください。"

!macro Messages ID Title Launch Bits Path Failed Busy
  LangString Welcome ${ID} "${Title}"
  LangString Start ${ID} "${Launch}"
  LangString X64 ${ID} "${Bits}"
  LangString InvalidDestination ${ID} "${Path}"
  LangString FailedCheck ${ID} "${Failed}"
  LangString un.Busy ${ID} "${Busy}"
!macroend
!insertmacro Messages ${LANG_ENGLISH} "Install for this account. Close Misaka first. Choose the application folder on the next page. Projects and preferences stay in the user profile." "Start Misaka" "64-bit Windows required." "Choose another application directory. Use a local drive and an unused build folder." "Startup check failed. Your old version and projects have been preserved." "Some application files are in use. Quit Misaka and retry uninstalling."
!insertmacro Messages ${LANG_SIMPCHINESE} "仅安装给当前用户。请先退出 Misaka，下一步可选择程序目录。安装和卸载都会保留用户资料、项目和设置。" "启动 Misaka" "需要 64 位 Windows。" "请选择本机磁盘中的应用目录，不能使用磁盘根目录或覆盖已有构建。" "安装检查未通过。原版本和项目已保留。" "部分应用文件仍被占用，卸载尚未完成。请退出 Misaka 后重试。"
!insertmacro Messages ${LANG_JAPANESE} "現在のユーザーのみにインストールします。事前に Misaka を終了してください。次の画面で保存先を選択できます。文書と設定は維持されます。" "Misaka を起動" "64 ビット版 Windows が必要です。" "ローカルの別のフォルダーを選択してください。" "起動確認に失敗しました。以前のバージョンと文書は維持されます。" "一部のファイルが使用中です。Misaka を終了して再試行してください。"

LangString SandboxHint ${LANG_ENGLISH} "Windows folder permissions may prevent startup. Try the default installation folder or another location."
LangString SandboxHint ${LANG_SIMPCHINESE} "Windows 目录权限可能阻止了程序启动。请尝试使用默认安装目录或其他目录。"
LangString SandboxHint ${LANG_JAPANESE} "Windows のフォルダー権限が起動を妨げている可能性があります。既定のインストール先か別のフォルダーをお試しください。"

Var ProbeCode
Var Base
Var SlotPath
Var Stage
Var PrevSlot
Var PrevBase
Var RemovalFailed
Function .onInit
  ${IfNot} ${RunningX64}
    MessageBox MB_ICONSTOP "$(X64)" /SD IDOK
    Abort
  ${EndIf}
FunctionEnd

Function ValidateLocation
  StrCpy $Base "$INSTDIR"
  StrCpy $SlotPath "$Base\${SLOT}"
  StrCpy $0 "$Base" 2
  StrCmp $0 "\\" invalid
  ${GetRoot} "$Base" $0
  StrCmp $0 "" invalid
  StrCmp "$0\" "$Base" invalid
  StrCmp "$0" "$Base" invalid
  StrLen $0 "$Base"
  IntCmp $0 116 valid valid invalid
  valid:
  IfFileExists "$SlotPath\*.*" invalid
  ReadRegStr $0 HKCU "${UNINSTALL_KEY}" "InstallLocation"
  StrCmp $0 "" +2
    IfFileExists "$0\Uninstall.exe" invalid
  ClearErrors
  Return
  invalid:
    SetErrors
FunctionEnd

Function .onVerifyInstDir
  ClearErrors
  Call ValidateLocation
  IfErrors 0 +2
    Abort
FunctionEnd

Section "Misaka"
  SetShellVarContext current
  ClearErrors
  Call ValidateLocation
  IfErrors 0 ready
    MessageBox MB_ICONSTOP "$(InvalidDestination)" /SD IDOK
    SetErrorLevel 40
    Abort
  ready:
  StrCpy $2 41
  ClearErrors
  CreateDirectory "$Base"
  GetTempFileName $Stage "$Base"
  IfErrors prepareFailed
  Delete "$Stage"
  IfErrors prepareFailed
  ; Never grant access to an existing directory, even if the temporary name was reused.
  System::Call 'kernel32::CreateDirectoryW(w "$Stage", p 0) i .r0'
  StrCmp $0 0 prepareFailed
  StrCpy $INSTDIR "$Stage"
  SetOutPath "$INSTDIR"
  IfErrors failed
  ; Electron checks sandbox access to icudtl.dat. Let the probe decide if the grant fails.
  nsExec::Exec '"$SYSDIR\icacls.exe" "$Stage" /grant "*S-1-15-2-1:(OI)(CI)(RX)"'
  Pop $0
  ClearErrors
  File /r "${PAYLOAD}\*.*"
  IfErrors failed
  StrCpy $2 42
  ClearErrors
  ExecWait '"$INSTDIR\Misaka.exe" --misaka-verify-install' $0
  IfErrors failed
  StrCmp $0 0 passed
  StrCpy $2 43
  IntFmt $ProbeCode "0x%08X" $0
  failed:
    SetOutPath "$TEMP"
    ; Only names from the packaged payload are eligible, never the chosen base.
    !ifdef OWNED_FILES
      !include "${OWNED_FILES}"
    !endif
    Delete "$INSTDIR\Uninstall.exe"
    RMDir "$INSTDIR"
  prepareFailed:
    StrCmp $ProbeCode "" showFailure
    StrCmp $ProbeCode "0x80000003" 0 +2
      StrCpy $ProbeCode "$ProbeCode$\r$\n$(SandboxHint)"
    StrCpy $ProbeCode "$\r$\n$ProbeCode"
  showFailure:
    MessageBox MB_ICONSTOP "$(FailedCheck)$ProbeCode" /SD IDOK
    SetErrorLevel $2
    Abort
  passed:
  StrCpy $2 44
  ClearErrors
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  IfErrors failed
  SetOutPath "$TEMP"
  StrCpy $2 45
  StrCpy $3 20
  tryActivate:
  IfFileExists "$SlotPath\*.*" failed
  ClearErrors
  Rename "$Stage" "$SlotPath"
  IfErrors 0 activated
  IntOp $3 $3 - 1
  IntCmp $3 0 failed failed
  Sleep 500
  Goto tryActivate
  activated:
  StrCpy $INSTDIR "$SlotPath"
  SetOutPath "$INSTDIR"
  StrCpy $2 46
  ReadRegStr $PrevSlot HKCU "${ROOT_KEY}" "Current"
  ReadRegStr $PrevBase HKCU "${ROOT_KEY}" "InstallBase"
  ClearErrors
  WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayName" "${PRODUCT} · ${SLOT}"
  IfErrors registrationFailed
  WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayVersion" "${APP_VERSION}"
  IfErrors registrationFailed
  WriteRegStr HKCU "${UNINSTALL_KEY}" "Publisher" "Misaka Desktop"
  IfErrors registrationFailed
  WriteRegStr HKCU "${UNINSTALL_KEY}" "InstallLocation" "$INSTDIR"
  IfErrors registrationFailed
  WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayIcon" "$INSTDIR\Misaka.exe"
  IfErrors registrationFailed
  WriteRegStr HKCU "${UNINSTALL_KEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  IfErrors registrationFailed
  WriteRegDWORD HKCU "${UNINSTALL_KEY}" "NoModify" 1
  IfErrors registrationFailed
  WriteRegDWORD HKCU "${UNINSTALL_KEY}" "NoRepair" 1
  IfErrors registrationFailed
  StrCpy $2 47
  CreateDirectory "$SMPROGRAMS\Misaka"
  IfErrors registrationFailed
  IfFileExists "$SMPROGRAMS\Misaka\Misaka CLI ${APP_VERSION} ${SLOT}.lnk" registrationFailed
  ; Preserve old links in their own folders until all registry writes succeed.
  IfFileExists "$SMPROGRAMS\Misaka.previous-menu-${SLOT}.lnk" registrationFailed
  IfFileExists "$DESKTOP\Misaka.previous-desk-${SLOT}.lnk" registrationFailed
  IfFileExists "$SMPROGRAMS\Misaka.lnk" 0 stageDesktop
  Rename "$SMPROGRAMS\Misaka.lnk" "$SMPROGRAMS\Misaka.previous-menu-${SLOT}.lnk"
  IfErrors registrationFailed
  stageDesktop:
  IfFileExists "$DESKTOP\Misaka.lnk" 0 makeLinks
  Rename "$DESKTOP\Misaka.lnk" "$DESKTOP\Misaka.previous-desk-${SLOT}.lnk"
  IfErrors restoreMenu
  makeLinks:
  ClearErrors
  CreateShortCut "$SMPROGRAMS\Misaka\Misaka ${APP_VERSION} ${SLOT}.lnk" "$INSTDIR\Misaka.exe"
  IfErrors linkFailed
  CreateShortCut "$SMPROGRAMS\Misaka.lnk" "$INSTDIR\Misaka.exe"
  IfErrors linkFailed
  CreateShortCut "$DESKTOP\Misaka.lnk" "$INSTDIR\Misaka.exe"
  IfErrors linkFailed
  ; A per-slot console shortcut leaves existing standalone commands and PATH untouched.
  SetOutPath "$PROFILE"
  IfErrors linkFailed
  CreateShortCut "$SMPROGRAMS\Misaka\Misaka CLI ${APP_VERSION} ${SLOT}.lnk" "$INSTDIR\resources\agent\bin\misaka.exe" "" "$INSTDIR\Misaka.exe"
  IfErrors linkFailed
  WriteRegStr HKCU "${ROOT_KEY}" "InstallBase" "$Base"
  IfErrors registryFailed
  WriteRegStr HKCU "${ROOT_KEY}" "Current" "${SLOT}"
  IfErrors registryFailed
  Delete "$SMPROGRAMS\Misaka.previous-menu-${SLOT}.lnk"
  Delete "$DESKTOP\Misaka.previous-desk-${SLOT}.lnk"
  ClearErrors
  Goto complete
  registryFailed:
    StrCmp $PrevBase "" 0 +3
      DeleteRegValue HKCU "${ROOT_KEY}" "InstallBase"
      Goto restoreCurrent
    WriteRegStr HKCU "${ROOT_KEY}" "InstallBase" "$PrevBase"
    restoreCurrent:
    StrCmp $PrevSlot "" 0 +3
      DeleteRegValue HKCU "${ROOT_KEY}" "Current"
      Goto linkFailed
    WriteRegStr HKCU "${ROOT_KEY}" "Current" "$PrevSlot"
  linkFailed:
    Delete "$SMPROGRAMS\Misaka\Misaka CLI ${APP_VERSION} ${SLOT}.lnk"
    Delete "$SMPROGRAMS\Misaka\Misaka ${APP_VERSION} ${SLOT}.lnk"
    Delete "$SMPROGRAMS\Misaka.lnk"
    Delete "$DESKTOP\Misaka.lnk"
    IfFileExists "$DESKTOP\Misaka.previous-desk-${SLOT}.lnk" 0 restoreMenu
    Rename "$DESKTOP\Misaka.previous-desk-${SLOT}.lnk" "$DESKTOP\Misaka.lnk"
  restoreMenu:
    IfFileExists "$SMPROGRAMS\Misaka.previous-menu-${SLOT}.lnk" 0 registrationFailed
    Rename "$SMPROGRAMS\Misaka.previous-menu-${SLOT}.lnk" "$SMPROGRAMS\Misaka.lnk"
  registrationFailed:
    DeleteRegKey HKCU "${UNINSTALL_KEY}"
    Goto failed
  complete:
SectionEnd

Function un.onInit
  ReadRegStr $0 HKCU "${UNINSTALL_KEY}" "InstallLocation"
  StrCmp $INSTDIR "$0" +2
    Abort
  ${GetFileName} "$INSTDIR" $0
  StrCmp $0 "${SLOT}" +2
    Abort
FunctionEnd

Section "Uninstall"
  SetShellVarContext current
  ; Check the executable first and keep this uninstaller registered for any retry.
  SetOutPath "$TEMP"
  IfFileExists "$INSTDIR\Misaka.exe" 0 removePayload
  ClearErrors
  Delete "$INSTDIR\Misaka.exe"
  IfErrors incomplete
  removePayload:
  StrCpy $RemovalFailed 0
  !ifdef OWNED_FILES
    !include "${OWNED_FILES}"
  !else
    StrCpy $RemovalFailed 1
  !endif
  StrCmp $RemovalFailed 0 cleaned incomplete
  cleaned:
  ; A non-empty directory may contain a user's own files. Never remove recursively.
  Delete "$SMPROGRAMS\Misaka\Misaka CLI ${APP_VERSION} ${SLOT}.lnk"
  Delete "$SMPROGRAMS\Misaka\Misaka ${APP_VERSION} ${SLOT}.lnk"
  RMDir "$SMPROGRAMS\Misaka"
  ReadRegStr $0 HKCU "${ROOT_KEY}" "Current"
  StrCmp $0 "${SLOT}" 0 keep
    Delete "$DESKTOP\Misaka.lnk"
    Delete "$SMPROGRAMS\Misaka.lnk"
    DeleteRegValue HKCU "${ROOT_KEY}" "Current"
  keep:
  ClearErrors
  DeleteRegKey HKCU "${UNINSTALL_KEY}"
  IfErrors incomplete
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
  ClearErrors
  Goto done
  incomplete:
    MessageBox MB_ICONSTOP "$(un.Busy)" /SD IDOK
    SetErrorLevel 51
    Abort
  done:
SectionEnd
