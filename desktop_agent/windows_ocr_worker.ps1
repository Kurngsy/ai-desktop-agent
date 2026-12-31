$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = New-Object System.Text.UTF8Encoding($false)
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)

Add-Type -AssemblyName System.Runtime.WindowsRuntime
[Windows.Storage.Streams.InMemoryRandomAccessStream, Windows.Storage.Streams, ContentType=WindowsRuntime] | Out-Null
[Windows.Storage.Streams.DataWriter, Windows.Storage.Streams, ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics.Imaging, ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrResult, Windows.Foundation, ContentType=WindowsRuntime] | Out-Null

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1
})[0]

function Await-WinRt($operation, $resultType) {
    $task = $asTaskGeneric.MakeGenericMethod($resultType).Invoke($null, @($operation))
    $task.Wait()
    return $task.Result
}

$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) {
    [Console]::Out.WriteLine('{"ready":false,"error":"windows_ocr_engine_unavailable"}')
    [Console]::Out.Flush()
    exit 2
}
[Console]::Out.WriteLine((@{ready=$true; language=$engine.RecognizerLanguage.LanguageTag} | ConvertTo-Json -Compress))
[Console]::Out.Flush()

while ($null -ne ($line = [Console]::In.ReadLine())) {
    if ([string]::IsNullOrWhiteSpace($line)) { continue }
    $request = $null
    try {
        $request = $line | ConvertFrom-Json
        $requestId = [string]$request.id
        $bytes = [Convert]::FromBase64String([string]$request.image_base64)
        $stream = New-Object Windows.Storage.Streams.InMemoryRandomAccessStream
        $writer = New-Object Windows.Storage.Streams.DataWriter($stream.GetOutputStreamAt(0))
        $writer.WriteBytes($bytes)
        [void](Await-WinRt ($writer.StoreAsync()) ([uint32]))
        [void](Await-WinRt ($writer.FlushAsync()) ([bool]))
        $stream.Seek(0)
        $decoder = Await-WinRt ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $bitmap = Await-WinRt ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $result = Await-WinRt ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
        $lines = @()
        foreach ($recognizedLine in $result.Lines) {
            $words = @()
            foreach ($word in $recognizedLine.Words) {
                $rect = $word.BoundingRect
                $words += @{
                    text = [string]$word.Text
                    bbox = @([double]$rect.X, [double]$rect.Y, [double]$rect.Width, [double]$rect.Height)
                }
            }
            $lines += @{text=[string]$recognizedLine.Text; words=$words}
        }
        $response = @{
            id=$requestId
            ok=$true
            language=$engine.RecognizerLanguage.LanguageTag
            image_width=[int]$bitmap.PixelWidth
            image_height=[int]$bitmap.PixelHeight
            text=[string]$result.Text
            text_angle=[double]$result.TextAngle
            lines=$lines
        }
        $bitmap.Dispose()
        $stream.Dispose()
    } catch {
        $response = @{
            id=if ($null -ne $request) { [string]$request.id } else { '' }
            ok=$false
            error=('{0}: {1}' -f $_.Exception.GetType().Name, $_.Exception.Message)
        }
    }
    [Console]::Out.WriteLine(($response | ConvertTo-Json -Compress -Depth 8))
    [Console]::Out.Flush()
}
