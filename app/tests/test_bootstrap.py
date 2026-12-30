# SPDX-License-Identifier: MPL-2.0
"""Portable shutdown tests. No real process, user state, socket or device is used."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch


def load_bootstrap():
    root = Path(__file__).resolve().parents[2]
    path = root / "packaging/bootstrap.py"
    if not path.is_file():
        path = root / "bootstrap.py"
    spec = importlib.util.spec_from_file_location("portable_bootstrap_tested", path)
    module = importlib.util.module_from_spec(spec)
    # Tests mock the process lock and can also run on non-Windows CI hosts.
    with patch.dict(sys.modules, {"msvcrt": Mock()}):
        spec.loader.exec_module(module)
    return module


class PortableShutdown(unittest.TestCase):
    nonce = "a" * 32
    other = "b" * 32

    def setUp(self):
        self.app = load_bootstrap()
        self.app.time = Mock()
        self.app.time.monotonic.return_value = 0
        self.app.running = Mock()
        self.app.print = Mock()
        self.server = Mock()
        self.done = Mock()
        self.done.is_set.return_value = False
        self.app.STOP = Mock()

    def watch(self, *reads):
        self.app.STOP.read_text.side_effect = reads
        self.done.wait.side_effect = [False] * len(reads) + [True]
        self.app.watch(self.server, self.nonce, self.done)

    def test_watch_retries_transient_failures_and_signals_once(self):
        self.watch(PermissionError(), FileNotFoundError(), self.other,
                   UnicodeError(), PermissionError(), self.nonce, self.nonce)
        self.server.request_shutdown.assert_called_once_with()
        self.assertEqual(self.app.STOP.read_text.call_count, 6)

    def test_watch_ignores_foreign_or_invalid_flags(self):
        self.watch(self.other, "", self.nonce + "\n", PermissionError())
        self.server.request_shutdown.assert_not_called()

    def test_watch_stops_when_already_draining(self):
        self.done.is_set.return_value = True
        self.watch(self.nonce)
        self.server.request_shutdown.assert_not_called()

    def test_atomic_retries_replace_without_truncating_previous_flag(self):
        with tempfile.TemporaryDirectory() as folder:
            flag = Path(folder) / "stop.flag"
            flag.write_text(self.other, "utf-8")
            replace = os.replace
            attempts = []

            def busy_once(src, dst):
                attempts.append(dst)
                self.assertEqual(flag.read_text("utf-8"), self.other)
                if len(attempts) == 1:
                    raise PermissionError()
                replace(src, dst)

            with patch.object(self.app.os, "replace", busy_once):
                self.app.atomic(flag, self.nonce)
            self.assertEqual(attempts, [flag, flag])
            self.assertEqual(flag.read_text("utf-8"), self.nonce)
            self.assertEqual(list(Path(folder).iterdir()), [flag])

    def test_stop_retries_both_records_and_waits_for_instance_release(self):
        record = json.dumps(dict(port=10000, pid=42, nonce=self.nonce))
        self.app.running.side_effect = [True, True, True, False]
        self.app.atomic = Mock()
        with patch.object(Path, "read_text", side_effect=[PermissionError(), record,
                                                         PermissionError(), record]):
            self.app.stop()
        self.app.atomic.assert_called_once_with(self.app.STOP, self.nonce)
        self.assertEqual(self.app.running.call_count, 4)

    def test_stop_does_not_signal_mismatched_ownership(self):
        active = json.dumps(dict(port=10000, pid=42, nonce=self.nonce))
        self.app.atomic = Mock()
        for pid, nonce in ((42, self.other), (41, self.nonce)):
            self.app.running.side_effect = [True, False]
            owner = json.dumps(dict(pid=pid, nonce=nonce))
            with patch.object(Path, "read_text", side_effect=[active, owner]):
                self.app.stop()
        self.app.atomic.assert_not_called()

    def test_repeated_stop_during_shutdown_only_waits(self):
        self.app.current = Mock(side_effect=[dict(nonce=self.nonce), None])
        self.app.STOP.read_text.return_value = self.nonce
        self.app.atomic = Mock()
        self.app.running.side_effect = [True, True, False, True, False, False]
        self.app.stop()  # flag already posted
        self.app.stop()  # active record removed while draining
        self.app.stop()  # already stopped
        self.app.atomic.assert_not_called()
        self.assertEqual(self.app.running.call_count, 6)


if __name__ == "__main__":
    unittest.main()
