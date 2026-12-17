# AgentOps Guard · AI Waste Analyzer

Find repeated reads, repeated tool errors, and oversized outputs in Claude Code and Codex logs. AgentOps Guard runs offline and also helps prevent duplicate local jobs through workspace locks and bounded retries.

[Download the latest release](https://github.com/King-Jaeyong/ai-waste-analyzer/releases/latest) · [See the synthetic demo data](docs/synthetic-demo-summary.json)

![Synthetic demo report showing one repeated read and separate text and media output flags](docs/demo-preview.png)

The demo reviews **5 tool calls in 1 synthetic session**. It flags **1 identical repeat read**, **1 large text output**, and **1 large media output**. A read that continued into a different range is tracked separately. Reports are available in HTML, JSON, and CSV. The analyzer measures diagnostic signals. Actual token savings remain unmeasured.

## Install and try

From a source checkout:

```sh
python -m pip install .
ai-waste-analyzer --demo --output demo-report
```

If you have the release wheel, install it with `python -m pip install --no-index --no-deps ai_waste_analyzer-1.0.0-py3-none-any.whl`. You can also run `python -m ai_waste_analyzer` after installation or `python analyzer.py` directly from the source checkout.

Open `demo-report/report.html`. The bundled fictional transcript uses a 256-byte threshold and illustrates an identical read, a range continuation, a large text output and an image output. The default threshold for real snapshots is 32 KiB.

## Analyze a snapshot

```sh
ai-waste-analyzer --claude snapshots/claude --codex snapshots/codex --output local-report
```

Use stable, access-controlled copies of your JSONL directories and a new output directory. Both provider flags can be repeated. The analyzer opens snapshots read-only and skips symlinked files. Reports omit raw prompts, commands, paths and results. Keep reports private because timestamps and hashes can still disclose information.

Optional `--since` and `--until` accept timezone-aware ISO timestamps with an inclusive lower bound and exclusive upper bound. With a date filter, `--window-mode strict` requires valid timestamps on every row. `--window-mode activity` also accepts recognized untimed Claude metadata. Both exclude whole transcripts that cross a boundary or cannot be verified. The selection audit records file hashes and selection status.

## Interpret the report

- The report schema is version 4. Signals indicate observed patterns. The percentage of tokens wasted and potential savings remain undetermined.
- Claude usage separates fresh input, output, cache reads and cache creation. Codex uses its final monotonic cumulative counter, with cached input and reasoning output reported as subsets. Conflicting usage, counter resets and ambiguous transcripts can make totals incomplete.
- Repeated reads require matching output and range or request. Unknown mutations invalidate read tracking. Tool and log format coverage varies by provider. Session overlap measures time overlap only.
- Output sizes are serialized UTF-8 bytes. Large text and media flags can overlap. Text size includes structural overhead, and image payloads are measured without decoding.
- The evidence CSV, JSON and HTML identify selected calls with a hashed session ID and zero-based call index. Matching errors may follow changed requests.

## Resume a review

Edit the generated `review_decisions.json` locally. Set `reviewed` to `true` and select an allowed status and reason. Rerun the same inputs, window and threshold with `--review-decisions local-report/review_decisions.json` and a new output directory. Decisions are tied to an analysis fingerprint. Omitted cases stay unreviewed, and reviewer judgments leave token totals intact.

| Status | Allowed reason codes |
| --- | --- |
| `normal` | `required_for_task`, `necessary_verification`, `separate_task` |
| `improvement_candidate` | `narrow_output_scope`, `reuse_identical_result`, `retry_same_failed_request` |
| `undetermined` | `insufficient_context`, `changed_error_request`, `incomplete_log` |

The two retry reasons require the matching relationship between requests. Review files use schema version 1 and accept fixed fields only.

## AgentOps Guard 1.0

AgentOps Guard combines three modules in one installation. The existing
`ai-waste-analyzer` command and `python analyzer.py` still work.

| Module | Command | Purpose |
| --- | --- | --- |
| AI Waste Analyzer | `agentops analyze` | Inspect a completed Claude Code or Codex snapshot |
| Execution Guard | `agentops run` | Coordinate foreground jobs, prevent duplicate completion and stop bounded retries |
| Smart Execution Planner | `agentops plan` | Choose a local execution route and scope for a declared task type |

Generate a plan and run the built-in Git status check:

```sh
agentops plan status-check --task weekly-status --output status-plan.json
agentops run --plan status-plan.json
```

A file-edit plan can specify a page. A code-change plan can identify the files
to start with. These scopes guide the person or agent doing the work.

```sh
agentops plan file-edit --task pdf-cover --path report.pdf --page 1
agentops plan code-change --task parser-fix --path parser.py
```

Generate a runnable analysis plan for stable snapshot copies inside the workspace:

```sh
agentops plan log-analysis --task review-dec16 --provider claude --path snapshots/claude --report local-report --output review-plan.json
agentops run --plan review-plan.json
```

Use `agentops run --task build --expect-file output.txt -- python build.py` to
guard your own foreground command. CLI options go before `--`. Completion
requires exit code 0 and, when requested, a file created or updated by that
attempt. Use a unique task ID per unit of work. Use `--rerun` to deliberately
repeat a completed task. Retries default to zero. `--retries 1` or
`--retries 2` is appropriate only for commands safe to repeat. Two consecutive
failures with the same exit code and completion state halt retries.

Use the same workspace and state directory for all clients coordinating the
same job. Locks cover AgentOps clients on one host using a local filesystem.
State defaults to `~/.agentops-guard` and records task IDs, status, attempts and
exit codes, so keep that directory private. Workspaces on different hosts
require separate coordination. The guard relies on foreground commands and
lets you control the executable and its permissions. If a run is interrupted,
verify the process and its children have stopped, then run
`agentops recover --task build --confirm-stopped` from the same workspace.

## Run a registered Claude Code or Codex task

The launcher is available in the v1.1 development source. Install the source
checkout with `python -m pip install .`, and use an installed provider CLI.
Register a shared job in `.agentops/tasks.json` in your workspace. See the
[example config](examples/agent-tasks/tasks.json) and
[example prompt](examples/agent-tasks/readme-review.md); copy both to the
corresponding paths inside `.agentops/`.

```sh
agentops agent readme-review --provider codex --dry-run
agentops agent readme-review --provider claude
agentops agent readme-review --provider codex
```

`--dry-run` shows the job ID and command without showing the prompt or
starting a provider. A real run sends the prompt on stdin. With the same
workspace and state directory, the guard blocks a concurrent run and records
a successful CLI exit as completion. A changed prompt gets a new job ID.
For recurring runs with an unchanged prompt, set a new task name for each
period or use `--rerun` deliberately. If a run was interrupted, use the job ID
shown by `--dry-run` with `agentops recover --task ... --confirm-stopped` after
verifying it has stopped. A successful CLI exit does not certify the answer.

The supported workflow is read-only repository review. Claude Code uses
plan mode with Read, Glob and Grep, and Codex uses its read-only sandbox.
Use a trusted workspace. Windows requires the native provider executable.
The [recorded demo](docs/agent-launch-demo.md) shows the lock and duplicate
rejection without using either model. Actual token savings remain unmeasured.

## Development

Run `python -m unittest discover -s tests -v`. CI runs the suite and checks a wheel install on Windows and Linux. The project is MIT licensed.
