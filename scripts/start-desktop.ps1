[CmdletBinding()]
param([switch]$Verify, [switch]$Rebuild)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$gui = Join-Path $root 'gui'
$desktop = Join-Path $gui 'apps\desktop'
$web = Join-Path $gui 'apps\web\dist'
$electron = Join-Path $desktop 'node_modules\electron\dist\electron.exe'
$python = Join-Path $root '.venv\Scripts\python.exe'
if ($env:MISAKA_DEV_PYTHON) { $python = $env:MISAKA_DEV_PYTHON }
if ($Rebuild) {
    Push-Location -LiteralPath $gui
    try {
        & node.exe apps/desktop/node_modules/typescript/bin/tsc -p apps/desktop/tsconfig.json
        if ($LASTEXITCODE) { throw 'Desktop shell build failed.' }
        & node.exe --input-type=module -e "import {build} from 'vite'; await build({root:'apps/web',build:{emptyOutDir:false}})"
        if ($LASTEXITCODE) { throw 'Web build failed.' }
    } finally { Pop-Location }
}
foreach ($file in @($python, $electron, "$web\index.html", "$desktop\dist\main.js")) {
    if (!(Test-Path -LiteralPath $file -PathType Leaf)) {
        throw "Missing $file. See docs\desktop\local.md for setup."
    }
}
$profileRoot = Join-Path $root '.work\desktop-dev'
if ($Verify) { $profileRoot = Join-Path $root ('.work\desktop-check\' + [guid]::NewGuid().ToString('N')) }
$start = New-Object System.Diagnostics.ProcessStartInfo
$start.UseShellExecute = $false
$start.WorkingDirectory = $desktop
$start.EnvironmentVariables.Clear()
foreach ($name in 'SystemRoot','WINDIR','SystemDrive','COMSPEC','PATHEXT','PATH','ProgramFiles','ProgramFiles(x86)','ProgramData','TEMP','TMP','USERPROFILE','HOME','APPDATA','LOCALAPPDATA','LANG','TZ') {
    $value = [Environment]::GetEnvironmentVariable($name)
    if ($value) { $start.EnvironmentVariables[$name] = $value }
}
$start.EnvironmentVariables['MISAKA_DEV_PYTHON'] = $python
$start.EnvironmentVariables['MISAKA_DEV_AGENT_DIR'] = $root
$start.EnvironmentVariables['MISAKA_DEV_UI_DIR'] = $web
$start.EnvironmentVariables['MISAKA_HOME'] = $profileRoot
$start.EnvironmentVariables['MISAKA_TELEMETRY'] = '0'
$start.FileName = $electron
$start.Arguments = '. --lang=zh-CN'
if ($Verify) {
    $tmp = Join-Path $profileRoot 'tmp'
    [void][IO.Directory]::CreateDirectory($tmp)
    foreach ($name in 'TMP','TEMP','TMPDIR') { $start.EnvironmentVariables[$name] = $tmp }
    $start.EnvironmentVariables['MISAKA_OFFLINE'] = '1'
    $start.Arguments += ' --misaka-verify-install'
}
$child = [Diagnostics.Process]::Start($start)
if ($Verify) {
    if (!$child.WaitForExit(90000)) { throw 'Desktop self-check timed out.' }
    if ($child.ExitCode -ne 0) { throw "Desktop self-check failed ($($child.ExitCode))." }
    Write-Output "Desktop self-check passed with $python and $web"
}
