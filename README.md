# AI Waste Analyzer — experimental Phase 0 CLI

Local, read-only diagnostics for Claude Code and Codex JSONL snapshot directories. Python 3.10+, standard library only. No AI calls, telemetry, network access, or production log samples.

## Try it with synthetic data

    git clone https://github.com/King-Jaeyong/ai-waste-analyzer.git
    cd ai-waste-analyzer
    python analyzer.py --claude examples/promo --large-output-bytes 256 --output demo-report

Python 3.10+; standard library only. Open demo-report/report.html for the report.

This small, entirely fictional fixture uses a **256-byte demo threshold** to show one same-range identical read, one distinct-range continuation, one large text output and one image output. The normal CLI threshold remains 32 KiB. Counts are diagnostic observations, not measured savings.

![Synthetic demo summary: 1 session, 5 calls, separate text and media flags](docs/demo-preview.png)

The preview summarizes real analyzer output from the included synthetic fixture; it is not production usage data or an additional application UI. The image payload is a generated 16x16 test PNG. No personal logs, AI calls, network requests or uploads are involved in running this demo.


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


## Diagnostic evidence (report schema 4)

The default `--window-mode strict` still requires a valid timestamp on every row when a date window is supplied. Use `--window-mode activity` explicitly to exempt only recognized untimed Claude metadata with known required keys and no unexpected keys. Untimed activity, unknown metadata, malformed rows and boundary-crossing files remain excluded. The report records the mode and a per-file `selection_audit` using content hashes. These modes select different populations; do not merge their results or present the activity mode as a complete account total.

    python analyzer.py --claude examples --output activity-report --window-mode activity --since 2026-01-01T00:00:00Z --until 2027-01-01T00:00:00Z

Output metrics are serialized UTF-8 bytes, not model tokens. `large_output` retains the serialized-size threshold, including media. `large_media_output` identifies large serialized outputs containing recognized image blocks or media strings. `large_text_output` applies the same threshold after removing recognized media strings; its size still includes JSON/structural overhead. A mixed image-and-text output can trigger both flags, so do not add these counts together. Image data is inspected structurally only; it is never decoded, rendered or sent anywhere. An ordinary JSON `data` field or an image URL quoted in a text block is not automatically media.

`repeated_read` now needs identical output and the same observed/requested range or the same unverifiable-range request. Native Read line ranges use returned numbered lines when available, then explicit offset/limit. Disjoint ranges and a one-line boundary continuation are quality diagnostics rather than repeat signals. Different page selectors, missing results, changed output, failed reads and unknown tool mutations do not establish redundant successful reads. Offset units for generic read_file tools are not assumed. Repeated images likewise require identical results and selectors. Signals remain observations, not proof that a call was unnecessary.

The session CSV/JSON adds `output_breakdown` (serialized bytes, media-string bytes, non-media bytes and image-block count); quality includes range-read diagnostics. No raw output, image data, command, original path or prompt is exported. Content hashes can still be sensitive and are not anonymization.


### Review evidence

JSON/HTML reports now include a review_evidence list, also exported as review_evidence.csv. Each row identifies a selected call by a hashed session ID and zero-based call index. It includes signal names, structural byte counts, read ranges when known, and a fixed review hint. It does not include raw commands, prompts, tool names, original paths, results or image payloads.

The list focuses on large non-media results, identical repeated reads and matching consecutive errors. Image-only output flags remain in the summary without flooding the review list. A single call can have several flags in one evidence row. Matching consecutive errors record whether the requests were identical or changed; changed requests must not be interpreted as blind retries. Both remain observations whose necessity is undetermined. Quality counters separately show same-request and changed-request error pairs.

The new evidence CSV and schema version 4 require consumers to accept the additional fields. Hashed identifiers can still be sensitive; keep reports private. No savings percentage or wasted-token estimate is produced.


### Save and resume review decisions

Every output directory now includes review_decisions.json. Edit that generated file locally, then pass it with --review-decisions when rerunning the same stable snapshot, date window, window mode and threshold into a new output directory:

    python analyzer.py --claude examples/promo --large-output-bytes 256 --output first-report
    python analyzer.py --claude examples/promo --large-output-bytes 256 --review-decisions first-report/review_decisions.json --output reviewed-report

The file binds decisions to the exact analysis with an analysis_fingerprint. Changed inputs, modes, thresholds or schema versions require fresh review records. Unknown or duplicate case IDs, duplicate JSON keys, invalid states, inconsistent reasons and extra/free-form fields are rejected before an output directory is created. Partial decision lists are allowed; omitted cases stay unreviewed. Each output includes an editable copy preserving accepted decisions for the next run.

Set reviewed to true only after examining the case. Supported status/reason combinations:

| Status | Reason codes |
|---|---|
| normal | required_for_task, necessary_verification, separate_task |
| improvement_candidate | narrow_output_scope, reuse_identical_result, retry_same_failed_request |
| undetermined | insufficient_context, changed_error_request, incomplete_log |

The initial state is reviewed=false, status=undetermined, reason_code=unreviewed. A changed-error-request reason must match a changed request in the evidence; a same-failed-request reason must match an unchanged request. Arbitrary comments are not copied into reports. Keep any necessary private notes separately.

review_summary separates reviewed, unreviewed, normal, improvement_candidate and undetermined counts. Undetermined includes both pending cases and reviewed cases whose necessity remains unclear; reviewed/unreviewed counts distinguish them. These labels are reviewer judgments. They never change token totals, the diagnostic necessity field, the phase gate or the unmeasured savings ratio. Report schema 4 adds the review fields to JSON/CSV and the HTML evidence table.
