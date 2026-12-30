"""Pause/attack and repeated-passage evidence. No recognition, lyrics or song-specific constants."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import re
import unicodedata

import numpy as np
from scipy import ndimage as ndi, signal
from scipy.fft import rfft
import soundfile as sf


FPS = 50
SR = 16000
_VOWELS = re.compile(r"[aeiouyàâäãáåæéèêëíìîïóôöõòùúûüœаеиоуыэюяё]+")
_WORDS = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)*|\d", re.UNICODE)


def units(text, language):
    """Pronunciation-length proxy; normalization is internal, never returned as text."""
    text = unicodedata.normalize("NFKC",text).casefold()
    count, rest = 0, []
    for c in text:
        if ("\u3400" <= c <= "\u9fff" or "\U00020000" <= c <= "\U000323af"
                or "\u3041" <= c <= "\u30ff" or "\uac00" <= c <= "\ud7af"):
            count += int(c not in "ゃゅょャュョァィゥェォ・")
            rest.append(" ")
        else:
            rest.append(c)
    for word in _WORDS.findall("".join(rest)):
        groups = len(_VOWELS.findall(word))
        if language in ("auto","en","fr") and word.endswith("e") and not word.endswith("le"):
            groups -= 1
        count += max(groups, 1)
    return max(1, count)


def runs(mask):
    return np.flatnonzero(np.diff(np.r_[False, mask, False])).reshape(-1, 2)


@dataclass
class Evidence:
    duration: float
    active: np.ndarray
    onset: np.ndarray
    mass: np.ndarray
    fingerprints: np.ndarray

    def frame(self, seconds):
        return max(0, min(len(self.active)-1, round(seconds*FPS)))

    def voiced(self, start, end):
        a,b = self.frame(start), self.frame(end)
        return float(self.active[a:b+1].mean())


def _analyse(path):
    # Read bounded chunks. Frame centres remain on the audio clock across chunk boundaries.
    features, powers = [], []
    window = np.hanning(1024).astype("f4")
    bands = np.unique(np.rint(np.geomspace(5,450,65)).astype(int))
    with sf.SoundFile(path) as f:
        if f.channels not in (1,2) or not 8000 <= f.samplerate <= 192000 or f.frames < 1:
            raise ValueError("audio")
        rate = f.samplerate
        duration = len(f) / rate
        divisor = int(np.gcd(rate, SR))
        for pos in range(0,len(f),rate*30):
            left, right = max(0,pos-rate), min(len(f),pos+31*rate)
            f.seek(left)
            x = f.read(right-left,dtype="float32",always_2d=True)
            if not np.isfinite(x).all():
                raise ValueError("audio")
            mid = x.mean(axis=1)
            if np.mean(mid*mid) < .01*np.mean(x*x):
                mid = x[:,0]
            y = signal.resample_poly(mid,SR//divisor,rate//divisor)
            y = signal.sosfilt(signal.butter(2,70,btype="highpass",fs=SR,output="sos"), y)
            start = (pos-left)*SR//rate
            frames = min(30*FPS, int(np.ceil((len(f)-pos)*FPS/rate)))
            y = np.pad(y.astype("f4"),512)
            blocks = np.lib.stride_tricks.sliding_window_view(y[start:],1024)[::SR//FPS][:frames]
            powers.append(np.mean(blocks[:,352:672]**2,axis=1))
            spec = np.abs(rfft(blocks*window,axis=1,workers=1))
            features.append(np.add.reduceat(spec**2,bands,axis=1))
    return duration, np.concatenate(powers), np.concatenate(features)


def evidence(path):
    duration, power, bands = _analyse(path)
    db = 10*np.log10(np.maximum(power,1e-15))
    level = float(np.percentile(db,93))
    level = max(level, float(db.max())-18)
    threshold = max(-68.,level-12.)
    loud = ndi.uniform_filter1d(db,3)
    active = loud >= threshold
    # Remove click-length detections, preserving brief consonants attached to a phrase.
    active = ndi.binary_closing(np.pad(active,4),np.ones(4))[4:-4]
    active = ndi.binary_opening(active,np.ones(3))
    mel = np.log(bands + max(1e-9,10**((level+5)/10)))
    flux = np.maximum(np.diff(mel,axis=0,prepend=mel[:1]),0).mean(1)
    flux /= max(.001,float(np.percentile(flux,95)))
    rise = np.clip((loud-np.roll(loud,3))/14.,0,1)
    # Give sustained pauses greater weight than within-syllable fluctuations.
    onset = .42*np.clip(flux,0,1.4) + .38*rise
    previous = 0
    for a,b in runs(active):
        bonus = .55 + 1.55 * min(1,(a-previous)/18)
        onset[a:min(b,a+3)] += bonus * np.array([1.,.82,.4])[:min(b-a,3)]
        previous = b
    onset[~active] = 0
    nuclei = np.zeros(len(loud))
    indices = signal.find_peaks(onset, height=.28, distance=6)[0]
    nuclei[indices] = 1
    # The cumulative activity clock stops through long instrumental rests.
    voiced = ndi.uniform_filter1d(active.astype(float),5)
    beat = ndi.gaussian_filter1d(nuclei,2)
    rhythm = beat * (active.sum() / max(1,len(indices)))
    mass = np.r_[0., np.cumsum(.78*voiced+.22*rhythm)]
    mel -= mel.mean(0)
    mel -= mel.mean(1)[:,None]
    mel /= np.maximum(np.linalg.norm(mel,axis=1)[:,None],1e-5)
    mel[db < threshold-8] = 0
    return Evidence(duration,active,onset,mass,mel)


def repeated_block(texts):
    """Longest repeated passage with at least two distinct lines, not isolated refrains."""
    groups = defaultdict(list)
    for i,t in enumerate(texts):
        groups[t].append(i)
    best, score = None, 0
    for group in groups.values():
        if not 2 <= len(group) <= 12:
            continue
        limit = min(len(texts)-group[-1], min(np.diff(group)), 24)
        length = 1
        while length < limit and len({texts[i+length] for i in group}) == 1:
            length += 1
        if length >= 2 and len(set(texts[group[0]:group[0]+length])) >= 2:
            value = length * (len(group)-1)
            if value > score:
                best, score = (group,length), value
    return best


def repeat_anchors(ev, texts):
    """Match repeated input spans to high local spectral recurrence at plausible lags."""
    block = repeated_block(texts)
    if not block or len(ev.active) > 60*60*FPS:
        return {}
    starts, length = block
    active_frames = np.flatnonzero(ev.active)
    if len(active_frames)<FPS*2:
        return {}
    first, last = active_frames[[0,-1]]
    interval = (last-first+1)/len(texts)
    f = ev.fingerprints
    # Global autocorrelation supplies possible repeat lags, never a transcript.
    corr = np.zeros(len(f))
    for col in range(0,f.shape[1],8):
        buf = f[:,col:col+8]
        corr += signal.fftconvolve(buf,buf[::-1],axes=0)[len(f)-1:].sum(axis=1)
    lags = [0]
    for i,j in zip(starts,starts[1:]):
        expected = (j-i)*interval
        # Long instrumental breaks and non-lexical codas can greatly inflate
        # seconds per line. Prefer a nearby peak but allow much better evidence
        # outside the former narrow window.
        radius = max(FPS,round(expected*.4))
        left,right = max(FPS,round(expected)-radius), min(len(f),round(expected)+radius)
        if right <= left:
            return {}
        distance = abs(np.arange(left,right)-expected)/max(FPS,expected)
        lag = left + int(np.argmax(corr[left:right]*(1-.8*distance)))
        if corr[lag] < .035*length*interval:
            return {}
        lags.append(lags[-1]+lag)
    n = len(f)-lags[-1]-4
    width = max(FPS,round(min(14*FPS,length*interval*.64)))
    if n <= width:
        return {}
    sim = np.zeros(n)
    for lag in lags[1:]:
        best = np.zeros(n)
        for d in range(-3,4):
            np.maximum(best,np.einsum("ij,ij->i",f[:n],f[lag+d:lag+d+n]),out=best)
        sim += best/(len(lags)-1)
    support = np.convolve(sim,np.ones(width)/width,mode="valid")
    expected = first + starts[0]*interval
    prior = np.abs(np.arange(len(support))-expected) / max(interval*3,(last-first)*.2)
    q = int(np.argmax(support-.10*prior))
    if support[q] < .52 or prior[q] > 1.5:
        return {}
    # Walk back to the beginning of the repeated sound, then prefer a local attack.
    smooth = ndi.uniform_filter1d(sim,FPS)
    pos = q+width//2
    while pos > max(0,q-round(1.5*interval)) and smooth[pos-1] >= .42:
        pos -= 1
    out = {}
    for index,lag in zip(starts,lags):
        pivot = pos + lag
        a,b = max(0,pivot-round(.8*FPS)), min(len(f),pivot+round(.8*FPS))
        if not ev.active[a:b].any():
            return {}
        scores = ev.onset[a:b] - np.abs(np.arange(a,b)-pivot)/FPS
        scores[~ev.active[a:b]] = -np.inf
        out[index] = (a + int(np.argmax(scores)))/FPS
    # Never discard many lines of sustained opening activity to make a later
    # repetition fit the first line.
    if 0 in out and ev.mass[ev.frame(out[0])]>max(2./len(texts),.05)*ev.mass[-1]:
        return {}
    _next_section(ev,texts,out)
    return out


def _next_section(ev,texts,anchors):
    """Locate an actual entry after two largely repeated stanzas and a long rest."""
    i,j = sorted(anchors)[-2:]
    n = j-i
    if n<4 or j+n>=len(texts):
        return
    matches = sum(texts[i+k]==texts[j+k] for k in range(n))
    if matches < .65*n:
        return
    lag = anchors[j]-anchors[i]
    if lag<8 or ev.voiced(anchors[j]-2.,anchors[j]-.1)>.1:
        return
    expected = anchors[j]+lag
    near = []
    for a,_ in runs(ev.active):
        t = float(a)/FPS
        if abs(t-expected)>min(6.,.12*lag):
            continue
        if ev.voiced(t-2.,t-.1)<.1 and ev.voiced(t,t+1.5)>.45:
            near.append(t)
    if near:
        anchors[j+n] = min(near,key=lambda t:abs(t-expected))


def phrase_pulse(ev, repeats):
    """Small bonus for a regular phrase pulse, only when separate attacks corroborate it."""
    if len(repeats)<2:
        return ev
    keys = sorted(repeats)
    interval = np.diff([repeats[i] for i in keys]) / np.diff(keys)
    if min(interval)<1.3 or max(interval)>14 or np.ptp(interval)>.15*np.mean(interval):
        return ev
    peaks = signal.find_peaks(ev.onset,distance=9,height=1.75)[0]
    if len(peaks)<8:
        return ev
    nominal = round(np.median(interval)*FPS)
    tolerance = max(2,round(nominal*.018))
    candidates = []
    for period in range(nominal-tolerance,nominal+tolerance+1):
        counts = np.bincount(peaks%period,weights=ev.onset[peaks],minlength=period)
        phase = np.argmax(ndi.gaussian_filter1d(counts,.035*period,mode="wrap"))
        d = (peaks-phase+period/2)%period-period/2
        candidates.append((int((abs(d)<.06*period).sum()),period,phase))
    count,period,phase = max(candidates)
    if count < max(7,len(peaks)*.32):
        return ev
    d = (np.arange(len(ev.active))-phase+period/2)%period-period/2
    pulse = 1.65*np.exp(-.5*(d/(.067*period))**2)
    return Evidence(ev.duration,ev.active,ev.onset+pulse,ev.mass,ev.fingerprints)


def regular_entries(ev, base):
    """Measure local phrase periods from runs of three real, distinct attacks."""
    periods = {}
    for i in range(len(base)-2):
        a,b,c = base[i:i+3]
        period = (c-a)/2
        if not 1.25<=period<=12 or abs((c-b)-(b-a))>min(.10,.025*period):
            continue
        peaks = [ev.onset[ev.frame(t)] for t in (a,b,c)]
        if min(peaks)<1.25 or sum(p>=2.25 for p in peaks)<2:
            continue
        for j in range(i,i+3):
            periods[j] = period
    return periods


def final_section(ev, base, repeats, periods):
    """Estimate an unmatched short coda between measured attacks, avoiding a later vocalise."""
    if not periods or len(repeats)<3:
        return None
    index = max(repeats)
    count = len(base)-index
    start = base[index]
    if not 3<=count<=8 or ev.voiced(start-2.,start-.1)>.1:
        return None
    # Require the same pace in two separate preceding groups, a strong final
    # attack, and activity at every proposed entry. A long outro alone is not
    # evidence for stretching the remaining text across it.
    options = []
    for i,p in periods.items():
        if i>=index:
            continue
        support = [j for j,q in periods.items() if j<index and abs(q-p)<.04*p]
        if max(support)-min(support)<5:
            continue
        target = start+(count-1)*p
        if target>=ev.duration:
            continue
        radius = min(.25,.05*p)
        a,b = ev.frame(target-radius),ev.frame(target+radius)
        k = a+int(np.argmax(ev.onset[a:b+1]))
        if ev.onset[k]<1.9:
            continue
        interval = (k/FPS-start)/(count-1)
        entries = [start+j*interval for j in range(1,count)]
        if any(ev.voiced(t,t+.4)<.5 for t in entries):
            continue
        options.append((len(support),float(ev.onset[k]),entries,interval))
    if not options:
        return None
    _,_,entries,period = max(options)
    base[index+1:] = [round(t,4) for t in entries]
    return min(ev.duration,base[-1]+1.5*period)


def _path(ev, start, stop, weights, grid):
    """Choose one boundary per supplied line between two immutable anchors."""
    count = len(weights)
    if count == 1:
        return [start]
    left, right = ev.frame(start), min(len(ev.active),round(stop*FPS))
    mass = ev.mass
    length = mass[right] - mass[left]
    if length < count*2 or stop-start < count*.065:
        raise ValueError("insufficient activity")
    # Moderate duration variation, so sustained vowels can outlast longer phrases.
    # Within a full stanza bounded by an interlude, verse and refrain can
    # change pace substantially. Let local pauses outweigh a global progress prior.
    stanza = count>=8 and right-left>FPS*8 and ev.active[right-2*FPS:right-4].mean()<.1
    share = weights**.8 if stanza else np.sqrt(weights)
    width = length * share / share.sum()
    expected = mass[left] + np.cumsum(width)
    step = length/count
    allowed = grid[(grid > left) & (grid < right)]
    positions, links = [np.array([left])], []
    score = np.zeros(1)
    for i in range(1,count+1):
        if i == count:
            cur = np.array([right])
            local = 0.
        else:
            radius = step * min(6.,1.6+.08*count)
            lo,hi = np.searchsorted(mass[allowed], [expected[i-1]-radius, expected[i-1]+radius])
            cur = allowed[lo:hi]
            if not len(cur):
                raise ValueError("no boundary")
            # The activity clock ignores long interludes. Prefer attacks after pauses.
            rel = (mass[cur]-expected[i-1])/step
            local = 1.05*ev.onset[cur] - (.1 if stanza else .55)*rel**2
            if len(cur)>180:
                idx = np.sort(np.argpartition(local,-180)[-180:])
                cur, local = cur[idx], local[idx]
        prev = positions[-1]
        elapsed = mass[cur,None] - mass[prev]
        ratio = np.maximum(elapsed/width[i-1],1e-6)
        transition = score - 3.*np.log(ratio)**2
        transition[(elapsed < 1.5) | (cur[:,None] <= prev+2)] = -np.inf
        back = transition.argmax(axis=1)
        score = transition[np.arange(len(cur)),back] + local
        positions.append(cur)
        links.append(back)
    if not np.isfinite(score[0]):
        raise ValueError("no path")
    j, path = 0, []
    for i in range(count-1,0,-1):
        j = links[i][j]
        path.append(int(positions[i][j])/FPS)
    return [start, *reversed(path)]


def estimate(ev, weights, anchors):
    """Dynamic programming over active frames, including optional trusted starts."""
    n = len(weights)
    voiced = np.flatnonzero(ev.active)
    if not len(voiced):
        if len(anchors) == n:
            return [anchors[i] for i in range(n)]
        raise ValueError("silent")
    fixed = dict(anchors)
    fixed.setdefault(0,int(voiced[0])/FPS)
    fixed[n] = max(min(ev.duration,(int(voiced[-1])+1)/FPS), max(fixed.values()))
    peaks = signal.find_peaks(ev.onset,distance=3)[0]
    grid = np.union1d(voiced[::4], np.r_[peaks,runs(ev.active)[:,0]])
    grid = grid[ev.active[grid]]
    times = []
    keys = sorted(fixed)
    for i,j in zip(keys,keys[1:]):
        times.extend(_path(ev,fixed[i],fixed[j],weights[i:j],grid))
    return times


def voiced_end(ev, start, end):
    """Trim a trailing rest without extending activity across an instrumental break."""
    a,b = ev.frame(start),min(len(ev.active),round(end*FPS))
    indices = np.flatnonzero(ev.active[a:b])
    if not len(indices):
        return end
    last = (a+int(indices[-1])+1)/FPS
    return min(end,last+.06) if end-last>.14 else end
