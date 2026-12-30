"""Merge immutable text, existing cue times, acoustic boundaries and optional neural spans."""
from __future__ import annotations

import math
import numpy as np

from .acoustic import (FPS, evidence, estimate, final_section, phrase_pulse,
                       regular_entries, repeat_anchors, runs, units, voiced_end)

LANGUAGES = frozenset("auto zh yue en ja ko fr de it pt ru es".split())


class AlignmentError(ValueError):
    """Only constant messages are safe for the CLI, never source text or model logs."""


def number(v):
    return type(v) in (int,float) and math.isfinite(v)


def source_times(rows,duration):
    starts, ends = {}, {}
    last = 0.
    for i,row in enumerate(rows):
        a,b = row.get("start"), row.get("end")
        if a is None and b is None:
            continue
        if not number(a) or not last <= a < duration or (
                b is not None and (not number(b) or not a < b <= duration)):
            raise AlignmentError("原时间超出歌曲范围或倒序，已保留原文档，请先校正时间。")
        starts[i] = last = float(a)
        if b is not None:
            ends[i] = float(b)
    return starts,ends


def _plausible(ev, raw, baseline, lengths, sources, periods):
    """Discard implausible, collapsed and out-of-order spans without sorting the rows."""
    if not isinstance(raw,list) or len(raw)!=len(baseline):
        return {}
    n = len(raw)
    typical = max(.3, float(np.median(np.diff(baseline))) if n>1 else ev.duration)
    keep = {}
    for i,row in enumerate(raw):
        if not isinstance(row,dict):
            continue
        a,b = row.get("start"), row.get("end")
        if not number(a) or not number(b) or not 0<=a<b<=ev.duration:
            continue
        a,b = float(a),float(b)
        if b-a < max(.08,min(.55,.025*lengths[i])) or b-a > max(4.,typical*2.9,1.15*lengths[i]):
            continue
        if ev.voiced(a,b)<.22:
            continue
        # The first token can attach to the end of the previous phrase. Require
        # both a real intervening rest and a strong onset before moving a boundary.
        ref = baseline[i]
        review = bool(row.get("review",False))
        if review and i in sources:
            continue
        attack = ev.onset[ev.frame(ref)]
        if i and .18 < ref-a < b-a-.08:
            prev = raw[i-1]
            prev_end = prev.get("end") if isinstance(prev,dict) else None
            pause = ev.voiced(max(a,ref-.26),max(a,ref-.04)) < .32
            attached = not number(prev_end) or a < prev_end+.2
            # A displaced first token in a regular phrase may land in the
            # preceding sustained note. Require independent onset evidence.
            train = i in periods and max(.8,.2*periods[i])<ref-a<.7*periods[i] and attached
            quiet = ref-a<.6 and attack>2.2 and pause and ev.voiced(a,a+.10)<.25
            # A distinct, already voiced syllable followed by a short break
            # should not be moved onto the following attack.
            early = ref-a>.55 or (number(prev_end) and a<=prev_end)
            if train or quiet or (early and pause and attached and .28<ref-a<1.7 and attack>1.75):
                a,review = ref,True
        if ev.voiced(a,min(a+.45,b)) < .08:
            continue
        # Repeats and imports are fallbacks. Neither should veto a coherent,
        # voiced sequence simply because the acoustic estimate drifted.
        keep[i] = (a,b,review)

    # Keep better corroborated times, never scramble the caller's line order.
    accepted = {}
    for i,item in keep.items():
        while accepted:
            j = next(reversed(accepted))
            a,b,_ = accepted[j]
            if item[0]-a >= min(.15,.08*typical) and item[0]>=b-.38:
                break
            if abs(item[0]-baseline[i]) >= abs(a-baseline[j]):
                item = None
                break
            accepted.pop(j)
        if item is not None:
            accepted[i] = item
    if len(keep)>=3 and len(accepted)*2<len(keep):
        return {}
    return accepted


def _baseline(ev,texts,lengths):
    # Deliberately independent of the imported times. A constant offset in an
    # LRC/SRT/VTT file must not also bias the model quality checks or chunk cuts.
    repeats = repeat_anchors(ev,texts)
    guided = phrase_pulse(ev,repeats)
    try:
        return estimate(guided,lengths,repeats),guided,repeats
    except ValueError:
        return estimate(ev,lengths,{}),ev,{}


