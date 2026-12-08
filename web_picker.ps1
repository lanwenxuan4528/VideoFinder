param(
    [ValidateSet('Folder','Save')][string]$Mode,
    [string]$InitialDirectory
)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$owner = [Windows.Forms.Form]::new()
$owner.TopMost = $true
$owner.ShowInTaskbar = $false
$owner.Opacity = 0
$owner.Size = [Drawing.Size]::new(1,1)
try {
    $owner.Show()
    if ($Mode -eq 'Folder') {
        $dialog = [Windows.Forms.FolderBrowserDialog]::new()
        $dialog.Description = '选择要添加到 Video Finder 的视频文件夹'
        $dialog.ShowNewFolderButton = $false
        if ($InitialDirectory) { $dialog.SelectedPath = $InitialDirectory }
    } else {
        $dialog = [Windows.Forms.SaveFileDialog]::new()
        $dialog.Title = '保存 Video Finder 视频片段'
        $dialog.Filter = 'MP4 视频 (*.mp4)|*.mp4'
        $dialog.DefaultExt = 'mp4'
        $dialog.FileName = 'VideoFinder-clip.mp4'
        $dialog.AddExtension = $true
        $dialog.OverwritePrompt = $true
    }
    try {
        if ($dialog.ShowDialog($owner) -eq 'OK') {
            if ($Mode -eq 'Folder') { [Console]::WriteLine($dialog.SelectedPath) }
            else { [Console]::WriteLine($dialog.FileName) }
        }
    } finally { $dialog.Dispose() }
} finally { $owner.Dispose() }
