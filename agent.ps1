[CmdletBinding()]
param(
    [Parameter(Position = 0, Mandatory = $true)]
    [string]$Method,

    [Parameter(Position = 1)]
    [string]$ParamsJson,

    [object]$ParamsObject = $null,
    [string]$ParamsFile,
    [int]$Port = 0,
    [double]$Timeout = 0,

    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$ExtraArgs
)

$ErrorActionPreference = 'Stop'
$Python = if ($env:DESKTOP_AGENT_PYTHON) {
    $env:DESKTOP_AGENT_PYTHON
} else {
    (Get-Command python -ErrorAction Stop).Source
}
$AgentPy = Join-Path $PSScriptRoot 'agent.py'

$sourceCount = 0
if ($null -ne $ParamsObject) { $sourceCount++ }
if (-not [string]::IsNullOrWhiteSpace($ParamsJson)) { $sourceCount++ }
if (-not [string]::IsNullOrWhiteSpace($ParamsFile)) { $sourceCount++ }
if ($sourceCount -gt 1) {
    $error = @{
        ok = $false
        error = @{
            type = 'ClientInputError'
            kind = 'conflicting_param_sources'
            message = 'choose only one of -ParamsObject, -ParamsJson, or -ParamsFile'
            hint = 'Pass PowerShell Unicode objects with -ParamsObject to avoid pipe code-page corruption.'
        }
    } | ConvertTo-Json -Depth 5 -Compress
    Write-Output $error
    exit 2
}

$arguments = @('-B', $AgentPy, $Method)

if ($null -ne $ParamsObject) {
    $jsonText = ConvertTo-Json -InputObject $ParamsObject -Depth 30 -Compress
    $bytes = [System.Text.Encoding]::UTF8.GetBytes($jsonText)
    $encoded = [System.Convert]::ToBase64String($bytes)
    $arguments += @('--params-base64', $encoded)
}
elseif (-not [string]::IsNullOrWhiteSpace($ParamsJson)) {
    $bytes = [System.Text.Encoding]::UTF8.GetBytes($ParamsJson)
    $encoded = [System.Convert]::ToBase64String($bytes)
    $arguments += @('--params-base64', $encoded)
}
elseif (-not [string]::IsNullOrWhiteSpace($ParamsFile)) {
    $arguments += @('--params-file', $ParamsFile)
}

if ($Port -gt 0) {
    $arguments += @('--port', [string]$Port)
}
if ($Timeout -gt 0) {
    $arguments += @('--timeout', [string]$Timeout)
}
if ($null -ne $ExtraArgs) {
    foreach ($extra in $ExtraArgs) {
        $arguments += $extra
    }
}

& $Python @arguments
exit $LASTEXITCODE
