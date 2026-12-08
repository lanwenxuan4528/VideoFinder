param(
    [string] $Database = (Join-Path $env:LOCALAPPDATA 'VideoFinder\index.sqlite3'),
    [switch] $SmokeTest
)
$ErrorActionPreference = 'Stop'
if ([Threading.Thread]::CurrentThread.ApartmentState -ne 'STA') {
    throw '请使用 powershell.exe -STA -File desktop.ps1 启动。'
}
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[Windows.Forms.Application]::EnableVisualStyles()
$root = $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) { throw '请先按 README 创建 Python 虚拟环境。' }
$Database = [IO.Path]::GetFullPath($Database)
$script:jobs = @{}
$script:previews = [Collections.Generic.Queue[object]]::new()
$script:resultGeneration = 0
$script:hasKey = -not [string]::IsNullOrWhiteSpace($env:DASHSCOPE_API_KEY)
$script:refreshTasks = $false

$form = [Windows.Forms.Form]::new()
$form.Text = 'Video Finder'
$form.StartPosition = 'CenterScreen'
$form.ClientSize = [Drawing.Size]::new(1050, 720)
$form.MinimumSize = [Drawing.Size]::new(790, 570)
$form.Font = [Drawing.Font]::new('Microsoft YaHei UI', 10)
$form.BackColor = [Drawing.Color]::FromArgb(246, 247, 250)

$layout = [Windows.Forms.TableLayoutPanel]::new()
$layout.Dock = 'Fill'
$layout.Padding = [Windows.Forms.Padding]::new(18, 14, 18, 14)
$layout.ColumnCount = 1
$layout.RowCount = 9
foreach ($height in 38, 44, 26, 25) {
    [void]$layout.RowStyles.Add([Windows.Forms.RowStyle]::new('Absolute', $height))
}
[void]$layout.RowStyles.Add([Windows.Forms.RowStyle]::new('Percent', 35))
[void]$layout.RowStyles.Add([Windows.Forms.RowStyle]::new('Absolute', 46))
[void]$layout.RowStyles.Add([Windows.Forms.RowStyle]::new('Absolute', 27))
[void]$layout.RowStyles.Add([Windows.Forms.RowStyle]::new('Percent', 65))
[void]$layout.RowStyles.Add([Windows.Forms.RowStyle]::new('Absolute', 30))
$form.Controls.Add($layout)

function New-Label([string] $text) {
    $label = [Windows.Forms.Label]::new()
    $label.Text = $text
    $label.Dock = 'Fill'
    $label.AutoEllipsis = $true
    $label.TextAlign = 'MiddleLeft'
    return $label
}

function New-Button([string] $text, [int] $width) {
    $button = [Windows.Forms.Button]::new()
    $button.Text = $text
    $button.Width = $width
    $button.Height = 32
    $button.Margin = [Windows.Forms.Padding]::new(0, 2, 8, 2)
    return $button
}

function New-Grid {
    $grid = [Windows.Forms.DataGridView]::new()
    $grid.Dock = 'Fill'
    $grid.ReadOnly = $true
    $grid.AllowUserToAddRows = $false
    $grid.AllowUserToDeleteRows = $false
    $grid.AllowUserToResizeRows = $false
    $grid.RowHeadersVisible = $false
    $grid.MultiSelect = $false
    $grid.SelectionMode = 'FullRowSelect'
    $grid.BackgroundColor = [Drawing.Color]::White
    $grid.BorderStyle = 'FixedSingle'
    $grid.AutoSizeColumnsMode = 'Fill'
    return ,$grid
}

$title = New-Label 'Video Finder'
$title.Font = [Drawing.Font]::new($form.Font.FontFamily, 18, [Drawing.FontStyle]::Bold)
$layout.Controls.Add($title, 0, 0)

$actions = [Windows.Forms.FlowLayoutPanel]::new()
$actions.Dock = 'Fill'
$actions.WrapContents = $false
$choose = New-Button '选择视频文件夹' 140
$analyze = New-Button '分析 / 继续' 113
$pause = New-Button '暂停' 72
$limit = [Windows.Forms.NumericUpDown]::new()
$limit.Minimum = 1
$limit.Maximum = 10000
$limit.Value = 28
$limit.Width = 75
$limit.Margin = [Windows.Forms.Padding]::new(4, 7, 0, 0)
$limitLabel = [Windows.Forms.Label]::new()
$limitLabel.Text = '本次图片上限'
$limitLabel.AutoSize = $true
$limitLabel.Margin = [Windows.Forms.Padding]::new(5, 8, 0, 0)
$actions.Controls.AddRange(@($choose, $analyze, $pause, $limitLabel, $limit))
$layout.Controls.Add($actions, 0, 1)
$folderLabel = New-Label ("索引库  " + $Database)
$layout.Controls.Add($folderLabel, 0, 2)
$analysisLabel = New-Label '视频分析'
$layout.Controls.Add($analysisLabel, 0, 3)

