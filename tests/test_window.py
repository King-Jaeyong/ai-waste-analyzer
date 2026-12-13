import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from analyzer import analyze, main, moment

class WindowTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.since=moment("2026-11-10T00:00:00+08:00")
        self.until=moment("2026-12-07T00:00:00+08:00")

    def put(self,name,rows):
        (self.root/name).write_text("".join(json.dumps(x)+"\n" for x in rows),encoding="utf-8")

    def row(self,ts,sid="s"):
        return {"timestamp":ts,"sessionId":sid,"type":"user"}

    def run_report(self):
        return analyze([("claude",self.root)],since=self.since,until=self.until)

    def test_boundary_timezone_equivalence(self):
        self.put("in.jsonl",[self.row("2026-11-09T16:00:00Z")])
        self.put("out.jsonl",[self.row("2026-12-06T16:00:00Z","out")])
        r=self.run_report()
        self.assertEqual(r["session_count"],1)
        self.assertEqual(r["quality"]["outside_window_files"],1)

    def test_crossing_session_excluded_as_whole(self):
        self.put("cross.jsonl",[self.row("2026-11-10T12:00:00+08:00"),self.row("2026-12-07T00:00:00+08:00")])
        self.assertEqual(self.run_report()["session_count"],0)

    def test_missing_timestamp_not_assigned_to_window(self):
        self.put("unknown.jsonl",[{"sessionId":"unknown"}])
        r=self.run_report()
        self.assertEqual(r["session_count"],0)
        self.assertEqual(r["quality"]["window_unverifiable_files"],1)

    def test_codex_crossing_cumulative_not_allocated(self):
        self.put("x.jsonl",[{"timestamp":ts,"type":"event_msg","payload":{"type":"token_count","info":{"total_token_usage":{"input_tokens":n,"output_tokens":0,"total_tokens":n}}}} for ts,n in [("2026-11-09T00:00:00Z",100),("2026-11-11T00:00:00Z",200)]])
        self.assertEqual(analyze([("codex",self.root)],since=self.since,until=self.until)["session_count"],0)

    def test_cli_applies_window(self):
        self.put("out.jsonl",[self.row("2026-12-08T00:00:00Z")])
        dest=self.root/"report"
        with contextlib.redirect_stdout(io.StringIO()):
            code=main(["--claude",str(self.root),"--output",str(dest),"--since","2026-11-10T00:00:00+08:00","--until","2026-12-07T00:00:00+08:00"])
        self.assertEqual(code,0)
        self.assertEqual(json.loads((dest/"report.json").read_text())["session_count"],0)

    def test_cli_invalid_bounds(self):
        for bounds in [("2026-11-10","2026-12-07T00:00:00Z"),("2026-12-08T00:00:00Z","2026-12-07T00:00:00Z")]:
            with self.subTest(bounds=bounds),contextlib.redirect_stderr(io.StringIO()),self.assertRaises(SystemExit) as exc:
                main(["--output",str(self.root/"out"),"--since",bounds[0],"--until",bounds[1]])
            self.assertEqual(exc.exception.code,2)

    def test_malformed_row_excludes_whole_scoped_transcript(self):
        self.put("broken.jsonl",[self.row("2026-11-11T00:00:00Z")])
        with (self.root/"broken.jsonl").open("a",encoding="utf-8") as f:
            f.write('{"timestamp":\n')
        r=self.run_report()
        self.assertEqual(r["session_count"],0)
        self.assertEqual(r["quality"]["window_unverifiable_files"],1)
        self.assertEqual(r["quality"]["window_invalid_rows"],1)

    def test_non_object_row_excludes_whole_scoped_transcript(self):
        self.put("nonobject.jsonl",[self.row("2026-11-11T00:00:00Z"),["unknown timestamp"]])
        r=self.run_report()
        self.assertEqual(r["session_count"],0)
        self.assertEqual(r["quality"]["window_unverifiable_files"],1)

    def test_unscoped_malformed_row_still_reports_partial_coverage(self):
        self.put("partial.jsonl",[self.row("2026-11-11T00:00:00Z"),42])
        r=analyze([("claude",self.root)])
        self.assertEqual(r["session_count"],1)
        self.assertEqual(r["quality"]["invalid_rows"],1)
