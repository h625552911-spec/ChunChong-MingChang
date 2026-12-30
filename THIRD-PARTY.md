# 春虫鸣唱 1.0.0 · 第三方组件

本项目的原创源代码采用 [MPL-2.0](LICENSE)。下列第三方代码、模型和运行库保留各自的版权与许可。对应版本的项目源代码见 [v1.0.0](https://github.com/h625552911-spec/ChunChong-MingChang/tree/v1.0.0)，项目名称与标识见[品牌说明](BRANDING.md)。

## 仓库内的第三方源码

| 组件与用途 | 上游和本地文件 | 随附的许可与署名 |
| --- | --- | --- |
| RoFormer 分离网络 | [python-audio-separator 的固定版本](https://github.com/nomadkaraoke/python-audio-separator/tree/f5aa3fd4bcc49a0ce6fa4e4f13e3d5fc469d1859/audio_separator/separator/uvr_lib_v5) 中的 RoFormer 实现和设备辅助代码，位于 [separation/round2/_roformer](separation/round2/_roformer/)。本项目改用了包内相对导入 | [MIT，© 2023 karaokenerds](separation/round2/_roformer/LICENSE)。相关的 [BS-RoFormer 实现](https://github.com/lucidrains/BS-RoFormer)保留 [MIT，© 2023 Phil Wang](third_party/BS-RoFormer-MIT.txt) |
| Qwen 强制对齐后端及韩语词典 | [Qwen3-ASR](https://github.com/QwenLM/Qwen3-ASR) 的 [qwen-asr 0.0.6](https://pypi.org/project/qwen-asr/0.0.6/) 中的 Transformers 后端与 `korean_dict_jieba.dict`，位于 [third_party/qwen_alignment_core](third_party/qwen_alignment_core/) | [Apache-2.0，Alibaba Cloud 与 Qwen 团队](third_party/qwen_alignment_core/LICENSE)。保留原文件中的版权和许可通知 |
| Signalsmith Stretch 1.4.0 | [固定版本](https://github.com/Signalsmith-Audio/signalsmith-stretch/tree/a670068d9aeb64913331d5cc29337b19a457a7df) 的 [signalsmith-stretch.h](dsp/signalsmith/include/signalsmith-stretch.h) | [MIT，© 2022 Geraint Luff / Signalsmith Audio Ltd.](dsp/signalsmith/licenses/stretch-MIT.txt) |
| Signalsmith Linear 0.6.4 | [固定版本](https://github.com/Signalsmith-Audio/linear/tree/de55e6a50ffcf6f8f43f649692d94691c7025151) 的 [fft.h](dsp/signalsmith/include/signalsmith-linear/fft.h) 和 [stft.h](dsp/signalsmith/include/signalsmith-linear/stft.h) | [MIT，© 2025 Signalsmith Audio](dsp/signalsmith/licenses/linear-MIT.txt) |

## 原生变调模块

`dsp/signalsmith/time.dll` 是本项目用 [time.cpp](dsp/signalsmith/time.cpp) 和上述两组头文件编译的 Windows x64 动态库。构建工具为 [LLVM-MinGW 20261215 UCRT x86_64](https://github.com/mstorsjo/llvm-mingw/releases/tag/20261215)。[构建脚本](dsp/signalsmith/rebuild.py)列出了工具链归档、编译器、输入文件和输出 DLL 的校验值。

| 文件 | SHA-256 |
| --- | --- |
| `time.dll` | `76d11630c560c4c56970041fbd1d0bbfc88901465525e29566fd5a1f6c60209f` |
| `llvm-mingw-20261215-ucrt-x86_64.zip` | `3a8a99a53ba23f48e8f9c41214e3170a97aeb1b0b7d9dd2eb4e2c514669a2797` |

分发此 DLL 时请一并保留 [dsp/signalsmith/licenses](dsp/signalsmith/licenses/) 中的两份 Signalsmith MIT 许可、[LLVM 许可和例外](dsp/signalsmith/licenses/LLVM-MinGW.txt)、[MinGW-w64 静态运行库声明](dsp/signalsmith/licenses/COPYING.MinGW-w64-runtime.txt)及 [winpthreads 声明](dsp/signalsmith/licenses/COPYING.winpthreads.txt)。本项目的包装代码适用根目录的 [MPL-2.0](LICENSE)。

## 模型和配置

源码仓库和 Windows 首装包均不包含模型权重。三组模型的下载方法、精确文件名、上游地址和 SHA-256 见[模型说明](MODELS.md)及[机器可读清单](packaging/models.json)。

- **Kim Mel-Band RoFormer** 由 Kimberley Jensen 提供。[模型卡](https://huggingface.co/KimberleyJSN/melbandroformer)标注 MIT，附[许可文本](third_party/Kim-LICENSE.txt)。
- **Mel-Band RoFormer Karaoke 10.1956** 由 aufr33 和 viperx 提供。[权重镜像](https://huggingface.co/nomadkaraoke/public_uvr_models/blob/f47f33a33c05035e6829432e3063c2e37a99263f/mel_band_roformer_karaoke_aufr33_viperx_sdr_10.1956.ckpt)及[公开讨论](https://github.com/Anjok07/ultimatevocalremovergui/issues/2295)未明确授予本项目再分发这些权重的权利。
- **Qwen3-ForcedAligner-0.6B** 由 Qwen 团队提供。[模型卡](https://huggingface.co/Qwen/Qwen3-ForcedAligner-0.6B)标注 [Apache-2.0](licenses/Apache-2.0.txt)。

两个分离器的 YAML 来自 [python-audio-separator 配置发布页](https://github.com/nomadkaraoke/python-audio-separator/releases/tag/model-configs)。推理代码的许可不自动适用于另行取得的权重和配置。重新分发前请分别核对各自的授权条件。

## 运行环境

Windows 首装包配有 [CPython 3.11.5](https://www.python.org/downloads/release/python-3115/)，其许可和第三方声明见安装目录的 `python-base/LICENSE.txt`。[Python 运行库清单](packaging/python-base.lock.json)记录了随包文件的校验值。[依赖下载清单](packaging/runtime-lock.json)列出了各环境所用 wheel 的版本、来源和 SHA-256。安装后的第三方包许可、版权声明与元数据位于相应环境 `Lib/site-packages` 下的包目录和 `.dist-info` 目录。

| 用途 | 主要组件和上游 |
| --- | --- |
| 音频播放与文件读写 | [python-sounddevice](https://github.com/spatialaudio/python-sounddevice)、[PortAudio](https://www.portaudio.com/license.html)、[SoundFile](https://github.com/bastibe/python-soundfile)、[libsndfile](https://github.com/libsndfile/libsndfile) |
| 媒体解码和编码 | [FFmpeg 与 ffprobe](https://ffmpeg.org/)。首次安装使用 [Gyan Windows essentials 9.1](https://github.com/GyanD/codexffmpeg/releases/tag/9.1)（GPLv3）。见 [FFmpeg 源码版本](https://github.com/FFmpeg/FFmpeg/commit/74e4393595)、[下载与校验脚本](packaging/download_ffmpeg.py)及安装目录的 `ffmpeg/LICENSE`、`ffmpeg/README.txt` |
| 旋律与数值处理 | [Praat](https://www.fon.hum.uva.nl/praat/)、[Parselmouth](https://github.com/YannickJadoul/Parselmouth)、[NumPy](https://numpy.org/)、[SciPy](https://scipy.org/)、[librosa](https://librosa.org/)。旋律分析无需另下模型权重 |
| 分离和对齐 | [PyTorch](https://pytorch.org/)、[Transformers](https://github.com/huggingface/transformers)、[Safetensors](https://github.com/huggingface/safetensors)、[einops](https://github.com/arogozhnikov/einops)、[rotary-embedding-torch](https://github.com/lucidrains/rotary-embedding-torch) |
| 日语和韩语分词 | [Nagisa](https://github.com/taishi-i/nagisa)、[DyNet38](https://github.com/taishi-i/dynet)、[soynlp](https://github.com/lovit/soynlp) |

Windows 的 [PortAudio 构建](https://github.com/spatialaudio/portaudio-binaries)包括支持 WASAPI 的版本和启用 ASIO 的版本。PortAudio 由 Ross Bencina 和 Phil Burk 开发。ASIO 是 Steinberg Media Technologies GmbH 的技术，相关 SDK 适用其自身条款。NVIDIA 的 [CUDA](https://docs.nvidia.com/cuda/archive/12.8.0/eula/index.html) 和 [cuDNN](https://docs.nvidia.com/deeplearning/cudnn/backend/latest/reference/eula.html) 等组件同样有各自的使用条件。

如需再分发安装后的运行环境，请保留所含组件要求的许可和版权声明，并核对相应版本的源码提供义务。Parselmouth、soynlp 等组件的许可信息见各自上游及安装元数据，另附 [GNU GPL 第 3 版全文](licenses/GPL-3.0.txt)。

## 用户内容

春虫鸣唱处理用户提供的音频、歌词和封面。歌词对齐只给已有文字匹配时间。项目的软件许可不授予任何音乐、录音、歌词或封面的使用权。分享分轨、变调音频或演唱 HTML 前，请确认你有权分享其中包含的内容。
