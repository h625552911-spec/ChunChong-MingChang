"""Pinned model identity. No audition data is needed for a new separation."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / "work" / "r4" / "sep"
WEIGHTS = ROOT / "models" / "round2" / "MelBandRoformer.ckpt"
CONFIG = WEIGHTS.with_name("config_vocals_mel_band_roformer_kim.yaml")
MODEL = {
    "id": "kim-mel-band-roformer", "name": "Kim Mel-Band RoFormer",
    "file": WEIGHTS.name, "sha256": "87201f4d31afb5bc79993230fc49446918425574db48c01c405e44f365c7559e",
    "url": "https://huggingface.co/KimberleyJSN/melbandroformer/resolve/ac9b0614ab3cd7f77219e18ba494dfd93956c348/MelBandRoformer.ckpt",
    "config_file": CONFIG.name, "config_sha256": "32419582fa8c313199ab49be8f5cb2b5e3860769ca045b4788a960d72140cd39",
    "config_url": "https://github.com/nomadkaraoke/python-audio-separator/releases/download/model-configs/" + CONFIG.name,
    "source_revision": "f5aa3fd4bcc49a0ce6fa4e4f13e3d5fc469d1859",
    "target": "vocals", "sample_rate": 44100, "n_fft": 2048, "hop_length": 441,
    "chunk_samples_44100": 352800, "batch": 1, "overlap_factor": 4, "precision": "float32",
    "pipeline_version": 1,
}


def inference_settings(frames):
    """Exact run parameters including edge windows on the 44.1 kHz grid."""
    block = MODEL["chunk_samples_44100"]
    overlap = MODEL["overlap_factor"]
    step = block // overlap
    length = (frames * 147 + 159) // 160
    windows = (length + step - 1) // step + overlap - 1
    return {"chunk_samples_44100": block, "windows": windows, "batch": MODEL["batch"],
            "overlap_factor": overlap, "fade": "periodic Hann normalized", "padding": "reflect",
            "precision": "float32, highest matmul", "resample": "scipy polyphase, Kaiser beta 12, 15361 taps",
            "normalized": False, "gain_db": 0}
