# Video Finder · 本地 Web 版

双击 start.bat。它检查 Python 3.13 及以上和项目虚拟环境，按需安装 Web 依赖，启动 FastAPI，并打开 http://localhost:8765/。服务仅监听 127.0.0.1，关闭启动窗口即停止。现有桌面界面源码保留，当前使用浏览器入口。

如果当前项目里的三视频测试库存在，首页自动使用它。其他情况下使用 %LOCALAPPDATA%\VideoFinder\index.sqlite3。也可以在启动前将 VIDEOFINDER_DB 设置成已有索引库的完整路径。页面启动时仅加载已有索引，分析需要在网页中明确同意。已分析且原始文件内容未变的资源走增量索引逻辑。

中文搜索与抽帧分析优先读取项目根目录的 .env。首次使用可将 .env.example 复制为 .env，在 DASHSCOPE_API_KEY= 后填入华北 2（北京）的阿里云百炼按量计费 API Key，然后重新启动 start.bat。后续启动会自动读取。若 .env 未定义该项，Web 服务兼容已有同名环境变量。.env 已被 Git 忽略；网页只显示配置状态。启动时检查本地格式，首次成功搜索后才标记百炼已连接。

- 「添加视频目录」会打开 Windows 原生选择对话框，只扫描选中的目录，可重复添加。
- 「分析任务」显示每条视频的真实进度、失败原因和本轮请求数，以及开始、暂停和继续按钮。
- 点击搜索结果在匹配时间点播放。播放器进度条可跳到原视频的其他时间。HEVC 等素材使用实时兼容预览，FFmpeg 从原视频按需读取并通过本机连接输出，不生成整段本地副本。
- 「导出片段」以原视频秒数指定范围，并在 Windows 对话框里选择新的 MP4 保存位置。输出文件已存在时需换名称。导出只生成选定片段。

[本轮验收记录](docs/web_acceptance.md) · [浏览器实机截图](docs/web-home.jpg)

# Video Finder · Phase 1 技术验证

验证脚本使用 Python 3.13 标准库和 FFmpeg / FFprobe。Windows PowerShell 中运行以下命令，路径请换成你主动选择的测试目录或视频。

~~~powershell
python -m venv .venv
.\.venv\Scripts\python.exe -X utf8 validate.py scan 'F:\测试视频'
.\.venv\Scripts\python.exe -X utf8 validate.py local 'F:\测试视频\样片.mp4' --interval 3 --frames 3
~~~

