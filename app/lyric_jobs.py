"""Local, text-constrained alignment. No service, user command or external process broker."""
import json
from pathlib import Path
import tempfile

from .library import child, write_json


class AlignmentFailure(RuntimeError):
    """The controller may expose these fixed messages, never worker output."""


def run_alignment(root, audio, document, duration, run):
    work = child(root, "work", "r6", "app")
    work.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=work, prefix="align-") as tmp:
        stage = Path(tmp)
        source = child(stage, "input.json")
        # Distinguish a previous estimate from imported or manually corrected
        # timing. Preserve an explicit review=False as well as a missing flag.
        lines = []
        for row in document["lines"]:
            line = {key:row[key] for key in ("text","start","end")}
            if "review" in row:
                line["review"] = row["review"]
            lines.append(line)
        write_json(source, dict(lines=lines, language=document["language"], duration=duration,
                                method=document["method"], format=document["format"]))
        for env in (".venv-align", ".venv-dsp"):
            python = root / env / "Scripts/python.exe"
            if env == ".venv-align" and not python.is_file():
                continue
            target = child(stage, "output.json" if env==".venv-align" else "acoustic.json")
            cmd = [str(python), "-B", "-X", "utf8", "-m", "lyrics.alignment",
                   "--audio", str(audio), "--input", str(source), "--output", str(target)]
            try:
                run(cmd)
            except (OSError, RuntimeError):
                if env == ".venv-align":
                    continue
                raise AlignmentFailure("对齐程序未能运行，请检查本机对齐环境后重试。") from None
            if (not child(stage,target.name).is_file() or target.stat().st_size > 8*1024**2):
                raise AlignmentFailure("对齐程序未生成有效的时间记录，请重试。")
            result = json.loads(target.read_text(encoding="utf-8"))
            if not isinstance(result, dict) or result.get("method") not in ("neural","acoustic"):
                raise AlignmentFailure("对齐方法无效，已保留原记录。")
            if result["method"] == "acoustic" and not result.get("warning"):
                result["warning"] = "缺少可靠的逐句匹配，当前时间仅供参考，请人工核对。"
            return result