$tasks = New-Grid
$tasks.RowTemplate.Height = 30
[void]$tasks.Columns.Add('name', '视频')
[void]$tasks.Columns.Add('progress', '已分析帧')
[void]$tasks.Columns.Add('status', '状态')
[void]$tasks.Columns.Add('error', '失败原因')
$tasks.Columns[0].FillWeight = 150
$tasks.Columns[1].FillWeight = 56
$tasks.Columns[2].FillWeight = 54
$tasks.Columns[3].FillWeight = 140
$layout.Controls.Add($tasks, 0, 4)
$script:taskRows = @{}

$searchBar = [Windows.Forms.TableLayoutPanel]::new()
$searchBar.Dock = 'Fill'
$searchBar.ColumnCount = 2
$searchBar.Padding = [Windows.Forms.Padding]::new(0, 7, 0, 0)
[void]$searchBar.ColumnStyles.Add([Windows.Forms.ColumnStyle]::new('Percent', 100))
[void]$searchBar.ColumnStyles.Add([Windows.Forms.ColumnStyle]::new('Absolute', 92))
$inputBox = [Windows.Forms.TextBox]::new()
$inputBox.Dock = 'Fill'
$inputBox.MaxLength = 500
$inputBox.AccessibleName = '中文画面描述'
$searchButton = New-Button '搜索' 88
$searchBar.Controls.Add($inputBox, 0, 0)
$searchBar.Controls.Add($searchButton, 1, 0)
$layout.Controls.Add($searchBar, 0, 5)
$resultLabel = New-Label '输入中文画面描述，例如：舞台上歌手正在唱歌。'
$layout.Controls.Add($resultLabel, 0, 6)

$results = New-Grid
$results.RowTemplate.Height = 82
$imageColumn = [Windows.Forms.DataGridViewImageColumn]::new()
$imageColumn.Name = 'image'
$imageColumn.HeaderText = '缩略图'
$imageColumn.ImageLayout = 'Zoom'
$imageColumn.DefaultCellStyle.NullValue = $null
$imageColumn.FillWeight = 92
[void]$results.Columns.Add($imageColumn)
[void]$results.Columns.Add('name', '匹配视频')
[void]$results.Columns.Add('time', '时间点')
[void]$results.Columns.Add('score', '相似度')
[void]$results.Columns.Add('availability', '原视频')
$open = [Windows.Forms.DataGridViewButtonColumn]::new()
$open.HeaderText = ''
$open.Text = '打开视频'
$open.UseColumnTextForButtonValue = $true
$open.FillWeight = 67
[void]$results.Columns.Add($open)
$results.Columns[1].FillWeight = 175
$results.Columns[2].FillWeight = 65
$results.Columns[3].FillWeight = 65
$results.Columns[4].FillWeight = 60
$layout.Controls.Add($results, 0, 7)
$status = New-Label $(if ($script:hasKey) { '就绪' } else { '当前 PowerShell 未设置 DASHSCOPE_API_KEY；可以扫描并查看已有索引。' })
$layout.Controls.Add($status, 0, 8)

function Quote-Argument([string] $value) {
    return '"' + ($value -replace '(\\*)"', '$1$1\"' -replace '(\\+)$', '$1$1') + '"'
}

function Start-JobProcess([string] $kind, [string[]] $parameters, $context = $null) {
    $info = [Diagnostics.ProcessStartInfo]::new()
    $info.FileName = $python
    $info.WorkingDirectory = $root
    $info.Arguments = (($parameters | ForEach-Object { Quote-Argument $_ }) -join ' ')
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    $info.StandardOutputEncoding = [Text.Encoding]::UTF8
    $info.StandardErrorEncoding = [Text.Encoding]::UTF8
    $process = [Diagnostics.Process]::Start($info)
    $script:jobs[$kind] = @{
        Process = $process
        Line = $process.StandardOutput.ReadLineAsync()
        Errors = $process.StandardError.ReadToEndAsync()
        Context = $context
        EntryCount = 0
    }
}

