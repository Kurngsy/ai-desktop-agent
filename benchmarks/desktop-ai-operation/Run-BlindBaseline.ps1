param(
  [ValidateSet('choice','form')][string]$Task = 'choice',
  [int]$Seed = 20270102,
  [int]$Rounds = 12,
  [Parameter(Mandatory = $true)][string]$Output
)

$ErrorActionPreference = 'Stop'
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Exe = Join-Path $Here 'bin\PrismBenchmarkLab.exe'
if (-not (Test-Path -LiteralPath $Exe)) { & (Join-Path $Here 'Build.ps1') }
$Output = [IO.Path]::GetFullPath($Output)
Add-Type -AssemblyName System.Windows.Forms
Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class BlindInput {
  [StructLayout(LayoutKind.Sequential)] public struct POINT { public int X; public int Y; }
  [DllImport("user32.dll")] public static extern bool ClientToScreen(IntPtr hWnd, ref POINT point);
  [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
  [DllImport("user32.dll")] public static extern void mouse_event(uint flags, uint dx, uint dy, uint data, UIntPtr extra);
  public static void Click(IntPtr hwnd, int clientX, int clientY) {
    POINT point = new POINT { X = clientX, Y = clientY };
    ClientToScreen(hwnd, ref point);
    SetCursorPos(point.X, point.Y);
    mouse_event(2, 0, 0, 0, UIntPtr.Zero);
    mouse_event(4, 0, 0, 0, UIntPtr.Zero);
  }
}
'@

if (Test-Path -LiteralPath $Output) { Remove-Item -LiteralPath $Output -Force }
$p = Start-Process -FilePath $Exe -ArgumentList @('--task',$Task,'--seed',"$Seed",'--rounds',"$Rounds",'--output',"`"$Output`"") -PassThru
try {
  for ($i = 0; $i -lt 100; $i++) {
    Start-Sleep -Milliseconds 100
    $p.Refresh()
    if ($p.MainWindowHandle -ne [IntPtr]::Zero) { break }
  }
  if ($p.MainWindowHandle -eq [IntPtr]::Zero) { throw 'Benchmark window did not appear.' }
  Start-Sleep -Milliseconds 800
  for ($round = 0; $round -lt $Rounds; $round++) {
    if ($Task -eq 'choice') {
      [BlindInput]::Click($p.MainWindowHandle, 150, 260)
    } else {
      [BlindInput]::Click($p.MainWindowHandle, 180, 315)
      Start-Sleep -Milliseconds 120
      [System.Windows.Forms.SendKeys]::SendWait('TOKEN-000')
      Start-Sleep -Milliseconds 120
      [BlindInput]::Click($p.MainWindowHandle, 175, 420)
      Start-Sleep -Milliseconds 120
      [BlindInput]::Click($p.MainWindowHandle, 170, 540)
    }
    Start-Sleep -Milliseconds 850
  }
  for ($i = 0; $i -lt 100 -and -not (Test-Path -LiteralPath $Output); $i++) { Start-Sleep -Milliseconds 100 }
  if (-not (Test-Path -LiteralPath $Output)) { throw 'Benchmark result was not written.' }
  Get-Content -Raw -LiteralPath $Output
} finally {
  if ($p -and -not $p.HasExited) { $p.Kill() }
}
