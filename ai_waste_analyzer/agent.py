"""Run one registered, read-only task with either supported CLI."""

from hashlib import sha256
import json
import os
from pathlib import Path
import re
from shutil import which

from .guard import GuardError, workspace_file


PROVIDER_ARGS = {
    "claude": ("--print", "--permission-mode", "plan", "--tools", "Read,Glob,Grep",
               "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}'),
    "codex": ("--ask-for-approval", "never", "exec", "--sandbox", "read-only", "-"),
}
CONFIG = ".agentops/tasks.json"
MAX_PROMPT_BYTES = 64 * 1024


def load_task(workspace, name):
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,79}", name):
        raise GuardError("registered task names use lowercase letters, numbers, dots, underscores or hyphens")
    config = workspace_file(workspace, CONFIG)
    try:
        document = json.loads(config.read_text(encoding="utf-8-sig"))
    except FileNotFoundError as exc:
        raise GuardError(f"register the task in {CONFIG}") from exc
    except (ValueError, UnicodeError) as exc:
        raise GuardError(f"{CONFIG} must be UTF-8 JSON") from exc
    if not isinstance(document, dict) or set(document) != {"schema_version", "tasks"}:
        raise GuardError("task config requires schema_version and tasks")
    if type(document["schema_version"]) is not int or document["schema_version"] != 1:
        raise GuardError("task config schema_version must be 1")
    tasks = document["tasks"]
    if not isinstance(tasks, dict) or name not in tasks:
        raise GuardError("task is not registered")
    task = tasks[name]
    if not isinstance(task, dict) or set(task) != {"prompt_file"}:
        raise GuardError("each task must specify only prompt_file")
    filename = task["prompt_file"]
    if not isinstance(filename, str) or not filename.strip():
        raise GuardError("prompt_file must be a workspace-relative path")
    prompt_file = workspace_file(workspace, filename)
    if not prompt_file.is_file():
        raise GuardError("prompt_file must exist as a regular file")
    with prompt_file.open("rb") as stream:
        data = stream.read(MAX_PROMPT_BYTES + 1)
    if len(data) > MAX_PROMPT_BYTES:
        raise GuardError("task prompt exceeds 64 KiB")
    try:
        prompt = data.decode("utf-8-sig")
    except UnicodeError as exc:
        raise GuardError("task prompt must be UTF-8") from exc
    prompt = prompt.replace("\r\n", "\n")
    if not prompt.strip() or "\0" in prompt:
        raise GuardError("task prompt must contain text")
    payload = prompt.encode("utf-8")
    job = f"agent:{name}:{sha256(payload).hexdigest()}"
    return job, payload


def provider_command(provider, executable=None, *, dry_run=False):
    if executable is None:
        # Resolve before changing the child working directory.
        executable = which(provider + (".exe" if os.name == "nt" else ""))
    if not executable:
        if dry_run:
            return [provider, *PROVIDER_ARGS[provider]]
        raise GuardError(f"{provider} native CLI was not found; install it or use --executable")
    path = Path(executable).expanduser()
    if not path.is_absolute() or not path.is_file() or not os.access(path, os.X_OK):
        raise GuardError("--executable must be an absolute path to an executable file")
    if os.name == "nt" and path.suffix.lower() != ".exe":
        raise GuardError("a native .exe is required on Windows")
    return [str(path), *PROVIDER_ARGS[provider]]