def _uniform_shift(source, ends, model, duration):
    """Propagate a well-supported global lag to timed gaps, or leave them untouched."""
    keys = [i for i,(a,b,review) in model.items() if i in source and not review
            and b-a>=.15 and (i+1 not in model or b<=model[i+1][0]+.15)]
    if len(keys)<6:
        return 0.
    delta = np.array([model[i][0]-source[i] for i in keys])
    inliers = abs(delta-np.median(delta)) <= .150001
    if inliers.sum()<6 or inliers.mean()<.8:
        return 0.
    times = np.asarray([source[i] for i in keys])[inliers]
    if np.ptp(times)<max(8.,.6*(max(source.values())-min(source.values()))):
        return 0.
    sample = delta[inliers]
    part = len(sample)//3
    shift = round(float(np.median(sample)),6)
    if abs(shift)<.25 or abs(np.median(sample[:part])-np.median(sample[-part:]))>.12:
        return 0.

    # Do not clip a shifted reference into the song or an accepted model cue.
    # If any boundary conflicts, keep the unshifted fallback for the whole group.
    last_end = 0.
    previous_model = False
    for i in sorted(source.keys() | model.keys()):
        if i in model:
            a,b,_ = model[i]
        else:
            a,b = source[i]+shift,ends.get(i,source[i])+shift
            if not 0<=a<duration or b>duration:
                return 0.
        if a<last_end-1e-6 and not (previous_model and i in model):
            return 0.
        previous_model = i in model
        last_end = b
    return shift


def _merge(ev, base, lengths, source, model):
    """Use source times only for missing or rejected cues. Resolve true conflicts locally."""
    fixed = {**source, **{i:item[0] for i,item in model.items()}}
    # If a retained original would cross a reliable neighbour, prefer a supported
    # pause between its neighbours, otherwise keep the previous complete document.
    keys = sorted(fixed)
    for p,i in enumerate(keys):
        if i in model:
            continue
        left = fixed[keys[p-1]] if p else -1
        right = fixed[keys[p+1]] if p+1<len(keys) else ev.duration
        if not left < fixed[i] < right:
            if left < base[i] < right and ev.voiced(base[i],base[i]+.35)>.15:
                fixed[i] = base[i]
                source.pop(i)
            elif model:
                raise ValueError("cue conflict")
    starts = [fixed.get(i,t) for i,t in enumerate(base)]
    if any(a>=b for a,b in zip(starts,starts[1:])):
        return estimate(ev,lengths,fixed)
    return starts


def _sustained_end(ev, i, start, end, stop, source, ends, periodic=False):
    """A token may end before a held vowel does. Only bridge uninterrupted short gaps."""
    if end>=stop:
        return min(end,stop)
    # Explicitly timed subtitles can intentionally leave a gap. Compare lengths
    # rather than clock positions so a uniform shift does not erase that intent.
    if (i in ends and i+1 in source and source[i+1]-ends[i]>.15
            and abs((ends[i]-source[i])-(end-start))<=.15):
        return end
    # Before a long break, preserve a held note up to its *first* real rest.
    # Never extend across that rest to a new attack.
    if periodic or stop-end>4.:
        first = ev.frame(end)
        last = ev.frame(min(stop,end+4.))
        rests = runs(~ev.active[first:last])
        for a,b in rests:
            if b-a>=round(.12*FPS):
                if a>=.8*FPS and ev.voiced(end-.15,end+.15)>.6:
                    return min(stop,(first+int(a))/FPS)
                break
        else:
            if periodic and stop-end<=4. and ev.voiced(end,stop)>.8:
                return stop
    if stop-end>4.:
        return end
    gap = ev.active[ev.frame(end):ev.frame(stop)]
    if not len(gap) or gap.mean()<.95 or ev.voiced(max(start,end-.12),end)<.8:
        return end
    if any(b-a>=round(.10*FPS) for a,b in runs(~gap)):
        return end
    return stop


def _check_final_entries(ev, base, repeats, model):
    """Only arbitrate interior outliers when the two measured edges agree."""
    first,last = max(repeats),len(base)-1
    if any(i not in model or abs(model[i][0]-base[i])>.20 for i in (first,last)):
        return
    period = (base[last]-base[first])/(last-first)
    missing = set(range(first,last+1))-model.keys()
    for i in range(first+1,last):
        if i in missing:
            continue
        a,b,review = model[i]
        if abs(a-base[i])<=max(.35,.08*period):
            continue
        # A missing adjacent match and no new attack anywhere in the disputed
        # interval make a late token a poor boundary. Use the marked fallback.
        if (i-1 in missing and a>base[i] and ev.voiced(base[i],a)>.9
                and ev.onset[ev.frame(base[i]):ev.frame(a)+1].max()<1.25):
            del model[i]
        else:
            model[i] = (a,b,True)


def _final_end(ev, end, stop, hint):
    """Keep the final held vowel to the first real rest, never to a later vocalise."""
    first = ev.frame(end)
    limit = min(stop,end+4.)
    rest = runs(~ev.active[first:ev.frame(min(stop,limit+.25))])
    target = next(((first+int(a))/FPS for a,b in rest if b-a>=.16*FPS),hint)
    if target is None or not end+.5<=target<=limit or ev.voiced(end,target)<.92:
        return end
    if ev.onset[first:ev.frame(target)].max(initial=0)>1.75:
        return end
    return target


