$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$Python = if ($env:DESKTOP_AGENT_PYTHON) {
    $env:DESKTOP_AGENT_PYTHON
} else {
    (Get-Command python -ErrorAction Stop).Source
}
& $Python -B agent.py start

