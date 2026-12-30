"""Offline validation with generated inputs and no model weights."""
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np
from scipy.io import wavfile

from .__main__ import FILES, RATE, decode, publish, run
from .kim_spec import WORK


class SeparationTests(unittest.TestCase):
    def setUp(self):
        work = WORK
        work.mkdir(parents=True, exist_ok=True)
        temp = TemporaryDirectory(dir=work)
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.dest = self.directory / "out"
        self.dest.mkdir()

    def test_same_input_output_is_rejected(self):
        source = self.dest / FILES[0]
        source.write_bytes(b"original")
        with self.assertRaises(ValueError):
            run(source, self.dest)
        self.assertEqual(source.read_bytes(), b"original")

    def test_rollback_and_marker_order(self):
        for name in FILES:
            (self.dest / name).write_bytes(b"old")
            (self.directory / name).write_bytes(b"new")
        original_replace = os.replace
        marker = self.dest / FILES[-1]

        def fail_second(src, dst):
            if src == self.directory / FILES[1]:
                self.assertFalse(marker.exists())
                self.assertEqual((self.dest / FILES[0]).read_bytes(), b"new")
                raise PermissionError("second stem locked")
            original_replace(src, dst)

        with patch("os.replace", side_effect=fail_second), self.assertRaises(PermissionError):
            publish(self.directory, self.dest)
        for name in FILES:
            self.assertEqual((self.dest / name).read_bytes(), b"old")

    def test_decode_failure(self):
        bad = self.directory / "bad[0].wav"
        bad.write_bytes(b"invalid")
        with self.assertRaises(subprocess.CalledProcessError):
            run(bad, self.dest)
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_decode_preserves_frames(self):
        source = self.directory / "合成 [01].wav"
        x = np.zeros((RATE + 37, 2), dtype="f4")
        x[30, 0] = .125
        x[120, 1] = -.125
        wavfile.write(source, RATE, x)
        audio, _ = decode(source)
        np.testing.assert_array_equal(audio, x)
