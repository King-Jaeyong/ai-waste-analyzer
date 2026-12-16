# AI Waste Analyzer

AI Waste Analyzer reads local Claude Code and Codex JSONL snapshots and produces JSON, CSV and HTML reports. It flags patterns worth reviewing, including identical reads, large tool outputs and repeated errors. It runs offline with Python 3.10+ and has no runtime dependencies.

## Install and try

From a source checkout:

```sh
python -m pip install .
ai-waste-analyzer --demo --output demo-report
```

If you have the release wheel, install it with `python -m pip install --no-index --no-deps ai_waste_analyzer-0.1.0-py3-none-any.whl`. You can also run `python -m ai_waste_analyzer` after installation or `python analyzer.py` directly from the source checkout.

Open `demo-report/report.html`. The bundled fictional transcript uses a 256-byte threshold and illustrates an identical read, a range continuation, a large text output and an image output. The default threshold for real snapshots is 32 KiB.

![Synthetic demo report summary](docs/demo-preview.png)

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

## Development

Run `python -m unittest discover -s tests -v`. CI runs the suite and checks a wheel install on Windows and Linux. The project is MIT licensed.