function Start-Index([string] $kind, [string[]] $parameters) {
    Start-JobProcess $kind (@('-X', 'utf8', 'index.py', '--db', $Database) + $parameters)
}

function Refresh-Tasks {
    if ($script:jobs.ContainsKey('list')) {
        $script:refreshTasks = $true
    } elseif (Test-Path -LiteralPath $Database) {
        Start-Index 'list' @('list')
    }
}

function Set-TaskRow($entry) {
    $id = [string]$entry.id
    if (-not $script:taskRows.ContainsKey($id)) {
        $script:taskRows[$id] = $tasks.Rows[$tasks.Rows.Add()]
    }
    $row = $script:taskRows[$id]
    $localized = @{
        pending='待分析'; running='分析中'; paused='已暂停'; offline='设备不可用'
        complete='已完成'; failed='失败'; superseded='已替换'
    }
    $state = if ($entry.status) { $localized[[string]$entry.status] } else { '待分析' }
    $row.Cells[0].Value = $entry.name
    $row.Cells[1].Value = '{0} / {1}' -f $entry.completed, $entry.total
    $row.Cells[2].Value = $state
    $problem = if ($entry.scan_error) { $entry.scan_error } else { $entry.error }
    $row.Cells[3].Value = $problem
    $row.Cells[3].ToolTipText = $problem
    $row.Cells[0].ToolTipText = $entry.path
    $row.Tag = $entry
}

function Show-Results($data) {
    foreach ($row in $results.Rows) {
        if ($row.Cells[0].Value -is [Drawing.Image]) { $row.Cells[0].Value.Dispose() }
    }
    $results.Rows.Clear()
    $script:previews.Clear()
    $script:resultGeneration++
    foreach ($hit in $data.results) {
        $rowIndex = $results.Rows.Add()
        $row = $results.Rows[$rowIndex]
        $time = [TimeSpan]::FromSeconds([Math]::Max(0, [double]$hit.timestamp))
        $row.Cells[1].Value = $hit.name
        $row.Cells[1].ToolTipText = $hit.path
        $row.Cells[2].Value = '{0:00}:{1:00}:{2:00}.{3:000}' -f [Math]::Floor($time.TotalHours), $time.Minutes, $time.Seconds, $time.Milliseconds
        $row.Cells[3].Value = '{0:F4}' -f [double]$hit.cosine_similarity
        $row.Cells[4].Value = if ($hit.available -eq $false) { '不可用' } elseif ($hit.stale) { '旧索引' } else { '可打开' }
        $row.Tag = $hit
        if ($hit.available -eq $true -and -not $hit.stale) {
            $script:previews.Enqueue(@{Row=$row; Hit=$hit; Generation=$script:resultGeneration})
        }
    }
    $resultLabel.Text = if ($results.Rows.Count) {
        '{0} 条匹配结果 · {1:F3} 秒 · 点击视频名称打开原文件' -f $results.Rows.Count, $data.search_seconds
    } else { [string]$data.message }
}

function Accept-Output([string] $kind, $job, [string] $line) {
    if (-not $line) { return }
    $data = ConvertFrom-Json -InputObject $line -ErrorAction Stop
    if ($kind -eq 'list') {
        $job.EntryCount++
        Set-TaskRow $data
    } elseif ($kind -eq 'search') {
        if ($data.PSObject.Properties['results']) { Show-Results $data }
        elseif ($data.event -eq 'query_embedding_started') { $resultLabel.Text = '正在生成查询向量…' }
        elseif ($data.event -eq 'query_embedding_ready') { $resultLabel.Text = '正在比较已有索引…' }
    } elseif ($kind -eq 'preview') {
        if ($job.Context.Generation -eq $script:resultGeneration) {
            $stream = [IO.MemoryStream]::new([Convert]::FromBase64String($data.jpeg))
            try {
                $source = [Drawing.Image]::FromStream($stream)
                try { $job.Context.Row.Cells[0].Value = [Drawing.Bitmap]::new($source) }
                finally { $source.Dispose() }
            } finally { $stream.Dispose() }
        }
    } elseif ($kind -eq 'scan') {
        if ($data.event -eq 'scan') {
            $analysisLabel.Text = '扫描完成 · 新增 {0} · 更新 {1} · 待分析 {2} · 错误 {3}' -f $data.new, $data.modified, $data.queued, $data.errors
        } elseif ($data.event -eq 'scan_error') {
            $status.Text = '{0} · {1}' -f $data.file, $data.error
        }
    } elseif ($kind -eq 'analyze') {
        $taskRow = $script:taskRows[[string]$data.video_id]
        if ($data.event -eq 'progress') {
            $analysisLabel.Text = '分析中 · 当前任务已处理 {0} / {1} 帧' -f $data.completed, $data.total
            if ($taskRow) {
                $taskRow.Cells[1].Value = '{0} / {1}' -f $data.completed, $data.total
                $taskRow.Cells[2].Value = '分析中'
                $taskRow.Cells[3].Value = $null
            }
        } elseif ($data.event -in 'indexed','failed','offline') {
            Refresh-Tasks
        } elseif ($data.event -eq 'analysis_stopped') {
            $analysisLabel.Text = '本轮分析停止 · 图片请求 {0} · 错误 {1}' -f $data.image_requests, $data.errors
        }
    }
}

