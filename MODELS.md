# 春虫鸣唱 1.0.0 · 模型下载与校验

GitHub 源码和 Windows 首装 ZIP 均不包含模型权重。第一次双击 `启动.bat` 时，启动器从上游下载所需文件，按文件大小和 SHA-256 校验。完整安装后可离线使用。三组模型及配置共 11 个文件，约 3.67 GB，不含 Python 运行库和其他组件。

## 获取与核对

**使用首装包**时，若下载中断，恢复网络后重新启动即可。已通过校验的文件会跳过。要单独核对模型，在解压目录打开 PowerShell 执行下列命令。`--check` 只做本地校验。

```powershell
.\python-base\python.exe -I -B -X utf8 .\packaging\download_models.py --root . --check
```

**从源码准备模型**时，在仓库根目录用 Python 3.11 运行[下载脚本](packaging/download_models.py)。默认获取全部三组，按需可在命令末尾加 `--only kim`、`--only harmony` 或 `--only alignment`。只下载模型不会安装推理环境。

```powershell
py -3.11 -I -B -X utf8 .\packaging\download_models.py --root .
```

**手动下载**时，按下面的表格把各文件原名保存到对应目录，再运行校验命令。每个链接均指向上游。[下载清单](packaging/models.json)还列出了相对路径和字节数。校验不通过时，请核对文件名与版本，避免把网站预览页或 Git LFS 指针文件当作权重。

## 伴奏与总人声 · Kim

[Kimberley Jensen 的 Mel-Band RoFormer](https://huggingface.co/KimberleyJSN/melbandroformer/tree/ac9b0614ab3cd7f77219e18ba494dfd93956c348) 从混音中分离人声与伴奏。模型卡标注 [MIT](third_party/Kim-LICENSE.txt)。保存到 `models/round2/`。

| 文件名与上游下载链接 | SHA-256 |
| --- | --- |
| [`config_vocals_mel_band_roformer_kim.yaml`](https://github.com/nomadkaraoke/python-audio-separator/releases/download/model-configs/config_vocals_mel_band_roformer_kim.yaml) | `32419582fa8c313199ab49be8f5cb2b5e3860769ca045b4788a960d72140cd39` |
| [`MelBandRoformer.ckpt`](https://huggingface.co/KimberleyJSN/melbandroformer/resolve/ac9b0614ab3cd7f77219e18ba494dfd93956c348/MelBandRoformer.ckpt) | `87201f4d31afb5bc79993230fc49446918425574db48c01c405e44f365c7559e` |

## 主唱与和声 · Karaoke

[Mel-Band RoFormer Karaoke 10.1956](https://huggingface.co/nomadkaraoke/public_uvr_models/tree/f47f33a33c05035e6829432e3063c2e37a99263f) 由 aufr33 和 viperx 制作，下载来源为 Nomad Karaoke 的公开镜像。启用和声分离时，程序以 Kim 得到的总人声为输入。保存到 `models/harmony/`。

| 文件名与上游下载链接 | SHA-256 |
| --- | --- |
| [`mel_band_roformer_karaoke_aufr33_viperx_sdr_10.1956_config.yaml`](https://github.com/nomadkaraoke/python-audio-separator/releases/download/model-configs/mel_band_roformer_karaoke_aufr33_viperx_sdr_10.1956_config.yaml) | `b35077d94861f068097cce1a5e54633c055e7dcc2613eade4e4dc7c7c9c3f48b` |
| [`mel_band_roformer_karaoke_aufr33_viperx_sdr_10.1956.ckpt`](https://huggingface.co/nomadkaraoke/public_uvr_models/resolve/f47f33a33c05035e6829432e3063c2e37a99263f/mel_band_roformer_karaoke_aufr33_viperx_sdr_10.1956.ckpt) | `1de20d459332fe8869aeb01327a31df0032262706e1365114e852dc271779813` |

暂未确认该权重的独立再分发授权，详见[上游许可讨论](https://github.com/Anjok07/ultimatevocalremovergui/issues/2295)。两款分离模型的配置取自 [python-audio-separator 的配置发布页](https://github.com/nomadkaraoke/python-audio-separator/releases/tag/model-configs)。请分别核对权重和配置的适用条款。

## 歌词强制对齐 · Qwen

[Qwen3-ForcedAligner-0.6B](https://huggingface.co/Qwen/Qwen3-ForcedAligner-0.6B/tree/c7cbfc2048c462b0d63a45797104fc9db3ad62b7) 由 Qwen 团队提供，模型卡标注 [Apache-2.0](licenses/Apache-2.0.txt)。程序根据用户提供的原文和音频计算歌词时间。保存到 `models/alignment/`。

| 文件名与上游下载链接 | SHA-256 |
| --- | --- |
| [`preprocessor_config.json`](https://huggingface.co/Qwen/Qwen3-ForcedAligner-0.6B/resolve/c7cbfc2048c462b0d63a45797104fc9db3ad62b7/preprocessor_config.json) | `45e120a4eda2c20c5d7f2ea9354e63536bf35e27aa573fb7cdf78017b378770d` |
| [`chat_template.json`](https://huggingface.co/Qwen/Qwen3-ForcedAligner-0.6B/resolve/c7cbfc2048c462b0d63a45797104fc9db3ad62b7/chat_template.json) | `75a8cfca24f00de72d796fbfed6858fc9614ef3dabd8696684cc3bc03a9c58ff` |
| [`config.json`](https://huggingface.co/Qwen/Qwen3-ForcedAligner-0.6B/resolve/c7cbfc2048c462b0d63a45797104fc9db3ad62b7/config.json) | `d616c65d46c4b90bdc651b0a0963ea932732241140f337f9bb6b0335a9c8ef09` |
| [`tokenizer_config.json`](https://huggingface.co/Qwen/Qwen3-ForcedAligner-0.6B/resolve/c7cbfc2048c462b0d63a45797104fc9db3ad62b7/tokenizer_config.json) | `3ab80063f8511deb9566e6ad438d17b7a6277fcffd52d92854112f19d36bd81c` |
| [`merges.txt`](https://huggingface.co/Qwen/Qwen3-ForcedAligner-0.6B/resolve/c7cbfc2048c462b0d63a45797104fc9db3ad62b7/merges.txt) | `8831e4f1a044471340f7c0a83d7bd71306a5b867e95fd870f74d0c5308a904d5` |
| [`vocab.json`](https://huggingface.co/Qwen/Qwen3-ForcedAligner-0.6B/resolve/c7cbfc2048c462b0d63a45797104fc9db3ad62b7/vocab.json) | `ca10d7e9fb3ed18575dd1e277a2579c16d108e32f27439684afa0e10b1440910` |
| [`model.safetensors`](https://huggingface.co/Qwen/Qwen3-ForcedAligner-0.6B/resolve/c7cbfc2048c462b0d63a45797104fc9db3ad62b7/model.safetensors) | `47831d0e82f96b20e9034dba01a075ee06436654719f6a68289e49f1b65ce0e7` |

## 内容与使用范围

下载和校验模型不需要提交歌曲或歌词。音频、歌词和封面由用户提供，软件许可不授予这些内容的使用权。另见[第三方代码和组件说明](THIRD-PARTY.md)。
