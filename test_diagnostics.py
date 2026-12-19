import json
import tempfile
import time
import unittest
from pathlib import Path

from nxbt import diagnostics


class QtDiagnosticsTests(unittest.TestCase):
    def test_records_stall_recovery_failed_phase_and_timing_summary(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "diagnostics.log"
            stop = diagnostics.start(path, "bumble")
            try:
                diagnostics.bind(2, "usb:1-2")
                diagnostics.heartbeat()
                with self.assertRaises(TimeoutError):
                    with diagnostics.phase("qt.create_session", gui=True):
                        deadline = time.monotonic() + 4
                        while "qt.stalled" not in path.read_text(encoding="utf-8"):
                            self.assertLess(time.monotonic(), deadline)
                            time.sleep(0.02)
                        raise TimeoutError("details excluded from the log")
                diagnostics.heartbeat()
                metrics = diagnostics.Window()
                metrics.begin()
                metrics.count("reports_scheduled", 2)
                metrics.count("inputs_replaced")
                metrics.maximum("dispatch_wait_ms", 120)
                metrics.flush(metrics.last + 1, "bumble.tx")

                deadline = time.monotonic() + 4
                while "qt.resumed" not in path.read_text(encoding="utf-8"):
                    self.assertLess(time.monotonic(), deadline)
                    diagnostics.heartbeat()
                    time.sleep(0.02)
            finally:
                stop()
                diagnostics.bind(None, None)

            content = path.read_text(encoding="utf-8")
            records = {row["event"]: row for row in map(json.loads, content.splitlines())}
            self.assertEqual(records["qt.stalled"]["stage"], "qt.create_session")
            self.assertEqual(records["qt.create_session.end"]["error"], "TimeoutError")
            self.assertEqual(records["bumble.tx"]["controller"], 2)
            self.assertEqual(records["bumble.tx"]["inputs_replaced"], 1)
            self.assertEqual(records["bumble.tx"]["dispatch_wait_ms"], 120)
            self.assertNotIn("details excluded", content)
