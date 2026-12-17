"""Use real subprocesses with synthetic provider adapters for contention."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from ai_waste_analyzer.agent import load_task, provider_command
from ai_waste_analyzer.guard import GuardError


RUNNER = """
import sys
from ai_waste_analyzer import agentops
adapter = sys.argv[1]
stub = sys.argv[2]
agentops.provider_command = lambda *a, **kw: [sys.executable, stub, adapter]
raise SystemExit(agentops.main(sys.argv[3:]))
"""

PROVIDER = """
from pathlib import Path
import sys
import time
name = sys.argv[1]
payload = sys.stdin.buffer.read()
Path(name + ".prompt").write_bytes(payload)
if name == "claude":
    deadline = time.monotonic() + 25
    while not Path("release").exists():
        if time.monotonic() >= deadline:
            raise SystemExit(3)
        time.sleep(0.03)
"""


class RegisteredAgentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        config = self.root / ".agentops"
        config.mkdir()
        self.prompt = config / "review.md"
        self.prompt.write_bytes(b"Summarize the README.\r\n")
        (config / "tasks.json").write_text(json.dumps({
            "schema_version": 1,
            "tasks": {"readme-review": {"prompt_file": ".agentops/review.md"}},
        }), encoding="utf-8")
        self.stub = self.root / "provider_stub.py"
        self.stub.write_text(PROVIDER, encoding="utf-8")

    def command(self, provider):
        return [sys.executable, "-c", RUNNER, provider, str(self.stub),
                "agent", "readme-review", "--workspace", str(self.root),
                "--state-dir", str(self.root / "state"), "--provider", provider]

    def test_providers_share_lock_and_completed_job(self):
        with subprocess.Popen(self.command("claude"), stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE) as running:
            try:
                observed = self.root / "claude.prompt"
                deadline = time.monotonic() + 15
                while not observed.exists() and running.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.03)
                self.assertTrue(observed.exists(), "Claude test subprocess did not start")
                blocked = subprocess.run(self.command("codex"), capture_output=True, timeout=10)
                self.assertEqual(blocked.returncode, 1, blocked.stderr)
                self.assertIn(b"holds the workspace lock", blocked.stderr)
                self.assertFalse((self.root / "codex.prompt").exists())
            finally:
                (self.root / "release").touch()
                _, error = running.communicate(timeout=10)
            self.assertEqual(running.returncode, 0, error)

        blocked = subprocess.run(self.command("codex"), capture_output=True, timeout=10)
        self.assertEqual(blocked.returncode, 1, blocked.stderr)
        self.assertIn(b"task already completed", blocked.stderr)
        self.assertEqual(observed.read_bytes(), b"Summarize the README.\n")
        self.prompt.write_bytes(b"Summarize the updated README.\n")
        completed = subprocess.run(self.command("codex"), capture_output=True, timeout=10)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual((self.root / "codex.prompt").read_bytes(),
                         b"Summarize the updated README.\n")

    def test_rejects_prompt_outside_workspace(self):
        (self.root / ".agentops/tasks.json").write_text(
            '{"schema_version":1,"tasks":{"escape":{"prompt_file":"../private.md"}}}',
            encoding="utf-8")
        with self.assertRaisesRegex(GuardError, "inside the workspace"):
            load_task(self.root, "escape")

    def test_provider_commands_keep_read_only_modes(self):
        for cli, flag in (("claude", "plan"), ("codex", "read-only")):
            with self.subTest(cli=cli):
                command = provider_command(cli, Path(sys.executable))
                self.assertIn(flag, command)
        self.assertEqual(provider_command("codex", Path(sys.executable))[-1], "-")
