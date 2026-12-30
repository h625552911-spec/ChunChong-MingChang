"""Failure paths and data integrity. Uses only private generated fixtures."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import soundfile as sf

from .common import RATE, STEMS, TEST_WORK, atomic_json, read_stereo, sha256
from .levels import CEILING, apply_gain, peaks4
from .melody import extract
from .pitch import MANIFEST, OLD_PRESET, PRESET, transpose
from .pitch_inputs import HARMONY_MODEL, TRIO


class OfflineTests(unittest.TestCase):
    def setUp(self):
        TEST_WORK.mkdir(parents=True, exist_ok=True)
        temp = tempfile.TemporaryDirectory(dir=TEST_WORK, prefix="只读 输入 [1] ")
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.audio = np.zeros((9600, 2), dtype="float32")

    def test_missing_bad_range_or_fractional_key(self):
        for key in ["-3", "7", "0.5"]:
            proc = subprocess.run([sys.executable, "-B", "-X", "utf8", "-m", "dsp", "pitch", "--dir", str(self.folder),
                                   "--semitones", key], capture_output=True)
            self.assertNotEqual(0, proc.returncode)
            self.assertTrue(proc.stderr)
            self.assertFalse(proc.stdout)
        self.assertFalse((self.folder / "pitch").exists())

    def test_mismatch_or_bad_format(self):
        sf.write(self.folder / STEMS[0], self.audio, RATE, subtype="PCM_24")
        for sample, rate, fmt in [(self.audio[:-1], RATE, "FLOAT"), (self.audio, 44100, "FLOAT"),
                                  (self.audio[:, 0], RATE, "PCM_24"), (self.audio, RATE, "PCM_16")]:
            sf.write(self.folder / STEMS[1], sample, rate, subtype=fmt)
            with self.assertRaises(ValueError):
                transpose(self.folder, 0)

    def test_silence_and_invalid_data(self):
        vocals = self.folder / "vocals.wav"
        sf.write(vocals, self.audio, RATE, subtype="FLOAT")
        extract(self.folder)
        output = self.folder / "melody.json"
        before = output.read_bytes()
        self.assertEqual(json.loads(before), dict(version=1, duration=0.2, notes=[], curve=[]))
        self.audio[0, 0] = np.nan
        sf.write(vocals, self.audio, RATE, subtype="FLOAT")
        with self.assertRaises(ValueError):
            extract(self.folder)
        with self.assertRaises(ValueError):
            atomic_json(output, dict(a=float("nan")))
        self.assertEqual(before, output.read_bytes())
        self.assertFalse(list(self.folder.glob("*.tmp")))


def identity(x, semitones, formant_base_hz):
    return x.copy()


class PitchTests(unittest.TestCase):
    def setUp(self):
        TEST_WORK.mkdir(parents=True, exist_ok=True)
        temp = tempfile.TemporaryDirectory(dir=TEST_WORK, prefix="缓存 [R5] ")
        self.addCleanup(temp.cleanup)
        self.d = Path(temp.name)
        self.h = self.d/"harmony"
        self.target = self.d/"pitch"/"3"
        self.n = RATE + 7
        t = np.arange(self.n)/RATE
        x = np.column_stack((np.sin(t*2*np.pi*220), np.sin(t*2*np.pi*330))).astype("f4")
        self.tracks = {"instrumental.wav":x*.15, "vocals.wav":x*.3}
        for name, track in self.tracks.items():
            sf.write(self.d/name,track,RATE,subtype="FLOAT")
        self.sep = {"frames":self.n, "stems":{Path(n).stem:{"sha256":sha256(self.d/n)} for n in STEMS}}
        atomic_json(self.d/"separation.json", self.sep)
        mock = patch("dsp.pitch.shift", side_effect=identity)
        self.mock = mock.start()
        self.addCleanup(mock.stop)

    def harmony(self):
        self.h.mkdir(exist_ok=True)
        for name, gain in zip(TRIO[1:],(.75,.25)):
            sf.write(self.h/name,self.tracks["vocals.wav"]*gain,RATE,subtype="FLOAT")
        doc = {"frames":self.n, "model_sha256":HARMONY_MODEL, "playback_gain":.2,
               "input":{"sha256":sha256(self.d/"vocals.wav"),
                        "instrumental_sha256":sha256(self.d/"instrumental.wav"),
                        "separation_json_sha256":sha256(self.d/"separation.json")},
               "stems":{Path(n).stem:{"sha256":sha256(self.h/n)} for n in TRIO[1:]}}
        atomic_json(self.h/"report.json",doc)
        return doc

    def melody(self, midi):
        atomic_json(self.d/"melody.json", {"version":1,"duration":self.n/RATE,"notes":[
            {"start":0.0,"end":.1,"midi":50},{"start":.1,"end":.8,"midi":midi},
            {"start":.9,"end":1.,"midi":51}],"curve":[]})

    def doc(self):
        return json.loads((self.target/MANIFEST).read_bytes())

    def snapshot(self):
        return {p.name:(sha256(p),p.stat().st_mtime_ns) for p in self.target.iterdir()}

    def test_bypass_dual_to_trio_register_and_gain(self):
        self.assertEqual(transpose(self.d,0)["status"],"bypass")
        self.assertFalse(self.target.parent.exists())
        transpose(self.d,3)
        self.assertEqual(self.doc()["input"]["formant_method"],"default")
        self.assertEqual(set(self.doc()["outputs"]),set(STEMS))
        self.assertEqual([c.kwargs["formant_base_hz"] for c in self.mock.call_args_list],[0,220])
        before = self.snapshot()
        self.assertEqual(transpose(self.d,3)["status"],"cached")
        self.assertEqual(self.snapshot(),before)
        self.harmony()
        for midi,hz in [(64,330),(57,220)]:
            self.mock.reset_mock()
            self.melody(midi)
            self.assertEqual(transpose(self.d,3)["status"],"rendered")
            doc = self.doc()
            self.assertEqual(doc["input"]["preset"],PRESET)
            self.assertEqual(doc["input"]["harmony_sha256"],sha256(self.h/"report.json"))
            self.assertEqual(doc["input"]["melody_sha256"],sha256(self.d/"melody.json"))
            self.assertEqual(doc["input"]["formant_base_hz"],hz)
            self.assertEqual([c.kwargs["formant_base_hz"] for c in self.mock.call_args_list],[0,hz,hz])
            self.assertEqual(set(self.snapshot()),{*TRIO,MANIFEST})
            self.assertEqual(set(doc["input"]["sha256"]),set(TRIO))
            self.assertEqual(set(doc["outputs"]),set(TRIO))
            self.assertAlmostEqual(doc["instrumental_lufs"],-19.9,places=3)
            self.assertEqual(len(doc["peaks_4x"]),7)
            for name in TRIO:
                src = (self.d if name==TRIO[0] else self.h)/name
                self.assertEqual(doc["input"]["sha256"][name],sha256(src))
                self.assertEqual(doc["outputs"][name],sha256(self.target/name))
                gain = np.float32(10**(doc["gain_db"]/20))
                np.testing.assert_array_equal(read_stereo(src)*gain,read_stereo(self.target/name))
        self.assertEqual(transpose(self.d,3)["status"],"cached")

    def test_invalid_or_partial_harmony_never_silently_uses_dual_cache(self):
        transpose(self.d,3)
        previous = self.snapshot()
        self.h.mkdir()
        with self.assertRaises(ValueError):
            transpose(self.d,3)
        good = self.harmony()
        for bad in ({"frames":1}, {"model_sha256":"x"}, {"playback_gain":True},
                    {"playback_gain":0}, {"playback_gain":1.1}, {"manifest_sha256":"wrong"},
                    {"input":{**good["input"],"sha256":"x"}},
                    {"input":{**good["input"],"instrumental_sha256":"x"}},
                    {"input":{**good["input"],"separation_json_sha256":"x"}}):
            atomic_json(self.h/"report.json",{**good,**bad})
            with self.assertRaises(ValueError):
                transpose(self.d,3)
        atomic_json(self.h/"report.json",good)
        sf.write(self.h/"lead.wav", self.tracks["vocals.wav"],RATE,subtype="FLOAT")
        with self.assertRaises(ValueError):
            transpose(self.d,3)
        good["stems"]["lead"]["sha256"] = sha256(self.h/"lead.wav")
        atomic_json(self.h/"report.json",good)
        with self.assertRaisesRegex(ValueError,"复原"):
            transpose(self.d,3)
        self.assertEqual(self.snapshot(),previous)

    def test_report_change_r3_and_corrupt_output_are_cache_misses(self):
        transpose(self.d,3)
        old = self.doc()
        old["input"]["preset"] = OLD_PRESET
        old.pop("manifest_data_sha256")
        atomic_json(self.target/MANIFEST,old)
        self.assertEqual(transpose(self.d,3)["status"],"rendered")
        good = self.harmony()
        transpose(self.d,3)
        atomic_json(self.h/"report.json",{**good,"playback_gain":.4})
        self.assertEqual(transpose(self.d,3)["status"],"rendered")
        (self.target/TRIO[1]).write_bytes(b"damaged")
        self.assertEqual(transpose(self.d,3)["status"],"rendered")
        self.assertEqual(transpose(self.d,3)["status"],"cached")
        self.assertEqual(len(list(self.target.parent.glob(".3.previous-*"))),1)

    def test_unknown_files_never_replaced(self):
        transpose(self.d,3)
        for filename in ("keep.txt", MANIFEST):
            (self.target/filename).write_bytes(b"unrecognized")
            previous = self.snapshot()
            with self.assertRaises(ValueError):
                transpose(self.d,3)
            self.assertEqual(previous,self.snapshot())
            if filename != MANIFEST:
                (self.target/filename).unlink()

    def test_publication_rollback_restores_complete_previous_pair(self):
        transpose(self.d,3)
        self.harmony()
        previous = self.snapshot()
        rename = Path.rename
        def fail_once(path,dest):
            if path.name == "ready":
                raise PermissionError("locked")
            return rename(path,dest)
        with patch.object(Path,"rename",fail_once), self.assertRaises(PermissionError):
            transpose(self.d,3)
        self.assertEqual(self.snapshot(),previous)

    def test_if_windows_also_blocks_rollback_keep_a_complete_backup(self):
        transpose(self.d,3)
        previous = self.snapshot()
        self.harmony()
        with patch.object(Path, "rename", side_effect=PermissionError("busy")), \
                self.assertRaisesRegex(RuntimeError, "完整旧目录"):
            transpose(self.d,3)
        self.assertFalse(self.target.exists())
        saved, = self.target.parent.glob(".3.previous-*")
        self.assertEqual({p.name: (sha256(p), p.stat().st_mtime_ns) for p in saved.iterdir()}, previous)

    def test_gain_tampering_and_new_melody_invalidate_cached_pair(self):
        transpose(self.d,3)
        doc = self.doc()
        doc["gain_db"] = -90.
        atomic_json(self.target/MANIFEST,doc)
        self.assertEqual(transpose(self.d,3)["status"], "rendered")
        self.assertNotEqual(self.doc()["gain_db"], -90.)
        self.melody(57)  # Same Hz as the default, but now bound to an actual melody.
        self.assertEqual(transpose(self.d,3)["status"], "rendered")
        self.assertEqual(self.doc()["input"]["formant_method"], "duration-weighted-median-midi")

    def test_invalid_native_data_or_source_race_cannot_publish(self):
        for bad in (lambda x,*a,**kw:x[:-1], lambda x,*a,**kw:x.astype("f8"),
                    lambda x,*a,**kw:np.full_like(x,np.nan)):
            self.mock.side_effect = bad
            with self.assertRaises(ValueError):
                transpose(self.d,3)
            self.assertFalse(self.target.exists())
        self.mock.side_effect = ImportError("native unavailable")
        with self.assertRaises(ImportError):
            transpose(self.d,3)
        def changed(x,*args,**kwargs):
            self.melody(64)
            return x
        self.mock.side_effect = changed
        with self.assertRaisesRegex(RuntimeError,"变化"):
            transpose(self.d,3)
        self.assertFalse(self.target.exists())

    def test_no_boost_or_gate_failure_and_all_seven_combinations(self):
        x = np.zeros((RATE//2,2),dtype="f4")
        x[4000:8000] = .00001
        self.assertEqual(apply_gain({"instrumental.wav":x})["gain_db"],0.)
        for mask in range(1,8):
            tracks = {n:np.zeros_like(x) for n in TRIO}
            for i,name in enumerate(TRIO):
                if (1<<i)&mask:
                    tracks[name][1000] = 1.25
                else:
                    tracks[name][1000] = -.4
            levels = apply_gain(tracks)
            self.assertLess(levels["gain_db"],0.)
            actual = peaks4(tracks)
            self.assertEqual(len(actual),7)
            self.assertLessEqual(max(actual.values()),CEILING)


if __name__ == "__main__":
    unittest.main()
