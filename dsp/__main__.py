"""Command line interface. One JSON line on stdout following successful publication."""
import argparse
import json
from pathlib import Path
import sys


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m dsp", description="离线变调及原调旋律提示")
    subs = parser.add_subparsers(dest="task", required=True)
    pitch = subs.add_parser("pitch", help="用 Signalsmith Stretch 生成双轨或三轨等长变调缓存")
    pitch.add_argument("--dir", type=Path, required=True)
    pitch.add_argument("--semitones", required=True, type=int, choices=range(-6, 7))
    melody = subs.add_parser("melody", help="分析原调 vocals.wav")
    melody.add_argument("--dir", type=Path, required=True)
    args = parser.parse_args()
    try:
        folder = args.dir.resolve(strict=True)
        if args.task == "pitch":
            from .pitch import transpose
            result = transpose(folder, args.semitones)
        else:
            from .melody import extract
            result = extract(folder)
        print(json.dumps(result, allow_nan=False, ensure_ascii=True))
        return 0
    except Exception as exc:
        print(f"dsp {args.task} 失败 ({type(exc).__name__}) {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