def align(audio_path, payload, provider=None):
    """Provider receives all supplied rows in order. Its text output, if any, is ignored."""
    rows = payload.get("lines")
    language = payload.get("language","auto")
    if language not in LANGUAGES or not isinstance(rows,list) or not rows or not all(
            isinstance(r,dict) and isinstance(r.get("text"),str) and r["text"].strip() for r in rows):
        raise AlignmentError("请提供有效的非空歌词行和语言。")
    ev = evidence(audio_path)
    duration = payload.get("duration")
    if not number(duration) or duration<=0 or abs(duration-ev.duration)>.05:
        raise AlignmentError("音频长度与登记时长不一致。")
    duration = min(duration,ev.duration)
    source,ends = source_times(rows,duration)
    # Old TXT activity estimates are observations from an earlier attempt, not
    # user timing. Never feed them back as reliable evidence on a retry.
    if payload.get("format")=="txt" and payload.get("method") in ("acoustic","neural"):
        for i,row in enumerate(rows):
            if payload["method"]=="acoustic" or row.get("review"):
                source.pop(i,None)
                ends.pop(i,None)
    texts = [row["text"] for row in rows]
    lengths = np.asarray([units(line,language) for line in texts])
    try:
        base, guided, repeats = _baseline(ev,texts,lengths)
    except ValueError:
        if len(source)!=len(rows):
            raise AlignmentError("可用人声或时间参考不足，无法可靠分句，请人工检查。") from None
        base,guided,repeats = list(source.values()),ev,{}
    periods = regular_entries(ev,base)
    last_hint = final_section(ev,base,repeats,periods)
    raw = None
    if provider is not None:
        try:
            raw = provider(audio_path,list(texts),language,base,ev.duration)
        except Exception:
            # A model exception can contain submitted words. Only fixed messages leave here.
            pass
    model = _plausible(ev,raw,base,lengths,source,periods)
    if last_hint is not None:
        _check_final_entries(ev,base,repeats,model)
    retained = {i:t for i,t in source.items() if i not in model}
    shift = _uniform_shift(source,ends,model,duration) if retained else 0.
    if shift:
        retained = {i:t+shift for i,t in retained.items()}
    try:
        starts = _merge(guided,base,lengths,retained,model)
    except ValueError:
        if len(source)!=len(rows):
            raise AlignmentError("原时间与实际匹配冲突，已保留原文档，请检查。") from None
        model,retained,starts,shift = {},source,list(source.values()),0.
    out = []
    for i,text in enumerate(texts):
        a = starts[i]
        stop = starts[i+1] if i+1<len(rows) else duration
        if not 0<=a<stop<=duration:
            raise AlignmentError("时间重叠或越界，无法安全更新，请先检查原时间。")
        if i in model:
            _,b,review = model[i]
            review = review or b>stop+.15 or b<a+.15
            if i+1<len(rows):
                period = periods.get(i+1)
                regular = i in periods or (period and abs(stop-a-period)<.1*period)
                b = _sustained_end(ev,i,a,b,stop,source,ends,regular)
            else:
                b = min(b,stop)
                if i not in ends or abs((ends[i]-source[i])-(b-a))>.15:
                    hint = last_hint if abs(a-base[i])<.2 else None
                    b = _final_end(ev,b,stop,hint)
        else:
            if i==len(rows)-1 and i not in retained and last_hint and a<last_hint:
                stop = min(stop,last_hint)
            b = min(ends[i]+shift,stop) if i in retained and i in ends else voiced_end(ev,a,stop)
            review = True
        if not a<b<=stop:
            raise AlignmentError("分句时间异常，无法安全更新。")
        out.append({"text":text,"start":float(a),"end":float(b),"review":bool(review)})
    messages = []
    if retained and shift:
        direction = "提前" if shift<0 else "推迟"
        messages.append(f"{len(retained)} 行缺少可靠匹配，根据全曲一致偏移将原时间{direction}{abs(shift):.2f} 秒。")
    elif retained:
        messages.append(f"{len(retained)} 行缺少可靠匹配，保留原时间作参考。")
    missing = len(rows)-len(model)-len(retained)
    if not model:
        messages.append("强制对齐不可用或结果不可靠。")
    if missing:
        messages.append(f"{missing} 行仅按人声活动、停顿和分句估时。")
    count = sum(r["review"] for r in out)
    if count:
        messages.append(f"请复核标记的 {count} 行。")
    return {"lines":out,"method":"neural" if model else "acoustic","warning":"".join(messages)}
