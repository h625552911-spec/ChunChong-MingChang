"""Keep the two GPU environments together after relocation."""
import ctypes
import os
from pathlib import Path
import sys

shared = Path(sys.prefix).parent / ".venv-align/Lib/site-packages"
if not (shared / "torch/lib/torch_cuda.dll").is_file():
    raise SystemExit("Incomplete portable GPU runtime (.venv-align)")
os.environ["SEP_R2_LIB"] = str(shared)
if str(shared) not in sys.path:
    sys.path.append(str(shared))
# Numba's OpenMP pool can be imported before sklearn. Share sklearn's
# bundled Microsoft runtime without relying on a system redistributable.
vcomp = ctypes.WinDLL(str(shared / "sklearn/.libs/vcomp140.dll"))