function Update-Buttons {
    $busy = $script:jobs.ContainsKey('scan') -or $script:jobs.ContainsKey('analyze')
    $choose.Enabled = -not $busy
    $analyze.Enabled = $script:hasKey -and (-not $busy) -and $tasks.Rows.Count -gt 0
    $pause.Enabled = $script:jobs.ContainsKey('analyze') -and (-not $script:jobs.ContainsKey('pause'))
    $searchButton.Enabled = $script:hasKey -and (-not $script:jobs.ContainsKey('search'))
}

$clock = [Windows.Forms.Timer]::new()
$clock.Interval = 90
$clock.Add_Tick({
    foreach ($kind in @($script:jobs.Keys)) {
        $job = $script:jobs[$kind]
        try {
            for ($i=0; $i -lt 32 -and $job.Line -and $job.Line.IsCompleted; $i++) {
                $line = $job.Line.GetAwaiter().GetResult()
                $job.Line = if ($null -ne $line) { $job.Process.StandardOutput.ReadLineAsync() } else { $null }
                if ($null -ne $line) { Accept-Output $kind $job $line }
            }
            if ($null -eq $job.Line -and $job.Process.HasExited -and $job.Errors.IsCompleted) {
                $exitCode = $job.Process.ExitCode
                $errorText = $job.Errors.GetAwaiter().GetResult().Trim()
                [void]$script:jobs.Remove($kind)
                $job.Process.Dispose()
                if ($exitCode -ne 0) {
                    if (-not $errorText) { $errorText = "操作未完成，退出代码 $exitCode。" }
                    if ($kind -eq 'search') { $resultLabel.Text = $errorText }
                    elseif ($kind -eq 'preview') {
                        if ($job.Context.Generation -eq $script:resultGeneration) {
                            $job.Context.Row.Cells[0].ToolTipText = '缩略图暂不可用。'
                        }
                    } else { $status.Text = $errorText }
                }
                if ($kind -in 'scan','analyze','pause' -or ($kind -eq 'list' -and $script:refreshTasks)) {
                    $script:refreshTasks = $false
                    Refresh-Tasks
                }
            }
        } catch {
            $status.Text = "处理任务输出失败：$($_.Exception.Message)"
        }
    }
    if (-not $script:jobs.ContainsKey('preview') -and $script:previews.Count) {
        $preview = $script:previews.Dequeue()
        $seconds = ([double]$preview.Hit.timestamp).ToString('R', [Globalization.CultureInfo]::InvariantCulture)
        try { Start-JobProcess 'preview' @('-X','utf8','desktop_media.py',$preview.Hit.path,$seconds) $preview }
        catch { $preview.Row.Cells[0].ToolTipText = '缩略图暂不可用。' }
    }
    Update-Buttons
})

$choose.Add_Click({
    $dialog = [Windows.Forms.FolderBrowserDialog]::new()
    $dialog.Description = '选择需要扫描的视频文件夹'
    $dialog.ShowNewFolderButton = $false
    try {
        if ($dialog.ShowDialog($form) -eq 'OK') {
            $folderLabel.Text = '视频文件夹  ' + $dialog.SelectedPath
            $analysisLabel.Text = '正在读取视频文件夹…'
            Start-Index 'scan' @('scan', $dialog.SelectedPath)
            Update-Buttons
        }
    } catch { $status.Text = $_.Exception.Message }
    finally { $dialog.Dispose() }
})

