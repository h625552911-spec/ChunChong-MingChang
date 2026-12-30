import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

from .kim_spec import CONFIG, MODEL, WEIGHTS, WORK, inference_settings
from .runtime import configure, gpu_lock

if __name__ == "__main__":
    configure()

try:
    import numpy as np
    import scipy
    from scipy.io import wavfile
except (ImportError, OSError) as exc:
    raise SystemExit(f"分离依赖未就绪，请检查 .venv-r2、SEP_R2_LIB 和 NumPy/SciPy。{exc}")


RATE = 48000
FILES = ("vocals.wav", "instrumental.wav", "separation.json")


def log(message):
    print(message, file=sys.stderr, flush=True)


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def decoder():
    binary = os.getenv("SEPARATION_FFMPEG")
    if not binary:
        local = Path(__file__).resolve().parents[1] / "ffmpeg/bin/ffmpeg.exe"
        binary = local if local.is_file() else shutil.which("ffmpeg")
    if not binary:
        raise RuntimeError("未找到 FFmpeg，请设置 SEPARATION_FFMPEG 或检查 PATH")
    return str(binary)


def decode(path):
    ff = decoder()
    version = subprocess.check_output([ff, "-version"]).splitlines()[0].decode()
    command = [ff, "-nostdin", "-v", "error", "-xerror", "-protocol_whitelist", "file,pipe",
               "-i", str(path), "-map", "0:a:0", "-ar", str(RATE), "-ac", "2",
               "-f", "f32le", "pipe:1"]
    raw = subprocess.check_output(command)
    mix = np.frombuffer(raw, dtype="<f4").reshape(-1, 2)
    if len(mix) == 0 or not np.isfinite(mix).all():
        raise ValueError("empty or non-finite decoded audio")
    return mix, version


def stats(data):
    peak = float(np.max(np.abs(data)))
    rms = math.sqrt(np.mean(np.square(data, dtype="f8")))
    def db(value):
        return round(20 * math.log10(value), 6) if value else None
    return {"peak": peak, "peak_dbfs": db(peak), "rms": rms, "rms_dbfs": db(rms),
            "samples_above_full_scale": int(np.count_nonzero(np.abs(data) > 1))}


def save_and_verify(stage, name, audio):
    path = stage / name
    wavfile.write(path, RATE, audio)
    rate, check = wavfile.read(path)
    if (rate != RATE or check.dtype != np.float32 or not np.isfinite(check).all()
            or not np.array_equal(audio, check)):
        raise ValueError(f"float32 WAV verification failed: {name}")
    return {"file": name, "sha256": digest(path), "frames": len(check), **stats(check)}


def publish(stage, out):
    # Withdraw any old ready marker before replacing either WAV. Keep a local
    # backup of existing files to roll back a failed Windows rename.
    replaced = []
    marker = out / FILES[-1]
    old_marker = stage / "previous.json"
    if marker.exists():
        os.replace(marker, old_marker)
    try:
        for name in FILES[:2]:
            destination = out / name
            backup = stage / ("previous-" + name)
            if destination.exists():
                shutil.copyfile(destination, backup)
            os.replace(stage / name, destination)
            replaced.append((destination, backup))
        os.replace(stage / FILES[-1], marker)
    except BaseException:
        for destination, backup in reversed(replaced):
            if backup.exists():
                os.replace(backup, destination)
            else:
                destination.unlink()
        if old_marker.exists():
            os.replace(old_marker, marker)
        raise


def check_kim_files():
    for path, expected in ((WEIGHTS, MODEL["sha256"]), (CONFIG, MODEL["config_sha256"])):
        if not path.is_file() or digest(path) != expected:
            raise ValueError(f"Kim 模型文件缺失或 SHA-256 不匹配。{path}")


