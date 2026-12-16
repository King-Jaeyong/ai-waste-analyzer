import contextlib
import io
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ai_waste_analyzer.agentops import main
from ai_waste_analyzer.guard import GuardError, project_key, project_state, recover_job, run_job
from ai_waste_analyzer.planner import make_plan, validate_plan


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.state = self.root / "state"

    def run_job(self, command, **kwargs):
        return run_job(self.state, self.root, "job", command, **kwargs)

    def test_foreground_command_creates_artifact_and_completed_task_is_blocked(self):
        command = [sys.executable, "-c", "from pathlib import Path; Path('done').write_text('yes')"]
        self.assertEqual(self.run_job(command, expect_file="done")["attempts"], 1)
        self.assertEqual((self.root / "done").read_text(), "yes")
        with self.assertRaisesRegex(GuardError, "already completed"):
            self.run_job(command)
        self.assertEqual(self.run_job(command, rerun=True)["status"], "complete")

    def test_existing_unchanged_artifact_does_not_satisfy_completion(self):
        (self.root / "done").write_text("previous", encoding="utf-8")
        with self.assertRaisesRegex(GuardError, "did not create or update"):
            self.run_job([sys.executable, "-c", "pass"], expect_file="done")

    def test_repeat_failure_is_cut_off_before_third_attempt(self):
        with patch("ai_waste_analyzer.guard.subprocess.run") as child:
            child.return_value = subprocess.CompletedProcess([], 7)
            with self.assertRaisesRegex(GuardError, "same failure twice"):
                self.run_job(["example"], retries=2)
        self.assertEqual(child.call_count, 2)

    def test_interrupt_requires_explicit_recovery_and_blocks_other_tasks(self):
        with patch("ai_waste_analyzer.guard.subprocess.run", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.run_job(["example"])
        with self.assertRaisesRegex(GuardError, "was interrupted"):
            run_job(self.state, self.root, "other", [sys.executable, "-c", "pass"])
        self.assertEqual(recover_job(self.state, self.root, "job")["status"], "interrupted")
        self.assertEqual(self.run_job([sys.executable, "-c", "pass"])["status"], "complete")

    def test_workspace_lock_blocks_a_different_process(self):
        repo = Path(__file__).resolve().parents[1]
        with project_state(self.state, self.root):
            result = subprocess.run(
                [sys.executable, "-m", "ai_waste_analyzer.agentops", "run",
                 "--state-dir", str(self.state), "--workspace", str(self.root),
                 "--task", "another", "--", sys.executable, "-c", "pass"],
                cwd=repo, capture_output=True, text=True, check=False, timeout=20,
            )
        self.assertEqual(result.returncode, 1)
        self.assertIn("holds the workspace lock", result.stderr)
        with contextlib.closing(sqlite3.connect(self.state / (project_key(self.root) + ".sqlite3"))) as database:
            self.assertEqual(database.execute("SELECT count(*) FROM jobs").fetchone(), (0,))


class PlannerTests(unittest.TestCase):
    def test_file_edit_starts_at_the_requested_page(self):
        with tempfile.TemporaryDirectory() as root:
            plan = make_plan("file-edit", root, "cover", ["paper.pdf"], page=1)
            self.assertIn("page 1", plan["steps"][0])
            self.assertEqual(validate_plan(plan), plan)
            self.assertIsNone(plan["command"])
            with self.assertRaisesRegex(GuardError, "inside the workspace"):
                make_plan("file-edit", root, "cover", ["../paper.pdf"], page=1)

    def test_plan_cannot_inject_a_different_command(self):
        with tempfile.TemporaryDirectory() as root:
            plan = make_plan("status-check", root, "status")
            self.assertEqual(plan["command"], ["git", "status", "--short"])
            plan["command"].append("--other")
            with self.assertRaisesRegex(GuardError, "differs"):
                validate_plan(plan)

    def test_log_analysis_arguments_come_from_the_validated_plan(self):
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "snapshots").mkdir()
            plan = make_plan("log-analysis", root, "review", ["snapshots"],
                             provider="codex", report="output")
            path = Path(root) / "plan.json"
            path.write_text(json.dumps(plan), encoding="utf-8")
            with patch("ai_waste_analyzer.agentops.run_job", return_value={}) as run:
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(main(["run", "--plan", str(path)]), 0)
            self.assertEqual(run.call_args.args[3], [
                sys.executable, "-m", "ai_waste_analyzer",
                "--codex", "snapshots", "--output", "output",
            ])
