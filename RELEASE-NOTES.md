# 春虫鸣唱 1.0.1

- **修复 MP4 导入。** 程序提取第一条音轨，不播放画面。已实测可导入含 24 位、48 kHz FLAC 音轨的 MP4。
- **统一支持的格式。** 用文件选择器打开或直接拖入文件，两种方式支持的格式相同。
- **上传中断后可直接重试。** 播放器会提示上传中断，不再误报服务未启动。原弹窗保留文件和已填选项，连接恢复后即可重试。

**[下载 Windows x64 首装包](https://github.com/h625552911-spec/ChunChong-MingChang/releases/download/v1.0.1/ChunChong-MingChang-1.0.1-Windows-x64.zip)** · [SHA256SUMS.txt](https://github.com/h625552911-spec/ChunChong-MingChang/releases/download/v1.0.1/SHA256SUMS.txt) · [完整使用说明](https://github.com/h625552911-spec/ChunChong-MingChang/blob/v1.0.1/README.md)

## 从 1.0.0 升级

1. 右键托盘图标，选择「停止服务并退出」。等任务收尾、程序退出后，完整备份原来的 `ChunChong` 文件夹。
2. 解压上方的 1.0.1 首装包，把包内的 `ChunChong` 与原来的同名文件夹合并，覆盖同名文件。保留原有的 `library` 曲库和 `models` 模型目录，避免套成两层 `ChunChong`。
3. 在原目录双击 `启动.bat`。启动器会核验并复用已有组件和模型，缺失或校验失败的文件需要联网补齐。

## 首次安装

1. 使用 **Windows x64** 和支持 x86-64-v3 指令集的处理器。分离需要兼容 CUDA 12.8 的 NVIDIA 显卡及驱动，歌词对齐模型还需要 BF16 支持。
2. 完整解压 `ChunChong-MingChang-1.0.1-Windows-x64.zip`，双击 `启动.bat`。首次需联网下载模型和推理环境等文件，约 **7 GB**，建议预留 **20 GB** 可用空间。安装完成后可离线使用。
3. 打开本机网页后，跟随「新手引导」设置音频输出。拖入一首歌，选好和声、旋律、歌词和调号，点「开始分离」。完成后点「播放」。

## 开始练唱

- **分开练主唱和和声。** 独立调节伴奏、主唱和和声，在 −6 到 +6 半音间找到舒服的调。
- **按句练习。** 导入 LRC、SRT、VTT 或纯文本，在本机按原唱对齐你提供的歌词。点已同步的句子可跳转，也可手动校时。
- **带走单曲。** 把一个或多个调号导出为单个 HTML，支持 Opus 和 24 位 FLAC。接收者可用兼容浏览器直接离线跟唱，无需安装主程序。单曲仅用系统默认立体声输出。需要指定音频设备或校时，可以把文件导回主程序。

只打开来源可信的 HTML。演唱文件会包含所选调号的全部声部，包括已静音的原唱。分享前请确认有权分享其中的内容。

关闭网页后服务仍在托盘运行。右键选择「停止服务并退出」，等任务收尾后即可备份或迁移完整安装目录。

项目原创代码采用 [MPL-2.0](https://github.com/h625552911-spec/ChunChong-MingChang/blob/v1.0.1/LICENSE)。三款模型从上游获取，首装包和源码均不含模型权重。见[模型下载清单](https://github.com/h625552911-spec/ChunChong-MingChang/blob/v1.0.1/packaging/models.json)、[第三方说明](https://github.com/h625552911-spec/ChunChong-MingChang/blob/v1.0.1/THIRD-PARTY.md)和[品牌说明](https://github.com/h625552911-spec/ChunChong-MingChang/blob/v1.0.1/BRANDING.md)。
