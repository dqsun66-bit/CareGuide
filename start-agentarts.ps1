[CmdletBinding()]
param(
    [string]$ConfigFile = '',
    [switch]$CheckOnly,
    [switch]$Tunnel,
    [string]$TunnelUrl = 'https://framing-starch-tartar.ngrok-free.dev'
)
$ErrorActionPreference = 'Stop'
if ([string]::IsNullOrWhiteSpace($ConfigFile)) {
    $ConfigFile = Join-Path $PSScriptRoot '.env'
}
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw '没有找到项目 Python 环境，请检查项目目录。'
}
$previousKey = $env:CAREGUIDE_AGENTARTS_KEY
try {
    if ([string]::IsNullOrWhiteSpace($env:CAREGUIDE_AGENTARTS_KEY)) {
        $keyFile = Join-Path $env:LOCALAPPDATA 'CareGuide\agentarts-key.dpapi'
        if (-not (Test-Path -LiteralPath $keyFile -PathType Leaf)) {
            throw '没有找到本机加密插件密钥，请先配置原来的 X-CareGuide-Key。'
        }
        $secureKey = (Get-Content -LiteralPath $keyFile -Raw).Trim() | ConvertTo-SecureString
        $env:CAREGUIDE_AGENTARTS_KEY = ([System.Net.NetworkCredential]::new('', $secureKey)).Password
    }
    $launchArgs = @('-u', '-m', 'scripts.start_agentarts', '--config-file', $ConfigFile)
    if ($CheckOnly) { $launchArgs += '--check-only' }
    if ($Tunnel) { $launchArgs += @('--tunnel', '--tunnel-url', $TunnelUrl) }
    Push-Location -LiteralPath $PSScriptRoot
    try {
        & $python @launchArgs
        if ($LASTEXITCODE -ne 0) { throw '启动检查未通过，请按上面的具体提示处理。' }
    } finally {
        Pop-Location
    }
} finally {
    $env:CAREGUIDE_AGENTARTS_KEY = $previousKey
    if ($null -ne $secureKey) { $secureKey.Dispose() }
}