def cached_kim(out, source_hash, mix):
    """A matching filename alone does not establish which network produced it."""
    try:
        record = json.loads((out / FILES[-1]).read_bytes())
        source = record["source"]
        params = record["inference"]
        if (record["schema_version"] != 1 or record["model"] != MODEL or
                source["sha256"] != source_hash or
                source["decoded_f32le_sha256"] != hashlib.sha256(mix).hexdigest() or
                (record["sample_rate"], record["channels"], record["format"], record["frames"])
                != (RATE, 2, "float32", len(mix)) or params != inference_settings(len(mix))):
            return False
        stems = []
        for name in FILES[:2]:
            path = out / name
            entry = record["stems"][path.stem]
            if (entry["file"] != name or entry["frames"] != len(mix)
                    or digest(path) != entry["sha256"]):
                return False
            rate, audio = wavfile.read(path)
            if rate != RATE or audio.dtype != np.float32 or audio.shape != mix.shape:
                return False
            stems.append(audio)
        for start in range(0, len(mix), RATE * 10):
            sl = slice(start, start + RATE*10)
            residual = stems[0][sl].astype("f8") + stems[1][sl] - mix[sl]
            if not np.isfinite(residual).all() or np.max(np.abs(residual)) > 1e-6:
                return False
        return True
    except (OSError, ValueError, TypeError, KeyError, AttributeError, EOFError, RecursionError):
        return False


def run(source, out, model_id=MODEL["id"]):
    started = perf_counter()
    if not source.is_file():
        raise FileNotFoundError(source)
    source = source.resolve()
    out = out.resolve()
    for name in FILES:
        target = out / name
        if target.is_symlink() or (target.exists() and
                                   (not target.is_file() or source.samefile(target))):
            raise ValueError(f"unsafe output path: {target}")
    source_hash = digest(source)
    mix, version = decode(source)
    log(f"Decoded {len(mix)} frames at {RATE} Hz, stereo")
    WORK.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)
    base = WORK if WORK.stat().st_dev == out.stat().st_dev else out
    if model_id == MODEL["id"]:
        check_kim_files()
        if cached_kim(out, source_hash, mix) and digest(source) == source_hash:
            log("Verified Kim Mel-Band RoFormer cache hit")
            return
    with TemporaryDirectory(prefix="sep-", dir=base) as temp:
        stage = Path(temp)
        if model_id == MODEL["id"]:
            if os.getenv("SEPARATION_DEVICE", "auto").lower() not in ("cuda", "auto"):
                raise ValueError("Kim Mel-Band RoFormer 需要 CUDA。SEPARATION_DEVICE 应为 auto 或 cuda。")
            with gpu_lock(log):
                try:
                    from .kim import separate
                except (ImportError, OSError) as exc:
                    raise RuntimeError(f"Kim 依赖加载失败，请检查 .venv-r2、SEP_R2_LIB 与 CUDA。{exc}") from exc
                vocals, runtime, inference = separate(mix, log)
            model = MODEL
        else:
            raise ValueError(f"Unknown separation model: {model_id}")
        instrumental = mix - vocals
        stems = {"vocals": save_and_verify(stage, FILES[0], vocals),
                 "instrumental": save_and_verify(stage, FILES[1], instrumental)}
        residual = stats(vocals.astype("f8") + instrumental - mix)
        if residual["peak"] > 1e-6 * max(1, stems["instrumental"]["peak"]):
            raise ValueError("excessive reconstruction residual")
        if digest(source) != source_hash:
            raise ValueError("source changed during inference")
        runtime.update(python=platform.python_version(), numpy=np.__version__,
                       scipy=scipy.__version__, ffmpeg=version)
        record = {"schema_version": 1, "sample_rate": RATE, "channels": 2,
                  "format": "float32", "frames": len(mix), "duration_seconds": len(mix) / RATE,
                  "source": {"path": str(source), "sha256": source_hash,
                             "decoded_f32le_sha256": hashlib.sha256(mix).hexdigest(), **stats(mix)},
                  "model": model, "runtime": runtime, "inference": inference, "stems": stems,
                  "reconstruction_residual": residual,
                  "elapsed_seconds": round(perf_counter() - started, 3)}
        (stage / FILES[-1]).write_text(json.dumps(record, ensure_ascii=False, indent=2,
                                                  allow_nan=False) + "\n", encoding="utf-8")
        publish(stage, out)
    log(f"Finished in {perf_counter() - started:.2f} s")


def main():
    parser = argparse.ArgumentParser(description="Local two-stem separation with Kim Mel-Band RoFormer")
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--model", default=MODEL["id"], choices=(MODEL["id"],))
    args = parser.parse_args()
    try:
        run(args.input, args.out, args.model)
    except Exception as exc:
        log(f"separation: {type(exc).__name__}: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
