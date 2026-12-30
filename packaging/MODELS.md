# 春虫鸣唱 1.0.1 模型安装

GitHub 首装包不含模型权重。首次双击「启动.bat」时，程序会从上游下载缺少的模型和配置。已装好的完整离线包可直接使用。下载器只读取模型和配置，逐文件比对字节数与 SHA-256，跳过所有校验通过的文件。文件都完整时不会联网。

三个模型共 11 个文件，合计 3,666,219,764 字节，约 3.42 GiB。模型由原上游提供。下载器不需要登录、Git LFS 或第三方 Python 包。

## 从安装根目录运行

以下命令使用包内 Python 3.11。使用独立 Python 3.11 时，可以将命令中的 `.\python-base\python.exe` 换成 `py -3.11`。

```powershell
.\python-base\python.exe -I -B -X utf8 .\packaging\download_models.py --root . --check
.\python-base\python.exe -I -B -X utf8 .\packaging\download_models.py --root .
```

第一条只做离线检查，不创建目录。第二条补齐缺失或损坏的文件。默认安装全部，添加 `--only kim harmony` 可以只安装伴奏分离和和声分离，添加 `--only alignment` 可以只安装歌词对齐。省略 `--root` 时使用脚本所在 `packaging` 目录的上级。

| 功能 | 参数 | 目标目录 | 文件数 | 字节 |
| --- | --- | --- | ---: | ---: |
| 伴奏及人声分离 | `kim` | `models/round2` | 2 | 913,107,868 |
| 主唱及和声分离 | `harmony` | `models/harmony` | 2 | 913,098,527 |
| 歌词时间对齐 | `alignment` | `models/alignment` | 7 | 1,840,013,369 |

和声分离使用 Kim 的人声结果。Qwen 除权重外还需要配置、预处理、分词及模板文件。推理所需的运行库、RoFormer 实现和 Qwen 对齐后端随程序另行安装。

## 续传与网络

下载器使用 Python 的 HTTPS 证书校验及默认代理发现机制。请确保安装期间可以访问 `huggingface.co`、`github.com` 及其文件下载域名，常见的有 `*.hf.co` 和 `release-assets.githubusercontent.com`。无需把歌曲或歌词发送给模型站点。

每个文件默认最多重试 3 次，单次网络操作默认超时 45 秒。网络较慢时可加 `--timeout 120 --retries 5`。中断后重新运行相同命令即可。下载器从同目录的 `.part` 文件续传，每次重试重新获取有效的下载链接。服务器不支持续传时会重新下载当前文件。只有下载文件的大小和 SHA-256 都匹配，才会原子替换对应的目标文件。请避免多个安装器同时写入同一目录。

无法直接联网时，可以按 [models.json](models.json) 中的 `url` 下载所需文件，按 `path` 放到安装根目录下，再运行 `--check`。校验失败时请核对版本及文件完整性。清单和脚本需要来自同一版本。

## 来源与许可

下载器原创代码采用 MPL-2.0。第三方模型、配置及推理代码各自沿用上游条款，源码仓库不附带模型权重。

* **Kim Mel-Band RoFormer** 由 Kimberley Jensen 提供。[模型卡](https://huggingface.co/KimberleyJSN/melbandroformer) 标注 MIT，使用[固定版本](https://huggingface.co/KimberleyJSN/melbandroformer/tree/ac9b0614ab3cd7f77219e18ba494dfd93956c348)的权重。配套 [Kim YAML](https://github.com/nomadkaraoke/python-audio-separator/releases/download/model-configs/config_vocals_mel_band_roformer_kim.yaml) 由 nomadkaraoke 的 python-audio-separator 项目提供。
* **Mel-Band RoFormer Karaoke 10.1956** 由 aufr33 和 viperx 制作。权重来自 [nomadkaraoke/public_uvr_models](https://huggingface.co/nomadkaraoke/public_uvr_models/blob/f47f33a33c05035e6829432e3063c2e37a99263f/mel_band_roformer_karaoke_aufr33_viperx_sdr_10.1956.ckpt)，[Karaoke YAML](https://github.com/nomadkaraoke/python-audio-separator/releases/download/model-configs/mel_band_roformer_karaoke_aufr33_viperx_sdr_10.1956_config.yaml) 来自 python-audio-separator。权重和配置的单独再分发许可尚未确认，参见[上游讨论](https://github.com/Anjok07/ultimatevocalremovergui/issues/2295)。推理代码的 MIT 许可仅适用于相应代码。
* **Qwen3-ForcedAligner-0.6B** 由 Qwen 团队提供。[模型卡](https://huggingface.co/Qwen/Qwen3-ForcedAligner-0.6B) 标注 Apache-2.0。权重与六份配套资源取自[同一固定版本](https://huggingface.co/Qwen/Qwen3-ForcedAligner-0.6B/tree/c7cbfc2048c462b0d63a45797104fc9db3ad62b7)。

## 安装器接口

命令行加 `--json` 时，标准输出只写一份 JSON 报告。退出码 0 表示全部通过，1 表示缺失、校验或安装失败，2 表示参数错误，130 表示用户中断。

也可在安装根目录用标准库直接加载脚本，以免和第三方同名包冲突。

```python
import importlib.util
from pathlib import Path

root = Path.cwd()
spec = importlib.util.spec_from_file_location("mc_models", root / "packaging/download_models.py")
models = importlib.util.module_from_spec(spec)
spec.loader.exec_module(models)
report = models.ensure_models(root, progress=lambda event: print(event["event"], event["path"]))
if not report["ok"]:
    print(report["missing"], report["invalid"], report["errors"])
```

`ensure_models(root=None, *, only=None, check_only=False, progress=None, retries=3, timeout=45)` 返回与命令行相同的报告。参数 `only` 可为模型名称或模型名称列表。进度回调接收包含 `event`、`model`、`path`、`done`、`total`、`message` 的字典。字节进度按当前文件计算。

报告中的 `verified` 包含全部校验通过的相对路径，`downloaded` 仅包含本次安装的路径。`missing` 和 `invalid` 记录本轮结束时仍缺失或未通过校验的路径，`errors` 记录错误信息。无效参数抛出 `ValueError`，安装根目录或清单不可用时抛出 `ModelError`。调用 `load_manifest()` 可取得已验证的文件列表。