脚本优先读取项目 .tools 目录中的两个 exe，也支持 PATH 中的版本。可从 [FFmpeg 官方下载页](https://ffmpeg.org/download.html#build-windows) 跳转到 Windows 构建，解压并将 ffmpeg.exe 和 ffprobe.exe 放入 .tools。无需修改系统 PATH。

## 云端验证和隐私

选用阿里云百炼华北 2（北京）。在百炼控制台开通模型服务后，选择北京地域，进入「管理 → API Key」，在获准调用目标模型的业务空间下创建按量计费 API Key。[官方申请步骤](https://help.aliyun.com/zh/model-studio/get-api-key)

连接测试会发送固定中文文本。实际画面验证会发送 JPEG 采样帧和查询文本，供百炼生成语义向量。视频路径、完整视频及本地索引均不属于请求内容。百炼说明会按法规要求存储调用产生的数据，公开 FAQ 未给出可承诺的统一 API 保留期限。[百炼数据说明](https://help.aliyun.com/zh/model-studio/faq-about-alibaba-cloud-model-studio)

如同意处理，请仅选择你有权发送的测试内容，并在自己的 PowerShell 中运行。省略 --consent 即拒绝上传画面，仍可使用 scan 和 local。请勿把密钥发到聊天中。

~~~powershell
$env:DASHSCOPE_API_KEY = Read-Host '输入北京地域百炼 API Key' -MaskInput
try {
    .\.venv\Scripts\python.exe -X utf8 validate.py connection
    if ($LASTEXITCODE -eq 0) {
        .\.venv\Scripts\python.exe -X utf8 validate.py cloud 'F:\测试视频\样片一.mp4' 'F:\测试视频\样片二.mp4' --query '红色灯光下的舞台表演' --interval 3 --frames 2 --consent
    }
} finally {
    Remove-Item Env:DASHSCOPE_API_KEY -ErrorAction SilentlyContinue
}
~~~

MaskInput 需要 PowerShell 7。验证脚本每次最多请求 12 张图和 1 条查询，无自动重试。上例连通测试加检索预计约 ¥0.00741，按每张 1000 图像 Token 和 50 文本 Token 估算，实际费用以控制台账单为准。

[环境报告](docs/environment_report.md) · [架构](docs/architecture.md) · [模型评估](docs/ai_model_evaluation.md) · [成本](docs/cost_analysis.md) · [测试记录](docs/performance_test.md) · [开发日志](docs/development_log.md)


## 持久化索引 CLI

从项目目录运行。数据库默认保存在 %LOCALAPPDATA%\VideoFinder\index.sqlite3；可在子命令前加 --db 路径选择独立数据库。scan 只处理显式给出的目录。它以流式 SHA-256 判断视频内容是否变化，文件较大时扫描耗时取决于磁盘读取速度。能获取 Windows 卷 GUID 时，用卷 GUID 和卷内目录身份匹配；换盘符后对同一目录执行 scan。无法获取 GUID 时按目录路径识别。

~~~powershell
.\.venv\Scripts\python.exe -X utf8 index.py scan 'F:\测试视频'
.\.venv\Scripts\python.exe -X utf8 index.py list
~~~

阅读前面的云端处理说明，并在当前 PowerShell 配置北京地域 DASHSCOPE_API_KEY 后，使用 --consent 明确允许发送采样帧。以下命令最多提交 12 张图片，额度用完会保存进度。搜索会向百炼发送输入的查询文本。

~~~powershell
.\.venv\Scripts\python.exe -X utf8 index.py analyze --consent --max-images 12
.\.venv\Scripts\python.exe -X utf8 index.py search '手机界面上有荧光绿色按钮和座位示意图'
~~~

在第二个 PowerShell 窗口运行 pause 可让分析进程在帧边界暂停。等待当前进程退出后，使用 resume 继续。分析进程运行期间可从另一个窗口搜索已发布的索引，两窗口各自需要配置凭据。重连外接盘后先 scan，再 analyze 或 resume。失败重试需加 --retry-failed。

~~~powershell
.\.venv\Scripts\python.exe -X utf8 index.py pause
.\.venv\Scripts\python.exe -X utf8 index.py resume --consent --max-images 12 --retry-failed
~~~

每帧的向量和进度即时提交，同一视频完整分析并通过原文件哈希复核后才发布。源视频发生变化时，旧索引可继续搜索，结果带 stale 标记；新索引发布后清理旧帧。搜索每条视频保留一帧，最多返回 10 条。默认分数阈值 0.25 是可调的初始值，尚需准确率测试校准，可用 --min-score 调整。

API 用量、网络耗时和按标价折算的估算金额以 JSON 输出；实际费用以百炼账单为准。索引事件提供单视频完成耗时；分析和搜索汇总报告 Python 进程峰值工作集，FFmpeg 子进程的内存需要单独测量。索引记录供应商模型别名和本地兼容版本，供应商 API 当前未返回可锁定的快照版本。

如素材分散或目录含有其他私人视频，请使用 scan-files 显式传入文件路径。此入口不递归枚举目录，不会把同目录中已登记但本次未选中的视频标记为缺失。测试时使用新的 --db，确保 analyze 的任务队列中只有本次选中的文件。scan-files 默认抽帧间隔为 15 秒；scan 的默认值仍为 3 秒。

## Windows 桌面画面搜索

在已设置 DASHSCOPE_API_KEY 的 PowerShell 窗口中启动。此界面使用 Windows 自带的 WinForms，复用 index.py 和现有 FFmpeg，无需安装 Tk 或改动已有 SQLite 索引。

~~~powershell
powershell.exe -NoProfile -STA -ExecutionPolicy Bypass -File .\desktop.ps1
~~~

默认打开 %LOCALAPPDATA%\VideoFinder\index.sqlite3。已有独立索引时，用 -Database 指向该文件，启动后可直接搜索已发布的向量。例如：

~~~powershell
powershell.exe -NoProfile -STA -ExecutionPolicy Bypass -File .\desktop.ps1 -Database '.tools\desktop-three-f6ba8265943b41eea158fc509b52d17b.sqlite3'
~~~

首次导入时选择视频文件夹，然后点击「分析 / 继续」。确认百炼处理说明后才发送采样帧。图片数量上限可在窗口内调整，达到上限时保存进度。搜索框提交中文画面描述后，结果显示原视频名称、匹配时间、相似度和本地生成的缩略图。点击名称或「打开视频」会使用系统默认播放器；匹配时间显示在结果表中。搜索仅调用一次文本向量接口。


## Windows USB 与原盘索引

双击 start.bat 或打开正在运行的本地 Web 页面，点击「连接存储卷」。列表来自 Windows 本地卷信息，显示卷标、盘符、总线、容量、可用空间和卷 GUID。USB 移动硬盘即使被 Windows 标为固定卷，也会出现在本地卷列表中；总线类型能读到 USB 时会优先显示。没有可读文件系统或盘符的卷不会显示在列表中。

在对应磁盘旁点击「选择文件夹」，在 Windows 对话框中确认该盘内的具体子目录。VideoFinder 只扫描所选目录及其子目录。可在同一窗口调整抽帧间隔，默认 15 秒。间隔用于新增、内容变化或模型版本变化的任务，已完成且内容相同的旧索引继续使用原间隔。扫描使用流式 SHA-256；FFprobe 和 FFmpeg 直接读取原盘。云端分析仍需另行同意。命令行可运行 index.py volumes，仅查询卷信息。

卷身份使用 GUID 加卷内目录。重连原盘后列表会显示已连接，换盘符后用当前盘符定位历史结果和分析任务。点击「复扫目录」重新检查新增及修改项。原盘离线时会停止该盘的抽帧，并保留已提交帧向量及已发布索引。离线历史结果仍可参与匹配，缩略图和播放需原盘在线。无法读取 GUID 的目录按现有路径识别，不能可靠跟踪盘符变化。

[USB 本轮实测](docs/storage_acceptance.md)



## 本地字幕 OCR

启动网页后，在左侧点击「字幕搜索」。展开「建立字幕索引」，选择视频后开始识别。识别使用 Windows 已安装的简体中文（zh-Hans-CN）OCR，每 2 秒从原视频读取一次画面底部 45%，不上传帧。可暂停并再次选择同一批视频继续。字幕任务及识别文本保存在独立的 SQLite 表中。

查询支持完整和部分字幕。结果优先显示完全匹配，点击结果从首次识别的采样时间播放。时间范围指首次和最后一次识别到该字幕的采样时间。两次采样之间的短字幕可能漏检，舞台背景等画面文字也可能误识别。单帧不足四字的候选需要连续采样确认后才出现在结果中。

## 本地台词搜索

选择目录后点「台词分析」，或在「分析管理 → 建立台词索引」中选择目录继续。完成后在首页切换到「台词搜索」，输入记得的一句原话或相近的意思。精确包含查询的片段优先，其他结果按中文语义相似度排序。点击结果从台词片段的起点播放。

语音从原视频音轨读取，由本机 Whisper 转写，台词与 BGE 向量存储在独立 SQLite 表中。每 60 秒提交一次任务断点；暂停会等待当前段完成。音频临时文件随任务清理。语音和台词检索均不需要百炼 Key。「全部分析」会依次做画面、字幕和台词分析，发送画面前仍需确认。

依赖见 requirements-speech.txt。台词分析需要 .tools/lyrics-asr 下的 whisper-cli.exe、同版本 DLL 和 model.bin（Whisper large-v3-turbo-q5_0），以及 .tools/speech-embedding 下的 model.onnx（Xenova BGE-small-zh-v1.5 量化版）和 tokenizer.json。模型文件不进项目索引。

## 素材库

在左侧「素材库」中创建并命名新库，然后切换到该库，再添加文件夹。当前库决定目录列表、视频卡片以及画面、字幕和台词搜索的范围。升级前已导入的目录会进入「默认素材库」。同一个原始目录可加入多个库，识别索引可以复用，原视频留在原位置。

## 歌词近音搜索

在当前素材库完成「台词分析」后，在首页切换「歌词搜索」，输入 4～80 个汉字。系统在本机将语音转写和查询转换为拼音，允许近音及少量漏字，从相邻片段中对齐歌词。结果按发音相似度排列，每个视频保留最佳片段，点击可跳转播放。发音分数用于排序，不能当作命中概率。无需使用百炼或重新分析已保存的语音索引。

## Windows桌面试用版

在项目目录双击 `VideoFinder.exe`。启动器使用现有的 `.venv`，等待本地服务启动后，通过本机的Edge或Chrome打开独立应用窗口。找不到支持的浏览器时，会尝试打开默认浏览器。启动地址以控制台为准。

该试用版依赖原项目目录中的Python环境、模型、FFmpeg和项目数据，适合在当前电脑试用。SQLite和本地配置仍由原后端读取。关闭应用窗口后，分析可在后台继续。完全退出前先暂停任务并等待进度保存，再在控制台按Ctrl+C。

修改源码后可直接重启试用。修改启动器源码后，在项目目录运行以下PowerShell命令重新生成启动器。

```powershell
& 'C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe' /nologo /target:exe /out:VideoFinder.exe desktop_launcher.cs
```
