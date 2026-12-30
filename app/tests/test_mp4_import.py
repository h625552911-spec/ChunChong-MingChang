# SPDX-License-Identifier: MPL-2.0
"""Restricted MP4 imports, using only generated media and an isolated catalog."""
import io
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from app import audio, batch
from app.library import Library, MAX_UPLOAD, upload_suffix


class Mp4ImportTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.library = Library(self.root)

    def sample(self, with_audio):
        source = self.root / "合成 [01].MP4"
        command = [audio._tool("ffmpeg"), "-nostdin", "-v", "error", "-n",
                   "-f", "lavfi", "-i", "color=black:s=16x16:r=10:d=0.1"]
        if with_audio:
            # The first track is a stereo test tone. The default track is silent.
            command += ["-f", "lavfi", "-i",
                        "aevalsrc=0.125*sin(2*PI*480*t)|0.25*sin(2*PI*480*t):s=48000:d=0.1",
                        "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=0.1"]
        command += ["-map", "0:v:0", "-c:v", "mpeg4"]
        if with_audio:
            command += ["-map", "1:a:0", "-map", "2:a:0", "-c:a", "flac",
                        "-sample_fmt", "s32", "-bits_per_raw_sample:a", "24", "-strict", "-2",
                        "-disposition:a:0", "0", "-disposition:a:1", "default"]
        audio._run([*command, str(source)], timeout=30)
        return source

    def test_first_audio_track_in_mp4_with_24_bit_flac(self):
        source = self.sample(True)
        probe = audio._run([audio._tool("ffprobe"), "-v", "error", "-of", "json",
                            "-select_streams", "a", "-show_entries",
                            "stream=codec_name,sample_rate,bits_per_raw_sample:stream_disposition=default",
                            str(source)], timeout=30)
        tracks = json.loads(probe)["streams"]
        self.assertEqual([t["disposition"]["default"] for t in tracks], [0, 1])
        self.assertEqual(tracks[0]["codec_name"], "flac")
        self.assertEqual(int(tracks[0]["sample_rate"]), 48000)
        self.assertEqual(int(tracks[0]["bits_per_raw_sample"]), 24)

        raw = source.read_bytes()
        song = self.library.ingest(source.name, io.BytesIO(raw), len(raw))
        self.assertEqual(self.library.source(song).read_bytes(), raw)
        output = self.library.folder(song) / "original.wav"
        self.assertEqual(audio.wave_frames(output, float_only=True), 4800)
        wav = output.read_bytes()
        left, right = struct.unpack_from("<ff", wav, wav.index(b"data") + 8 + 25 * 8)
        self.assertAlmostEqual(left, .125, places=6)
        self.assertAlmostEqual(right, .25, places=6)
        self.assertFalse((output.parent / "cover.jpg").exists())

    def test_video_only_has_clear_error_and_leaves_no_song(self):
        source = self.sample(False)
        with source.open("rb") as stream, self.assertRaisesRegex(ValueError, "所选文件不包含音轨"):
            self.library.ingest(source.name, stream, source.stat().st_size)
        self.assertEqual(list(self.library.base.iterdir()), [])

    def test_mov_restrictions_and_duration_limit_for_probe_and_decode(self):
        for extension in (".m4a", ".mp4"):
            source = self.root / ("sample" + extension)
            with self.subTest(extension=extension), patch.object(audio, "_tool", side_effect=str), \
                    patch.object(audio, "_run", side_effect=[b'{"streams":[{"codec_type":"audio"}]}', b""]) as run, \
                    patch.object(audio, "wave_frames", return_value=3600 * 48000 + 1):
                with self.assertRaisesRegex(ValueError, "一小时"):
                    audio.decode(source, self.root)
                probe, decode = [call.args[0] for call in run.call_args_list]
                for args in (probe, decode):
                    start = args.index("-protocol_whitelist")
                    self.assertEqual(args[start:args.index("-i") + 2],
                                     ["-protocol_whitelist", "file", "-f", "mov",
                                      "-enable_drefs", "0", "-use_absolute_path", "0", "-i", str(source)])
                self.assertEqual(decode[decode.index("-map") + 1], "0:a:0")
                self.assertTrue({"-vn", "-sn", "-dn"}.issubset(decode))

    def test_upload_name_and_size_checks(self):
        self.assertEqual(upload_suffix("sample.MP4"), ".mp4")
        for name in ("../sample.mp4", "sample.mp4.exe", "sample.mp4/other.mp4"):
            with self.assertRaises(ValueError):
                upload_suffix(name)
        self.assertEqual(MAX_UPLOAD, 512 * 1024 * 1024)
        with self.assertRaisesRegex(ValueError, "512 MiB"):
            self.library.ingest("sample.mp4", io.BytesIO(), MAX_UPLOAD + 1)
        prefix = b"\x00\x00\x00\x02{}"
        self.assertEqual(batch.parse_upload(io.BytesIO(prefix), len(prefix) + MAX_UPLOAD)[1], MAX_UPLOAD)
        with self.assertRaisesRegex(ValueError, "超出大小限制"):
            batch.parse_upload(io.BytesIO(prefix), len(prefix) + MAX_UPLOAD + 1)
