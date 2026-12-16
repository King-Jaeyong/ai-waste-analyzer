import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ai_waste_analyzer.analyzer import analyze, main, write_report


class CliTests(unittest.TestCase):
    def test_bundled_demo(self):
        with tempfile.TemporaryDirectory() as temp, contextlib.redirect_stdout(io.StringIO()):
            destination = Path(temp) / "report"
            self.assertEqual(main(["--demo", "--output", str(destination)]), 0)
            report = json.loads((destination / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["session_count"], 1)
            self.assertEqual(report["thresholds"]["large_output_bytes"], 256)
            counts = {row["type"]: row["count"] for row in report["signals"]}
            self.assertEqual(counts["repeated_read"], 1)
            self.assertEqual(counts["large_text_output"], 1)
            self.assertEqual(counts["large_media_output"], 1)

    def test_existing_output_is_rejected_before_analysis(self):
        with tempfile.TemporaryDirectory() as temp, contextlib.redirect_stderr(io.StringIO()):
            destination = Path(temp)
            sentinel = destination / "report.json"
            sentinel.write_text("original", encoding="utf-8")
            with patch("ai_waste_analyzer.analyzer.analyze") as analyze_mock:
                with self.assertRaises(SystemExit) as caught:
                    main(["--demo", "--output", temp])
            self.assertEqual(caught.exception.code, 2)
            analyze_mock.assert_not_called()
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "original")

    def test_output_failure_removes_partial_report_and_can_be_retried(self):
        with tempfile.TemporaryDirectory() as temp:
            destination = Path(temp) / "report"
            report = analyze([])
            with patch("ai_waste_analyzer.analyzer.csv.DictWriter", side_effect=OSError):
                with self.assertRaises(OSError):
                    write_report(report, destination)
            self.assertFalse(destination.exists())
            write_report(report, destination)
            self.assertTrue((destination / "report.html").is_file())
