"""Offline, text-constrained alignment job with atomic result publication."""
import argparse
from contextlib import redirect_stderr, redirect_stdout
import json
import os
from pathlib import Path
import sys
import tempfile

from .timing import align, AlignmentError


def _publish(path, result):
    payload = json.dumps(result,ensure_ascii=False,allow_nan=False,separators=(",",":"))
    path.parent.mkdir(exist_ok=True,parents=True)
    f = tempfile.NamedTemporaryFile(prefix=".align-",dir=path.parent,delete=False)
    try:
        with f:
            f.write(payload.encode("utf8"))
            f.flush()
            os.fsync(f.fileno())
        os.replace(f.name,path)
    finally:
        Path(f.name).unlink(missing_ok=True)


def _provider(path, texts, language, baseline, duration):
    # The acoustic-only environment never initializes a GPU or imports torch.
    if Path(sys.prefix).name.casefold()==".venv-dsp":
        return None
    from .neural import align_lines
    from separation.runtime import gpu_lock
    with gpu_lock(lambda _:None):
        if duration<=300:
            return align_lines(path,texts,language=language)
        from .segments import segmented
        return segmented(align_lines,path,texts,language,baseline,duration)


def main():
    parser = argparse.ArgumentParser(description="本地原文歌词时间对齐")
    parser.add_argument("--audio",required=True,type=Path)
    parser.add_argument("--input",required=True,type=Path)
    parser.add_argument("--output",required=True,type=Path)
    parser.add_argument("--acoustic",action="store_true",help="只使用声学分句")
    args = parser.parse_args()
    try:
        if args.output.resolve() in (args.input.resolve(),args.audio.resolve()):
            raise AlignmentError("对齐输出必须与输入文件分开。")
        data = json.loads(args.input.read_text(encoding="utf-8-sig"))
        # Model diagnostics and tracebacks can echo caller-supplied text.
        with open(os.devnull,"w",encoding="utf-8") as sink, redirect_stdout(sink), redirect_stderr(sink):
            result = align(args.audio,data,None if args.acoustic else _provider)
        _publish(args.output,result)
        return 0
    except AlignmentError as exc:
        print(str(exc),file=sys.stderr)
    except Exception:
        print("对齐输入、音频或输出无效，已保留原记录。",file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
