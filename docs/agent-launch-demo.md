# Two providers, one registered task

The launcher sends a registered UTF-8 prompt to the installed CLI on standard
input. The workspace, registered task name, and prompt content determine the
job identity. Claude Code and Codex use the same identity. AgentOps records
the identity and result in its local state directory.

This scenario uses test executables and a synthetic prompt. It requires no
AI calls. All attempts use the same workspace and state directory.

| Request for `readme-review` | Observed result |
| --- | --- |
| Start Claude Code adapter | Child started and held the workspace lock |
| Start Codex adapter while the first child was active | Workspace lock rejected the request |
| Start Codex adapter after the first child exited successfully | Completed task rejected |
| Change the prompt and start Codex adapter | Child started with a new job identity |

`agentops agent readme-review --provider codex --dry-run` shows the job ID
and command args without dispatching. Inspect the prompt before a real run.
The live provider CLI uses its own login, settings, and model usage accounting.
