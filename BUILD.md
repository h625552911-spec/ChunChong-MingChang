# 构建 Windows x64 首装包

组包使用 Python 3.11 标准库，可离线完成。请使用可信的 [v1.0.1 源码](https://github.com/h625552911-spec/ChunChong-MingChang/tree/v1.0.1) 和同版本 [Windows x64 发行包](https://github.com/h625552911-spec/ChunChong-MingChang/releases/tag/v1.0.1) 内的 `python-base` 目录。无需先运行首装器。

## 在 PowerShell 中构建

在源码根目录打开 PowerShell。示例将已解压的 `ChunChong` 文件夹放在此处。也可以把 `$base` 改为其他位置的 `python-base` 目录。

```powershell
$base = (Resolve-Path -LiteralPath '.\ChunChong\python-base').Path
$python = Join-Path -Path $base -ChildPath 'python.exe'
& $python -I -B -X utf8 .\packaging\build_release.py `
    --python-base $base `
    --output .\ChunChong-MingChang-1.0.1-Windows-x64.zip
```

目标目录须已存在，输出文件名须未被占用。脚本回读 ZIP 并核对每个文件，通过后才保存成品，在终端打印 SHA-256 和文件名。再次构建时请换一个输出文件名。相同输入字节和相同解释器、压缩库版本下，文件顺序、时间戳和属性固定，可直接比较两次输出的 SHA-256。

如已安装 Node.js 20 或更高版本，可在源码根目录运行 `node app/tests/test_web_import.cjs`，检查文件选择、拖放和上传中断后的重试行为。此测试为可选项，构建首装包无需 Node.js。

## 包内内容

- [构建脚本](packaging/build_release.py) 按固定清单收录应用、界面、图标与说明、第三方许可和首装组件。源码根目录由脚本位置确定。新增运行时文件时请同步维护 `FILES` 或 `RELOCATE`。
- [Python 文件锁](packaging/python-base.lock.json) 指定 671 份文件及各自的 SHA-256。脚本复用其中的原生启动程序，为四个环境分别建立 `Scripts`，并放入对齐后端及 GPU 加载文件。
- [首装入口](packaging/first_run.py) 的 `batch_files()` 生成启动、停止、自检和修复四份批处理。ZIP64 压缩包的顶层目录为 `ChunChong/`。
- 包内不含个人曲库、设置、安装完成标记、模型权重或已安装的推理环境。首次运行 `启动.bat` 时，启动器会联网补齐运行库、FFmpeg 和[模型](MODELS.md)。
