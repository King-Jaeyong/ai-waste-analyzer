"""Create a local, rule-based execution plan from an explicit task type."""

from pathlib import Path

from .guard import GuardError, workspace_file


TASK_TYPES = ("file-edit", "status-check", "log-analysis", "code-change")


def make_plan(kind, workspace, task, paths=(), page=None, provider=None, report=None):
    root = Path(workspace).resolve(strict=True)
    if not root.is_dir():
        raise GuardError("workspace must be a directory")
    if not isinstance(task, str) or not task or len(task) > 200:
        raise GuardError("task ID must contain between 1 and 200 characters")
    if kind not in TASK_TYPES:
        raise GuardError("unsupported task type")
    sources = list(dict.fromkeys(workspace_file(root, name).relative_to(root).as_posix()
                                 for name in paths))
    if kind in ("file-edit", "log-analysis") and not sources:
        raise GuardError(f"{kind} requires at least one --path")
    if page is not None and (kind != "file-edit" or type(page) is not int or page < 1
                             or len(sources) != 1):
        raise GuardError("--page requires a positive page number and one file-edit path")
    if kind != "log-analysis" and (provider is not None or report is not None):
        raise GuardError("--provider and --report are for log-analysis plans")
    if kind == "status-check" and sources:
        raise GuardError("status-check uses the whole repository status and accepts no paths")

    if kind == "status-check":
        route = "local command"
        steps = ["Run git status once and retain the result for this task."]
        command = ["git", "status", "--short"]
    elif kind == "file-edit":
        route = "targeted edit"
        steps = ["Read the requested files or sections needed for the edit.",
                 "Apply the requested change and verify the edited section or diff."]
        if page is not None:
            steps[0] = f"Read page {page} of the declared file first."
        command = None
    elif kind == "log-analysis":
        route = "offline analysis"
        if provider not in ("claude", "codex") or not isinstance(report, str) or not report:
            raise GuardError("log-analysis requires --provider and --report")
        if any(not (root / path).is_dir() for path in sources):
            raise GuardError("log-analysis paths must be snapshot directories")
        output = workspace_file(root, report)
        report = output.relative_to(root).as_posix()
        if any(output.is_relative_to(root / path) for path in sources):
            raise GuardError("keep the report outside snapshot directories")
        steps = ["Analyze the declared snapshot directories offline.",
                 "Keep the report private and review the flagged calls."]
        command = ["ai-waste-analyzer"]
        for path in sources:
            command.extend([f"--{provider}", path])
        command.extend(["--output", report])
    else:
        route = "focused development"
        steps = ["Inspect the named files and their direct dependencies.",
                 "Implement the change and run the smallest relevant test first.",
                 "Run broader checks if the change reaches shared interfaces."]
        command = None

    return {
        "schema_version": 1, "task": task, "kind": kind,
        "workspace": str(root), "paths": sources, "route": route,
        "steps": steps, "command": command, "page": page,
        "provider": provider, "report": report,
    }


def validate_plan(plan):
    if not isinstance(plan, dict):
        raise GuardError("plan must be a JSON object")
    try:
        workspace, task, kind, paths = (plan[key] for key in ("workspace", "task", "kind", "paths"))
    except KeyError as exc:
        raise GuardError("plan is missing required fields") from exc
    if not isinstance(workspace, str) or not isinstance(kind, str) or not isinstance(paths, list):
        raise GuardError("plan contains invalid fields")
    if not all(isinstance(path, str) for path in paths):
        raise GuardError("plan contains invalid paths")
    if type(plan.get("schema_version")) is not int:
        raise GuardError("plan requires an integer schema version")
    rebuilt = make_plan(kind, workspace, task, paths, page=plan.get("page"),
                        provider=plan.get("provider"), report=plan.get("report"))
    if plan != rebuilt:
        raise GuardError("plan differs from the generated plan; regenerate it")
    return rebuilt
