# 春虫鸣唱 1.0.0

把一首歌调到适合自己的音高，留下和声，跟着旋律和歌词唱。想听原唱提示时按住 `G`，松开就能接着练。

**[下载 Windows x64 首装包](https://github.com/h625552911-spec/ChunChong-MingChang/releases/download/v1.0.0/ChunChong-MingChang-1.0.0-Windows-x64.zip)** · [SHA256SUMS.txt](https://github.com/h625552911-spec/ChunChong-MingChang/releases/download/v1.0.0/SHA256SUMS.txt) · [完整使用说明](https://github.com/h625552911-spec/ChunChong-MingChang/blob/v1.0.0/README.md)

## 开始练唱

1. 首发支持 **Windows x64**。分离需要兼容 CUDA 12.8 的 NVIDIA 显卡及驱动，歌词对齐模型还需要 BF16 支持。
2. 完整解压 `ChunChong-MingChang-1.0.0-Windows-x64.zip`，双击 `启动.bat`。首次需联网下载模型和推理环境等文件，约 **7 GB**，建议预留 **20 GB** 可用空间。安装完成后可离线使用。
3. 打开本机网页后，跟随「新手引导」设置音频输出。拖入一首歌，选好和声、旋律、歌词和调号，点「开始分离」。完成后点「播放」。

## 这版可以做什么

- **分开练主唱和和声。** 独立调节伴奏、主唱和和声，在 −6 到 +6 半音间找到舒服的调。
- **按句练习。** 导入 LRC、SRT、VTT 或纯文本，在本机按原唱对齐你提供的歌词。点已同步的句子可跳转，也可手动校时。
- **带走单曲。** 把一个或多个调号导出为单个 HTML，支持 Opus 和 24 位 FLAC。接收者可用兼容浏览器直接离线跟唱，无需安装主程序。单曲仅用系统默认立体声输出。需要指定音频设备或校时，可以把文件导回主程序。

只打开来源可信的 HTML。演唱文件会包含所选调号的全部声部，包括已静音的原唱。分享前请确认有权分享其中的内容。

关闭网页后服务仍在托盘运行。右键选择「停止服务并退出」，等任务收尾后即可备份或迁移完整安装目录。

项目原创代码采用 [MPL-2.0](https://github.com/h625552911-spec/ChunChong-MingChang/blob/v1.0.0/LICENSE)。三款模型从上游获取，首装包和源码均不含模型权重。见[模型下载清单](https://github.com/h625552911-spec/ChunChong-MingChang/blob/v1.0.0/packaging/models.json)、[第三方说明](https://github.com/h625552911-spec/ChunChong-MingChang/blob/v1.0.0/THIRD-PARTY.md)和[品牌说明](https://github.com/h625552911-spec/ChunChong-MingChang/blob/v1.0.0/BRANDING.md)。
