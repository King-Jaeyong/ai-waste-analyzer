"""Coordinate local foreground jobs and record their completion."""

from contextlib import contextmanager
from hashlib import sha256
import os
from pathlib import Path
import sqlite3
import subprocess

if os.name == "nt":
    import msvcrt
else:
    import fcntl


class GuardError(Exception):
    """A job could not safely start or complete."""


def project_key(workspace):
    canonical = os.path.normcase(str(Path(workspace).resolve(strict=True)))
    return sha256(os.fsencode(canonical)).hexdigest()


@contextmanager
def project_state(state_root, workspace):
    directory = Path(state_root).expanduser().resolve()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    key = project_key(workspace)
    with (directory / (key + ".lock")).open("ab") as lock:
        try:
            if os.name == "nt":
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise GuardError("another AgentOps job holds the workspace lock") from exc
        database = sqlite3.connect(directory / (key + ".sqlite3"))
        try:
            database.execute(
                """CREATE TABLE IF NOT EXISTS jobs (
                    task TEXT PRIMARY KEY, state TEXT NOT NULL,
                    attempts INTEGER NOT NULL, exit_code INTEGER
                )"""
            )
            yield database
        finally:
            database.close()


def record(database, task, state, attempts, exit_code=None):
    with database:
        database.execute(
            """INSERT INTO jobs VALUES (?, ?, ?, ?)
            ON CONFLICT(task) DO UPDATE SET state=excluded.state,
                attempts=excluded.attempts, exit_code=excluded.exit_code""",
            (task, state, attempts, exit_code),
        )


def file_revision(path):
    if path is None:
        return None
    try:
        stamp = path.stat()
    except FileNotFoundError:
        return None
    if not path.is_file():
        raise GuardError("completion path must be a file")
    return stamp.st_dev, stamp.st_ino, stamp.st_size, stamp.st_mtime_ns, stamp.st_ctime_ns


def workspace_file(workspace, name):
    root = Path(workspace).resolve(strict=True)
    candidate = Path(name)
    if candidate.is_absolute() or candidate.drive:
        raise GuardError("file paths must be relative to the workspace")
    path = (root / candidate).resolve()
    if path == root or not path.is_relative_to(root):
        raise GuardError("file path must stay inside the workspace")
    return path


def run_job(state_root, workspace, task, command, retries=0, rerun=False,
            expect_file=None, *, stdin_payload=None):
    if not task or len(task) > 200 or not command or retries not in range(3):
        raise GuardError("a task ID, a foreground command and 0–2 retries are required")
    root = Path(workspace).resolve(strict=True)
    if not root.is_dir():
        raise GuardError("workspace must be a directory")
    output = workspace_file(root, expect_file) if expect_file is not None else None
    with project_state(state_root, root) as database:
        if database.execute("SELECT 1 FROM jobs WHERE state='running'").fetchone():
            raise GuardError("an earlier job was interrupted; verify it stopped before recovery")
        previous = database.execute("SELECT state FROM jobs WHERE task=?", (task,)).fetchone()
        if previous == ("complete",) and not rerun:
            raise GuardError("task already completed; use a new task ID or --rerun")

        previous_failure = None
        for attempt in range(1, retries + 2):
            initial_revision = file_revision(output)
            record(database, task, "running", attempt)
            try:
                result = subprocess.run(command, cwd=root, check=False, input=stdin_payload)
            except OSError as exc:
                record(database, task, "failed", attempt)
                raise GuardError(f"command could not start ({type(exc).__name__})") from exc

            exit_code = result.returncode
            try:
                final_revision = file_revision(output)
            except (GuardError, OSError):
                record(database, task, "failed", attempt, exit_code)
                raise
            output_ok = output is None or (
                final_revision is not None and final_revision != initial_revision
            )
            if exit_code == 0 and output_ok:
                record(database, task, "complete", attempt, 0)
                return {"task": task, "status": "complete", "attempts": attempt}
            record(database, task, "failed", attempt, exit_code)
            if exit_code < 0 or (os.name == "nt" and exit_code >= 0x80000000):
                raise GuardError("command was stopped; automatic retry cancelled")
            failure = (exit_code, output_ok)
            if failure == previous_failure:
                raise GuardError(f"same failure twice (exit {exit_code}, attempt {attempt})")
            previous_failure = failure

        if exit_code == 0:
            raise GuardError("command exited successfully but did not create or update the required file")
        raise GuardError(f"command failed (exit {exit_code}, attempt {attempt})")


def recover_job(state_root, workspace, task):
    with project_state(state_root, workspace) as database:
        row = database.execute(
            "SELECT attempts FROM jobs WHERE task=? AND state='running'", (task,)
        ).fetchone()
        if row is None:
            raise GuardError("no interrupted job matches this task ID")
        record(database, task, "interrupted", row[0])
    return {"task": task, "status": "interrupted", "attempts": row[0]}
