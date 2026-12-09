param(
    [Parameter(Mandatory)] [string] $FfmpegArtifact,
    [Parameter(Mandatory)] [string] $PortableRoot,
    [Parameter(Mandatory)] [string] $Output
)

$ErrorActionPreference = 'Stop'
$portable = (Resolve-Path -LiteralPath $PortableRoot).Path
$artifact = (Resolve-Path -LiteralPath $FfmpegArtifact).Path
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$stage = Join-Path ([System.IO.Path]::GetTempPath()) ('vf-publish-' + [guid]::NewGuid().ToString('N'))
$program = Join-Path $stage 'VideoFinder'
$media = Join-Path $stage 'ffmpeg-artifact'
New-Item -ItemType Directory -Path $program, $media | Out-Null
tar.exe -xf $artifact -C $media
if ($LASTEXITCODE) { throw 'Cannot extract the FFmpeg build artifact.' }

Get-Content -LiteralPath "$media/SHA256SUMS.txt" | ForEach-Object {
    if ($_ -notmatch '^([a-fA-F0-9]{64})  ((?:bin|source)/[a-zA-Z0-9._-]+)$') { throw 'Invalid checksum manifest.' }
    $expected = $Matches[1]
    $file = Join-Path $media $Matches[2]
    if ((Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ne $expected) { throw "Checksum mismatch: $file" }
}
foreach ($required in 'bin/ffmpeg.exe','bin/ffprobe.exe','source/ffmpeg.tar.gz','source/x264.tar.gz','source/build-ffmpeg-win64.sh') {
    if (!(Test-Path -LiteralPath (Join-Path $media $required))) { throw "Incomplete artifact: $required" }
}

Get-ChildItem -LiteralPath $portable -Force | Where-Object {
    $_.Name -notin 'data','.env','__pycache__','.tools','third-party','trial-client.json'
} | Copy-Item -Destination $program -Recurse
$tools = New-Item -ItemType Directory -Path "$program/.tools"
foreach ($dir in 'lyrics-asr','speech-embedding') {
    Copy-Item -LiteralPath "$portable/.tools/$dir" -Destination $tools.FullName -Recurse
}
Copy-Item -LiteralPath "$media/bin/ffmpeg.exe","$media/bin/ffprobe.exe" -Destination $tools.FullName
$thirdParty = New-Item -ItemType Directory -Path "$program/third-party"
Copy-Item -LiteralPath $media -Destination "$($thirdParty.FullName)/ffmpeg" -Recurse

foreach ($name in 'api_config.py','validate.py','index.py','installer.cs','build_installer.py') {
    Copy-Item -LiteralPath (Join-Path $root $name) -Destination $program -Force
}
'{"endpoint":"https://videofinder.lanwenxuan11.workers.dev/embed"}' |
    Set-Content -LiteralPath "$program/trial-client.json" -Encoding ascii
@(
    '双击安装程序完成安装，再打开 VideoFinder。'
    '本地字幕、台词和歌词功能需要先完成相应分析。'
    '公开画面分析与搜索默认关闭，如需体验请联系发布者临时开通额度。'
    'FFmpeg源码、x264源码、许可证和构建脚本位于third-party/ffmpeg目录。'
) | Set-Content -LiteralPath "$program/试用说明.md" -Encoding utf8

$demo = Join-Path $stage 'smoke.mp4'
& "$program/.tools/ffmpeg.exe" -v error -f lavfi -i 'color=c=blue:s=320x240:d=1' -c:v libx264 $demo
if ($LASTEXITCODE) { throw 'FFmpeg H.264 smoke test failed.' }
& "$program/.tools/ffprobe.exe" -v error -show_entries stream=width,height -of csv=p=0 $demo
if ($LASTEXITCODE) { throw 'FFprobe smoke test failed.' }
& "$program/.tools/ffmpeg.exe" -v error -i $demo -frames:v 1 "$stage/smoke.jpg"
if ($LASTEXITCODE) { throw 'FFmpeg JPEG smoke test failed.' }
$stub = Join-Path $stage 'Setup.exe'
Push-Location $root
try {
    & "$env:WINDIR/Microsoft.NET/Framework64/v4.0.30319/csc.exe" /nologo /target:winexe /reference:System.Windows.Forms.dll "/out:$stub" installer.cs
} finally { Pop-Location }
if ($LASTEXITCODE) { throw 'Installer stub compilation failed.' }
$payload = Join-Path $stage 'payload.zip'
tar.exe -a -cf $payload --exclude '__pycache__' -C $stage VideoFinder
if ($LASTEXITCODE) { throw 'Payload packaging failed.' }
& "$root/.venv/Scripts/python.exe" "$root/build_installer.py" $stub $payload $Output
if ($LASTEXITCODE) { throw 'Installer packaging failed.' }
Get-FileHash -LiteralPath $Output -Algorithm SHA256