$analyze.Add_Click({
    $text = "允许将最多 $($limit.Value) 张视频采样帧发送给阿里云百炼，用于生成画面向量？完整视频保留在原位置。百炼可能按法规要求存储调用数据，并按用量计费。"
    if ([Windows.Forms.MessageBox]::Show($form,$text,'确认云端分析','YesNo','Question','Button2') -eq 'Yes') {
        try {
            $analysisLabel.Text = '正在启动分析…'
            Start-Index 'analyze' @('resume','--consent','--max-images',[string]$limit.Value,'--retry-failed')
            Update-Buttons
        } catch { $status.Text = $_.Exception.Message }
    }
})

$pause.Add_Click({
    try { Start-Index 'pause' @('pause'); $analysisLabel.Text = '将在当前帧处理结束后暂停。'; Update-Buttons }
    catch { $status.Text = $_.Exception.Message }
})

function Invoke-Search {
    if (-not $searchButton.Enabled -or [string]::IsNullOrWhiteSpace($inputBox.Text)) { return }
    if (-not (Test-Path -LiteralPath $Database)) { $resultLabel.Text = '请先选择文件夹并建立索引。'; return }
    try {
        Show-Results @{results=@(); message='正在搜索…'}
        Start-Index 'search' @('search','--',$inputBox.Text.Trim())
        Update-Buttons
    } catch { $resultLabel.Text = $_.Exception.Message }
}
$searchButton.Add_Click({ Invoke-Search })
$inputBox.Add_KeyDown({
    if ($_.KeyCode -eq 'Enter') { $_.SuppressKeyPress = $true; Invoke-Search }
})
$results.Add_CellContentClick({
    if ($_.RowIndex -lt 0 -or $_.ColumnIndex -notin 0,1,5) { return }
    $hit = $results.Rows[$_.RowIndex].Tag
    if (-not $hit -or $hit.available -ne $true -or -not (Test-Path -LiteralPath $hit.path -PathType Leaf)) {
        $status.Text = '原视频当前不可用，请重新连接存储设备并扫描。'
        return
    }
    try { Start-Process -FilePath $hit.path }
    catch { $status.Text = "打开原视频失败：$($_.Exception.Message)" }
})
$form.Add_FormClosing({
    if ($script:jobs.ContainsKey('scan') -or $script:jobs.ContainsKey('analyze')) {
        $_.Cancel = $true
        $status.Text = '请等待扫描结束，或先暂停分析再关闭窗口。'
    }
})

try {
    Refresh-Tasks
    Update-Buttons
    $clock.Start()
    if ($SmokeTest) {
        $deadline = [DateTime]::UtcNow.AddSeconds(15)
        while ($script:jobs.ContainsKey('list') -and [DateTime]::UtcNow -lt $deadline) {
            [Windows.Forms.Application]::DoEvents()
            Start-Sleep -Milliseconds 25
        }
        if ($tasks.Rows.Count -eq 0) { throw '未能从现有数据库加载视频任务。' }
        $sample = $tasks.Rows[0].Tag
        Show-Results @{
            results=@(@{name=$sample.name; path=$sample.path; timestamp=0; available=$true})
            search_seconds=0
        }
        $testRow = $results.Rows[0]
        while (($script:previews.Count -or $script:jobs.ContainsKey('preview')) -and [DateTime]::UtcNow -lt $deadline) {
            [Windows.Forms.Application]::DoEvents()
            Start-Sleep -Milliseconds 25
        }
        if ($testRow.Cells[0].Value -isnot [Drawing.Image] -or
            $testRow.Cells[2].Value -ne '00:00:00.000' -or $testRow.Tag.path -ne $sample.path) {
            throw "结果表验证失败：$($status.Text)"
        }
        Write-Output ('界面验证通过：加载 {0} 条真实视频任务，成功解码一张缩略图。' -f $tasks.Rows.Count)
    } else {
        [void]$form.ShowDialog()
    }
} finally {
    $clock.Stop()
    $clock.Dispose()
    foreach ($job in @($script:jobs.Values)) {
        if (-not $job.Process.HasExited) { $job.Process.Kill() }
        $job.Process.Dispose()
    }
    foreach ($row in $results.Rows) {
        if ($row.Cells[0].Value -is [Drawing.Image]) { $row.Cells[0].Value.Dispose() }
    }
    $form.Dispose()
}
