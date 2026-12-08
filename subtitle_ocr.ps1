$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$await = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
} | Select-Object -First 1
function Wait-Result($operation, $type) {
    $task = $await.MakeGenericMethod($type).Invoke($null, @($operation))
    return $task.GetAwaiter().GetResult()
}
$ocr = [Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]
$language = [Windows.Globalization.Language,Windows.Foundation,ContentType=WindowsRuntime]::new('zh-Hans-CN')
$engine = $ocr::TryCreateFromLanguage($language)
if ($null -eq $engine) { throw 'Windows simplified Chinese OCR is unavailable.' }
$streamType = [Windows.Storage.Streams.InMemoryRandomAccessStream,Windows.Storage.Streams,ContentType=WindowsRuntime]
$writerType = [Windows.Storage.Streams.DataWriter,Windows.Storage.Streams,ContentType=WindowsRuntime]
$decoderType = [Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
$bitmapType = [Windows.Graphics.Imaging.SoftwareBitmap,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
$resultType = [Windows.Media.Ocr.OcrResult,Windows.Foundation,ContentType=WindowsRuntime]
[Console]::WriteLine('ready')
while ($null -ne ($line = [Console]::ReadLine())) {
    $stream = $streamType::new()
    try {
        $writer = $writerType::new($stream)
        try {
            $writer.WriteBytes([Convert]::FromBase64String($line))
            $null = Wait-Result ($writer.StoreAsync()) ([uint32])
            $null = $writer.DetachStream()
        } finally { $writer.Dispose() }
        $stream.Seek(0)
        $decoder = Wait-Result ($decoderType::CreateAsync($stream)) $decoderType
        $bitmap = Wait-Result ($decoder.GetSoftwareBitmapAsync()) $bitmapType
        try { $result = Wait-Result ($engine.RecognizeAsync($bitmap)) $resultType }
        finally { $bitmap.Dispose() }
        $json = @{text=($result.Lines.Text -join ' ')} | ConvertTo-Json -Compress
        [Console]::WriteLine($json)
    } catch {
        [Console]::WriteLine('{"error":"OCR frame failed"}')
    } finally { $stream.Dispose() }
}
