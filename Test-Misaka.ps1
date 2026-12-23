# Exercise the checked-out CLI, service and desktop contracts with local fixtures.
[CmdletBinding()]
param(
    [ValidateSet('unit','cpu','setup','positive','full','restricted','missing','deep','excerpt')]
    [string] $Case = 'unit'
)
$ErrorActionPreference = 'Stop'
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (!(Test-Path -LiteralPath $python -PathType Leaf)) { throw 'Run uv sync --frozen --group dev --extra serve first.' }
$checks = @{
    unit = @('tests/test_research_basics.py', 'tests/test_session_shared_prefix.py', 'tests/test_manuscript_format.py')
    cpu = @('tests/test_lcm_request_pages.py', 'tests/test_lcm_capacity_policy.py')
    setup = @('tests/serve/test_desktop_action_coverage.py', 'tests/serve/test_goal_pairing.py')
    positive = @('tests/serve/test_goal_native_loopback_receipts.py')
    restricted = @('tests/test_managed_context.py')
    missing = @('tests/serve/test_goal_delivery_rescue.py')
    deep = @('tests/serve/test_desk_native_delivery.py')
    excerpt = @('tests/test_research_excerpt_locations.py')
}
$checks.full = @($checks.Values | ForEach-Object { $_ } | Sort-Object -Unique)

# A managed pwsh may have started before our project was selected. Disable
# usage tracking in this process only. An already queued startup event also
# needs a non-network destination. Never alter user or machine preferences.
if ($PSVersionTable.PSEdition -eq 'Core') {
    $engine = Join-Path $PSHOME 'pwsh.exe'
    $metrics = [System.Management.Automation.PowerShell].Assembly.GetType(
        'Microsoft.PowerShell.Telemetry.ApplicationInsightsTelemetry')
    $flags = [Reflection.BindingFlags]'Static,Public,NonPublic'
    if (!$metrics -or !$metrics.GetProperty('CanSendTelemetry', $flags)) {
        throw 'Cannot verify the PowerShell telemetry setting on this runtime.'
    }
    if ($metrics.GetProperty('CanSendTelemetry', $flags).GetValue($null)) {
        $client = $metrics.GetProperty('s_telemetryClient', $flags).GetValue($null)
        $client.TelemetryConfiguration.DisableTelemetry = $true
        $channel = $client.TelemetryConfiguration.TelemetryChannel
        if ($channel.GetType().FullName -ne 'Microsoft.ApplicationInsights.Channel.InMemoryChannel') {
            throw 'Unrecognized PowerShell usage channel'
        }
        $channel.EndpointAddress = 'about:blank'
        if ($client.IsEnabled() -or $channel.EndpointAddress -ne 'about:blank') {
            throw 'PowerShell usage channel is still active.'
        }
    }
} else {
    $engine = Join-Path $PSHOME 'powershell.exe'
}

# Apply the documented opt-out BEFORE the child starts, then restore the
# caller's environment. No profiles, registry changes, or policy changes.
$settings = @{
    POWERSHELL_TELEMETRY_OPTOUT = '1'
    POWERSHELL_UPDATECHECK = 'Off'
    DOTNET_CLI_TELEMETRY_OPTOUT = '1'
    MISAKA_TELEMETRY = '0'
    PYTHONUTF8 = '1'
}
$saved = @{}
try {
    foreach ($name in $settings.Keys) {
        $saved[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
        [Environment]::SetEnvironmentVariable($name, $settings[$name], 'Process')
    }
    Push-Location -LiteralPath $PSScriptRoot
    try {
        $targets = $checks[$Case]
        & $python -B -m pytest -q -p no:cacheprovider --tb=short @targets
        $result = $LASTEXITCODE
    } finally { Pop-Location }
} finally {
    foreach ($name in $saved.Keys) {
        [Environment]::SetEnvironmentVariable($name, $saved[$name], 'Process')
    }
}
exit $result
