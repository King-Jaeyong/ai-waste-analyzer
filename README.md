# AI Waste Analyzer — experimental Phase 0 CLI

Local, read-only diagnostics for Claude Code and Codex JSONL snapshot directories. Python 3.10+, standard library only. No AI calls, telemetry, network access, or production log samples.

    python -m unittest discover -s tests -v
    python analyzer.py --claude examples --output example-report

Use a stable, access-controlled copy of your logs. Supply separate directories via repeatable --claude and --codex options. Use a new output directory. The original records are not modified. Do not publish reports: hashes of known paths or IDs can still be guessed, and timestamps can be sensitive.

Optional scope: `--since 2026-11-10T00:00:00+08:00 --until 2026-12-07T00:00:00+08:00`. The lower bound is inclusive and upper bound exclusive. Only complete transcripts whose observed rows all have timestamps inside the window are selected. Boundary-crossing and unverifiable files (including malformed JSON or non-object rows) are counted separately and excluded, rather than allocating cumulative counters to an unsupported period. This produces a conservative subset, not a complete count of all activity within the period.

## Interpretation

The reports contain JSON, CSV, and HTML. They describe observable signals, not proven waste or savings. Project and session identifiers are SHA-256 hashes. Raw prompts, commands, paths and tool results are not exported. Model identifiers are filtered to familiar naming patterns.

Claude usage is deduplicated by session/agent/message ID within a transcript; conflicting usage rows are excluded. Identical files are skipped by content hash; ambiguous nonidentical transcripts with the same session ID are excluded from token and tool totals rather than summed. Claude input, output, cache reads and cache creation are separate. Codex uses the final monotonic cumulative counter, rejects resets and treats cached input and reasoning output as subsets. Cache-write is reported separately. A mixed-model session is not allocated to individual models.

The quality section counts unclassified tool calls and shell or orchestration calls that could mutate files. High counts mean read and duplicate-work signals have incomplete tool coverage. Codex `exec_command.cmd` and Claude `Bash.command` support the same narrow status-command allowlist. Code orchestration (`exec`) is always a possible mutation barrier; nested JavaScript is not executed or inferred to be read-only.

Repeated reads (conservative invalidation), large outputs, repeated explicit errors, identical narrow status checks, session overlap, low cache fraction, Claude input growth, sidechain usage and repeated image-path reads are preliminary diagnostics. Recovery loops, post-completion activity and scriptable judgment remain undetermined. Codex error detection and shell-based file-read recognition are not implemented. Same paths on different machines are not automatically matched. Observed overlap does not prove duplicate work. Large-output thresholds are bytes, not tokens. No waste-token attribution, savings ratio or business gate is inferred.

Synthetic examples only. Log formats can change; verify coverage and counter semantics before trusting totals. MIT.
