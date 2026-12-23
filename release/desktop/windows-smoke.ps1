# Only for a fresh disposable Windows runner. This installs a real program.
param(
    [Parameter(Mandatory)][string]$Candidate,
    [Parameter(Mandatory)][string]$Gui
)
$ErrorActionPreference = 'Stop'
if ($env:GITHUB_ACTIONS -ne 'true' -or $env:RUNNER_ENVIRONMENT -ne 'github-hosted') {
    throw 'Run the native rehearsal on a disposable hosted Windows runner.'
}
$Candidate = (Resolve-Path $Candidate).Path
$Gui = (Resolve-Path $Gui).Path
$manifest = Get-Content "$Candidate/desktop-manifest.json" -Raw | ConvertFrom-Json
$installer = Join-Path $Candidate $manifest.installer.name
$slot = $manifest.bundleSha256.Substring(0, 12)
$parent = Join-Path $env:LOCALAPPDATA 'Programs\Misaka'
$profile = Join-Path $env:APPDATA 'Misaka\MisakaHome'
$key = 'HKCU:\Software\Luciole Studio\Misaka'
$shortcut = Join-Path ([Environment]::GetFolderPath('Programs')) 'Misaka.lnk'
$cliLink = Join-Path ([Environment]::GetFolderPath('Programs')) "Misaka\Misaka CLI $($manifest.appVersion) $slot.lnk"
foreach ($path in $parent, $key, $profile, $shortcut, $cliLink) {
    if (Test-Path $path) { throw 'Refusing a runner with an existing installation or user data.' }
}
if ((Get-FileHash $installer -Algorithm SHA256).Hash -ne $manifest.installer.sha256) {
    throw 'Installer digest mismatch.'
}
$project = Join-Path $env:RUNNER_TEMP '中文 研究项目'
New-Item -ItemType Directory -Path $project, $profile -Force | Out-Null
$originals = @("$project/原文.md", "$profile/settings.json")
foreach ($file in $originals) { Set-Content $file -Value '{}' -NoNewline }
function Invoke-DesktopProbe([string]$Program, [string]$Argument) {
    $result = Start-Process -FilePath $Program -ArgumentList $Argument -WindowStyle Hidden -PassThru -Wait
    if ($result.ExitCode -ne 0) { throw "Desktop check exited with $($result.ExitCode)" }
}
function Test-InstalledCli([string]$SlotPath) {
    if (-not (Test-Path -LiteralPath $cliLink -PathType Leaf)) { throw 'CLI shortcut missing.' }
    $shell = New-Object -ComObject Shell.Application
    $linkTarget = $shell.Namespace((Split-Path -Parent $cliLink)).ParseName((Split-Path -Leaf $cliLink)).GetLink.Path
    $expected = [IO.Path]::GetFullPath((Join-Path $SlotPath 'resources\agent\bin\misaka.exe'))
    if ([IO.Path]::GetFullPath($linkTarget) -ne $expected) {
        throw "CLI shortcut points outside the installed slot: $linkTarget != $expected"
    }
    $env:MISAKA_HOME = Join-Path $env:RUNNER_TEMP 'cli-probe'
    $env:MISAKA_OFFLINE = '1'
    $reported = & $expected --version
    if ($LASTEXITCODE -ne 0 -or $reported -ne $manifest.agentVersion) { throw 'CLI version mismatch.' }
}
Invoke-DesktopProbe $installer '/S'
$before = (Get-FileHash $shortcut).Hash
$installed = Join-Path $parent $slot
if ($manifest.appVersion -ne $manifest.guiVersion -or
    (Get-ItemPropertyValue $key -Name InstallBase) -ne $parent) {
    throw 'Desktop version or default installation base mismatch.'
}
$payload = Join-Path $Candidate 'win-unpacked'
$index = Join-Path $payload 'resources/web/index.html'
$saved = [IO.File]::ReadAllBytes($index)
$broken = Join-Path $env:RUNNER_TEMP 'broken-upgrade.exe'
try {
    # Build an invalid second slot from a disposable copy. Only the staged HTML changes.
    Add-Content -LiteralPath $index -Value '<!-- fixture -->'
    $owned = Join-Path $Candidate 'installed-files.nsh'
    $nsi = Join-Path $Gui 'apps\desktop\build\installer.nsi'
    & makensis /V2 /INPUTCHARSET UTF8 '/DAPP_VERSION=99.0.0' '/DSLOT=invalid-test' "/DOWNED_FILES=$owned" "/DPAYLOAD=$payload" "/DOUTPUT=$broken" $nsi
    if ($LASTEXITCODE) { throw 'Could not build the damaged upgrade fixture.' }
    $failed = Start-Process -FilePath $broken -ArgumentList '/S' -WindowStyle Hidden -PassThru -Wait
    if ($failed.ExitCode -eq 0) { throw 'Damaged upgrade was accepted.' }
} finally {
    [IO.File]::WriteAllBytes($index, $saved)
}
if ((Test-Path "$parent/invalid-test") -or (Get-FileHash $shortcut).Hash -ne $before -or
    (Get-ItemPropertyValue $key -Name Current) -ne $slot) {
    throw 'Failed upgrade changed the working installation.'
}
Test-InstalledCli $installed
Invoke-DesktopProbe "$installed/Misaka.exe" '--misaka-verify-install'
Invoke-DesktopProbe "$installed/Uninstall.exe" '/S'
if ((Test-Path $installed) -or (Test-Path $shortcut) -or (Test-Path $cliLink)) { throw 'Incomplete uninstall.' }
# The /D destination is last. The uninstaller owns a version slot, not this folder.
$custom = Join-Path $env:RUNNER_TEMP '研究 しおり'
New-Item -ItemType Directory -Path $custom | Out-Null
$sentinel = Join-Path $custom '资料.md'
Set-Content -LiteralPath $sentinel -Value 'keep' -NoNewline
Invoke-DesktopProbe $installer "/S /D=$custom"
$instance = Join-Path $custom $slot
if ((Get-ItemPropertyValue $key -Name InstallBase) -ne $custom) { throw 'Custom path lost.' }
Test-InstalledCli $instance
Invoke-DesktopProbe "$instance/Misaka.exe" '--misaka-verify-install'
$extra = Join-Path $instance 'user-note.md'
Set-Content -LiteralPath $extra -Value 'keep' -NoNewline
Invoke-DesktopProbe "$instance/Uninstall.exe" '/S'
foreach ($file in $extra,$sentinel) {
    if ((Get-Content -LiteralPath $file -Raw) -ne 'keep') { throw 'Custom folder content lost.' }
}
if ((Test-Path "$instance/Misaka.exe") -or (Test-Path $shortcut) -or (Test-Path $cliLink)) { throw 'Incomplete custom uninstall.' }
foreach ($file in $originals) {
    if ((Get-Content $file -Raw) -ne '{}') { throw 'Profile or project changed.' }
}
