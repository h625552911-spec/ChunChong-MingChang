"""Read-only FFmpeg inputs. Restrict demuxers to single-file audio formats."""
import json
from pathlib import Path
import shutil
import struct
import subprocess

RATE = 48_000
MAX_SECONDS = 3600
FORMATS = {".wav": "wav", ".flac": "flac", ".mp3": "mp3", ".opus": "ogg",
           ".ogg": "ogg", ".m4a": "mov", ".mp4": "mov", ".aac": "aac", ".aif": "aiff",
           ".aiff": "aiff", ".ape": "ape", ".wma": "asf"}


def wave_frames(path: Path, *, float_only=False) -> int:
    """Accept 48 kHz stereo PCM24 and IEEE float32, including extensible fmt."""
    size = path.stat().st_size
    with path.open("rb") as f:
        header = f.read(12)
        invalid = ValueError("音轨不是完整的 48 kHz 双声道 PCM24 或 float32 WAV")
        if (header[:4] != b"RIFF" or header[8:] != b"WAVE" or
                int.from_bytes(header[4:8], "little") + 8 > size):
            raise invalid
        stride = None
        while f.tell() + 8 <= size:
            tag, length = struct.unpack("<4sI", f.read(8))
            start = f.tell()
            if start + length > size:
                raise invalid
            if tag == b"fmt ":
                fmt = f.read(min(length, 40))
                if len(fmt) < 16:
                    raise invalid
                codec, channels, rate, _, stride, bits = struct.unpack("<HHIIHH", fmt[:16])
                if codec == 0xFFFE and len(fmt) == 40:
                    codec = int.from_bytes(fmt[24:28], "little")
                if (channels != 2 or rate != RATE or (float_only and codec != 3) or
                        (codec, bits, stride) not in ((1, 24, 6), (3, 32, 8))):
                    raise invalid
            elif tag == b"data":
                if not stride or not length or length % stride:
                    raise invalid
                return length // stride
            f.seek(start + length + length % 2)
        raise invalid


def _tool(name: str) -> str:
    path = Path(__file__).resolve().parents[1] / "ffmpeg/bin" / (name + ".exe")
    if path.is_file():
        return str(path)
    exe = shutil.which(name)
    if not exe:
        raise RuntimeError(f"未找到 {name}，请安装 FFmpeg 或检查 PATH")
    return exe


def _run(args, *, timeout):
    try:
        return subprocess.run(args, check=True, timeout=timeout, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise ValueError("音频解码失败，请检查文件格式或完整性") from exc


def decode(source: Path, target: Path):
    """Decode in a private, fresh folder. Never trust duration from tags."""
    fmt = FORMATS[source.suffix.lower()]
    inputs = ["-v", "error", "-protocol_whitelist", "file", "-f", fmt]
    if fmt == "mov":
        inputs.extend(["-enable_drefs", "0", "-use_absolute_path", "0"])
    inputs.extend(["-i", str(source)])
    probe = json.loads(_run([_tool("ffprobe"), "-of", "json", "-show_entries",
        "stream=index,codec_type,codec_name,width,height:stream_disposition=attached_pic:"
        "stream_tags=artist,title:format_tags=artist,title", *inputs], timeout=30))
    streams = probe.get("streams", [])
    audio = next((s for s in streams if s["codec_type"] == "audio"), None)
    if not audio:
        raise ValueError("所选文件不包含音轨")
    command = [_tool("ffmpeg"), "-nostdin", "-n", "-xerror", *inputs, "-map_metadata", "-1"]
    original = target / "original.wav"
    _run([*command, "-map", "0:a:0", "-vn", "-sn", "-dn", "-t", str(MAX_SECONDS + 1),
          "-ar", str(RATE), "-ac", "2", "-c:a", "pcm_f32le", str(original)], timeout=300)
    frames = wave_frames(original)
    if frames > MAX_SECONDS * RATE:
        raise ValueError("仅支持一小时以内的单曲")
    pic = next((s for s in streams if s.get("disposition", {}).get("attached_pic")), None)
    if (pic and pic.get("codec_name") in {"mjpeg", "png", "webp"} and
            0 < pic.get("width", 0) * pic.get("height", 0) <= 16_000_000):
        cover = target / "cover.jpg"
        encode = ["-c:v", "copy"] if pic["codec_name"] == "mjpeg" else ["-c:v", "mjpeg", "-q:v", "2"]
        try:
            _run([*command, "-map", f"0:{pic['index']}", "-frames:v", "1", *encode,
                  "-f", "image2", "-update", "1", str(cover)], timeout=30)
            if not 0 < cover.stat().st_size <= 12 * 1024 * 1024:
                cover.unlink()
        except ValueError:
            cover.unlink(missing_ok=True)  # a bad cover must not discard usable audio
    tags = {**audio.get("tags", {}), **probe.get("format", {}).get("tags", {})}
    return frames, {k.lower(): v for k, v in tags.items() if isinstance(v, str)}
