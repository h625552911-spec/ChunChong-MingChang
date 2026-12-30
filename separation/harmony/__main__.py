"""Local harmony CLI."""
import argparse
import os
from pathlib import Path
import sys

from ..kim_spec import ROOT

WORK = ROOT / "work/r5/harm"


def configure():
    sys.dont_write_bytecode = True
    for var, name in {"TEMP": "tmp", "TMP": "tmp", "NUMBA_CACHE_DIR": "numba",
                      "CUDA_CACHE_PATH": "cuda", "TORCH_HOME": "torch", "HF_HOME": "hf",
                      "TORCHINDUCTOR_CACHE_DIR": "inductor", "TRITON_CACHE_DIR": "triton",
                      "XDG_CACHE_HOME": "cache", "MPLCONFIGDIR": "mpl"}.items():
        folder = WORK / name
        folder.mkdir(parents=True, exist_ok=True)
        os.environ[var] = str(folder)
    for var in ("TORCH_FORCE_WEIGHTS_ONLY_LOAD", "HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE"):
        os.environ[var] = "1"
    lib = Path(os.environ.get("SEP_R2_LIB", ROOT / ".venv-align/Lib/site-packages"))
    if lib.is_dir() and str(lib) not in sys.path:
        sys.path.append(str(lib))


def main():
    parser = argparse.ArgumentParser(description="Separate lead and backing from verified local Kim stems")
    parser.add_argument("--dir", required=True, type=Path)
    args = parser.parse_args()
    try:
        configure()
        from .production import run
        run(args.dir)
    except Exception as exc:
        print(f"harmony: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
