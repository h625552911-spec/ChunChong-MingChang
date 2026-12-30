"""Bound long inputs to the offline forced aligner's observation window."""
from pathlib import Path
import tempfile

import soundfile as sf


def segmented(align_lines, path, texts, language, baseline, duration):
    """Include one neighbouring cue when possible; publish only the nonoverlap core."""
    work = Path(__file__).resolve().parents[2]/"work"/"r6"/"align"
    work.mkdir(parents=True, exist_ok=True)
    results = [None]*len(texts)
    times = [*baseline, duration]
    with sf.SoundFile(path) as source, tempfile.TemporaryDirectory(dir=work,prefix="wav-") as td:
        rate = source.samplerate
        start = 0
        while start < len(texts):
            end = start+1
            while end<len(texts) and times[end+1]-times[start]<240:
                end += 1
            lo = start-1 if start and times[start]-times[start-1] < 18 else start
            hi = end+1 if end<len(texts) and times[end+1]-times[end] < 18 else end
            a = max(0, round((times[lo]-2)*rate))
            b = min(len(source),round((times[hi]+2)*rate))
            if 0 < b-a <= rate*300:
                part = Path(td)/"part.wav"
                source.seek(a)
                with sf.SoundFile(part,"w",rate,source.channels,subtype="FLOAT") as dest:
                    for _ in range(a,b,rate*10):
                        dest.write(source.read(min(rate*10,b-source.tell()),dtype="float32",always_2d=True))
                try:
                    output = align_lines(part,texts[lo:hi],language=language)
                    if isinstance(output,list) and len(output)==hi-lo:
                        for i in range(start,end):
                            row = output[i-lo]
                            if not isinstance(row,dict):
                                continue
                            t,u = row.get("start"),row.get("end")
                            if type(t) in (int,float) and type(u) in (int,float) and 0<=t<u<=(b-a)/rate:
                                results[i] = {"start":t+a/rate,"end":u+a/rate,
                                              "review":bool(row.get("review",False))}
                except Exception:
                    # Retain unaffected chunks. The merger flags all missing times for review.
                    if start==0 and len(texts)>end and not any(results):
                        raise
            start = end
    return results
