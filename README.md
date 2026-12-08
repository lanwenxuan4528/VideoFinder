![VideoFinder 页面截图](portfolio/screenshot.png)

# VideoFinder

面向 Windows 的本地视频检索工具。用中文描述画面，或输入记得的字幕、台词和歌词，即可在当前素材库中查找视频并定位到对应时间。

## 产品案例与试用

- [VideoFinder 产品案例 PDF](portfolio/VideoFinder产品案例.pdf)
- [下载 Windows x64 试用包（v0.1.0）](https://github.com/lanwenxuan4528/VideoFinder/releases/tag/v0.1.0)。完整解压后双击 `VideoFinder.exe`，选择本地视频目录开始试用。画面分析与搜索需要配置你自己的北京地域百炼 Key。字幕、台词和歌词功能在本机运行。

## 项目文档

1. [产品需求文档](portfolio/产品需求文档.docx)
2. [竞品分析 2.0](portfolio/竞品分析2.0.docx)
3. [用户需求分析](portfolio/用户需求分析.docx)

## 源码与开发

项目由本地 Web 界面、FastAPI 后端和 SQLite 索引组成。FFmpeg 直接读取磁盘或 U 盘中的原始视频。画面分析经授权后发送采样帧到百炼。字幕使用本地 OCR，台词使用本地语音识别和语义匹配，歌词复用台词索引做拼音近似匹配。

[查看开发与运行说明](DEVELOPMENT.md)
