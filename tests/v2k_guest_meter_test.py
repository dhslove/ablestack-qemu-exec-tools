# Copyright 2027 ABLECLOUD. Licensed under the Apache License, Version 2.0.
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib/v2k"))
import guest_configuration_meter as meter


class Meter(unittest.TestCase):
    def test_only_completed_payloads(self):
        writes = meter.Writes()
        for i in (1, 2):
            self.assertEqual(writes.feed(f"connection={i} Write id=3 offset=0x0 count=0x1000 fua=0 ...\n".encode()), 0)
        self.assertEqual(writes.feed(b"connection=2 ...Write id=3 return=-1\nconnection=1 ...Wri"), 0)
        self.assertEqual(writes.feed(b"te id=3 return=0\n"), 4096)
        self.assertEqual(writes.feed(b"connection=1 ...Write id=3 return=0\nconnection=1 ...Zero id=3 return=0\n"), 4096)

    def test_rate_and_attempt_reset(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with patch.object(meter.time, "monotonic_ns", side_effect=[0, 2000000000]):
                meter.Samples(root, 0, 1).publish(8192, True)
            self.assertEqual(meter.summary(root)["bytespersecond"], 4096)
            meter.Samples(root, 0, 2).publish(512, False)
            meter.Samples(root, 1, 1).publish(128, False)
            self.assertEqual(meter.summary(root)["bytes"], 640)
            self.assertIsNone(meter.summary(root)["bytespersecond"])
