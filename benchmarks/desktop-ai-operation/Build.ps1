$ErrorActionPreference = 'Stop'
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Out = Join-Path $Here 'bin'
New-Item -ItemType Directory -Path $Out -Force | Out-Null
$Compiler = Join-Path $env:SystemRoot 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
& $Compiler /nologo /target:winexe /optimize+ /r:System.Windows.Forms.dll /r:System.Drawing.dll "/out:$(Join-Path $Out 'PrismBenchmarkLab.exe')" (Join-Path $Here 'Program.cs')
if ($LASTEXITCODE -ne 0) { throw "C# benchmark build failed ($LASTEXITCODE)" }
Get-Item -LiteralPath (Join-Path $Out 'PrismBenchmarkLab.exe') | Select-Object FullName,Length
