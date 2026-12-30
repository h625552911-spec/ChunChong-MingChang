"""Time only the supplied lines, using the local Qwen3-ForcedAligner-0.6B.

The caller owns separation.runtime.gpu_lock. No guesses are inserted for
missing rows. The audio and input text are never written or transmitted.
"""
from __future__ import annotations

from . import neural_qwen as qwen


def _rows(bins, confidence, ranges, start, stop, scale):
    import numpy as np

    result = []
    for a, b in ranges:
        candidate = None
        if b > a:
            times = start + bins[a:b] * (.08 * scale)
            t, u = float(times[0, 0]), float(times[-1, 1])
            p = float(confidence[a:b].mean())
            positive = float(np.mean(times[:, 1] > times[:, 0]))
            backwards = int(np.sum(np.diff(times.ravel()) < -.081))
            if (t >= start and u <= stop + .04 and min(u, stop) - t >= max(.06, .04*(b-a))
                    and p >= .19 and positive >= .5 and backwards <= max(1, (b-a)//3)):
                candidate = (round(t, 6), min(stop, round(u, 6)), p)
        result.append(candidate)
    return result


def _pause_windows(mono, bins, ranges):
    """Locate possible cuts, never timestamps, from the vocal envelope.

    A sustained note can absorb the next word in the whole-song prediction.
    Use inner tokens, which are less sensitive to this, to associate dips with
    rows. Only retry songs with a substantial internal instrumental break.
    """
    import numpy as np

    frames = mono[:len(mono)//320*320].reshape(-1, 320)
    if len(frames) < 200:
        return {}, []
    energy = np.convolve(np.mean(frames ** 2, axis=1), [1/3]*3, mode="same")
    level = 10*np.log10(energy + 1.e-20)
    loud = np.percentile(level, 90)

    def dips(depth, minimum):
        edges = np.flatnonzero(np.diff(np.r_[0, level < loud-depth, 0]))
        return [(a/50., b/50.) for a,b in edges.reshape(-1, 2) if b-a >= minimum]

    breaks = dips(24, 200)
    if not any(a > 0 and b < len(frames)/50 for a,b in breaks):
        return {}, []
    pauses = dips(8, 9)
    windows = {}
    prev = 0.
    for i,(a,b) in enumerate(ranges):
        if b <= a:
            continue
        inner = bins[a+min(2, (b-a)//3):b-int(b-a >= 3)]
        center = float(np.median(inner)) * .08
        # A dip in the middle of the phrase is not a leading breath. Allow
        # at least one timestamp step per two words up to the inner median.
        minimum = min(.6, .04*(b-a))
        candidates = [(l,r) for l,r in pauses if prev <= l
                      and minimum <= center-r <= (6. if r-l >= 4. else 2.4)]
        if candidates:
            windows[i] = max(candidates, key=lambda x: x[1]-x[0])
        prev = center
    return windows, breaks


def _retry_pauses(backend, mono, duration, words, ranges, bins, confidence, result):
    """Recheck uncertain starts in short windows between likely breaths."""
    from scipy.signal import resample_poly

    windows, breaks = _pause_windows(mono, bins, ranges)
    recovered = set()
    if not windows:
        return recovered
    for i,(a,b) in enumerate(ranges):
        if result[i] and int(bins[a,1])-int(bins[a,0]) > 100:
            result[i] = None  # A word spanning an interlude cannot anchor a retry.
    attempts = 0
    for i,(l,r) in windows.items():
        a,b = ranges[i]
        if result[i] and confidence[a,0] >= .18:
            continue
        start = r - min(.8, (r-l)*.5)
        stop = next((left+.64 for left,_ in breaks if left > r), duration)
        # Keep following context until another independent boundary. In
        # particular never include a new vocal island after the final verse.
        j = i+1
        while j < len(result):
            if (result[j] and result[j][0] > r and confidence[ranges[j][0],0] >= .18):
                stop = min(stop, result[j][0])
                break
            if j in windows:
                stop = min(stop, sum(windows[j])*.5)
                break
            j += 1
        if not .48 <= stop-r <= 30. or attempts >= 16:
            continue
        attempts += 1
        chunk = mono[round(start*16000):round(stop*16000)]
        choices = []
        for up,down in ((1,1), (10,11), (10,9)):
            audio = resample_poly(chunk, up, down)
            t, p = qwen.predict(backend, audio, words[a:ranges[j-1][1]])
            row = _rows(t, p, [(0,b-a)], start, stop, down/up)[0]
            # Predictions stuck to the cut itself are not model evidence.
            if (row and row[0] > start+.04 and abs(row[0]-r) <= .24
                    and p[0,0] >= .2 and row[2] >= .24):
                choices.append(row)
        if len(choices) >= 2:
            choices.sort(key=lambda x: x[0])
            best = choices[len(choices)//2]
            if sum(abs(x[0]-best[0]) <= .12 for x in choices) >= 2:
                result[i] = best
                recovered.add(i)
    return recovered


def _repair(backend, mono, duration, words, ranges, result, recovered=()):
    """Retry uncertain runs with adjacent text and audio as context."""
    from scipy.signal import resample_poly
    i = attempts = 0
    while i < len(result) and attempts < 8:
        if result[i] is not None:
            i += 1
            continue
        j = i + 1
        while j < len(result) and result[j] is None:
            j += 1
        lo, hi = max(0, i-1), min(len(result), j+1)
        start = max(0., result[lo][0] - .56) if i else 0.
        stop = min(duration, result[j][1] + .56) if j < len(result) else duration
        left, right = ranges[lo][0], ranges[hi-1][1]
        chunk = mono[round(start*16000):round(stop*16000)]
        if right > left and 1600 <= len(chunk) <= 16000*75 and any(
                a != b for a,b in ranges[i:j]):
            attempts += 1
            subsets = [(a-left,b-left) for a,b in ranges[lo:hi]]
            choices = [[] for _ in range(j-i)]
            for up, down in ((1, 1), (10, 9), (5, 4), (4, 3)):
                audio = resample_poly(chunk, up, down)
                bins, conf = qwen.predict(backend, audio, words[left:right])
                trial = _rows(bins, conf, subsets, start, stop, down/up)
                for index in range(i,j):
                    row = trial[index-lo]
                    # If both anchors come from local retries, an island of
                    # collapsed predictions has no trustworthy full-track
                    # context. Insist on direct support for the initial word.
                    if (row and lo in recovered and j in recovered
                            and conf[subsets[index-lo][0],0] < .25):
                        continue
                    if row and (not i or row[0] > result[lo][0]) and (
                            j == len(result) or row[1] <= result[j][0]+.32):
                        choices[index-i].append(row)
            for k, options in enumerate(choices, i):
                if not options:
                    continue
                row = max(options, key=lambda r: r[2])
                if row[2] >= .36 or sum(abs(row[0]-v[0]) <= .32 for v in options) >= 2:
                    result[k] = row
        i = j


def align_lines(audio_path, lines, language="auto") -> list[dict[str, float] | None]:
    """Return seconds in the source clock, one optional span per original row."""
    if not isinstance(lines, list) or any(not isinstance(s, str) or not s.strip() for s in lines):
        raise ValueError("需要逐行非空的用户原文")
    if language not in qwen.LANGUAGES:
        raise ValueError("强制对齐不支持此语言")
    if not lines:
        return []
    qwen.configure()
    mono, duration = qwen.load_audio(audio_path)
    words, ranges = qwen.units(lines, language)
    if not words:
        return [None] * len(lines)
    if 3 * len(words) > 8192:
        raise ValueError("强制对齐输入超过模型上下文，请分段")
    backend = qwen.load_backend()
    try:
        bins, confidence = qwen.predict(backend, mono, words)
        result = _rows(bins, confidence, ranges, 0., duration, 1.)
        recovered = _retry_pauses(backend, mono, duration, words, ranges, bins, confidence, result)
        _repair(backend, mono, duration, words, ranges, result, recovered)
    finally:
        del backend
        import torch
        torch.cuda.empty_cache()

    output = [None] * len(lines)
    last = -1.
    for i, row in enumerate(result):
        if row is None or row[0] <= last:
            continue
        output[i] = {"start": row[0], "end": row[1]}
        last = row[0]
    return output
