"""Private CLI dependencies and cross-process GPU ownership."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import secrets
import sys
from time import monotonic, sleep

from .kim_spec import ROOT, WORK


def configure():
    sys.dont_write_bytecode = True
    for var, folder in {"TEMP": "tmp", "TMP": "tmp", "NUMBA_CACHE_DIR": "numba",
                        "CUDA_CACHE_PATH": "cuda", "TORCH_HOME": "torch", "HF_HOME": "hf",
                        "TORCHINDUCTOR_CACHE_DIR": "inductor", "TRITON_CACHE_DIR": "triton",
                        "XDG_CACHE_HOME": "cache"}.items():
        (WORK / folder).mkdir(parents=True, exist_ok=True)
        os.environ[var] = str(WORK / folder)
    for var in ("TORCH_FORCE_WEIGHTS_ONLY_LOAD", "HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE"):
        os.environ[var] = "1"
    lib = Path(os.environ.get("SEP_R2_LIB", ROOT / ".venv-align/Lib/site-packages"))
    if lib.is_dir():
        sys.path.append(str(lib))


@contextmanager
def gpu_lock(log, path=WORK.parent / "gpu.lock"):
    """Create exclusively. Never delete a pre-existing or replaced lock."""
    deadline = monotonic() + int(os.getenv("SEPARATION_GPU_WAIT_SECONDS", "1200"))
    payload = json.dumps({"owner": "separation", "pid": os.getpid(),
                          "token": secrets.token_hex(16)}).encode("ascii")
    notified = False
    while True:
        try:
            owner = path.open("xb")
            break
        except FileExistsError:
            if monotonic() >= deadline:
                raise TimeoutError(f"GPU 正在使用，等待超时。已保留原锁 {path}")
            if not notified:
                log("其他任务正在使用 GPU，等待其释放。")
                notified = True
            sleep(1)
    try:
        with owner:
            identity = os.fstat(owner.fileno())
            owner.write(payload)
            owner.flush()
        yield
    finally:
        try:
            if os.path.samestat(identity, path.stat()) and path.read_bytes() == payload:
                path.unlink()
        except FileNotFoundError:
            pass
