# Four-case repair evaluation

This evaluation exercises FixForge against four functional defects in two small, project-owned Python repositories. It uses a live local model and independent `unittest` checks in Docker. The inventory and dispatch fixtures use only the standard library.

| Case | Expected behavior |
|---|---|
| `shipment_count` | Count a partial shipment and preserve integer precision for large orders |
| `restock_queue` | Sort by priority and preserve arrival order for ties |
| `normalize_zone` | Collapse mixed whitespace into a single hyphen separator |
| `next_departure` | Include departures at the exact ready hour |

## Results from 28 November 2026

All three trials used local `qwen3:4b`, one model attempt per issue, and the same Linux amd64 Docker image. Each independent test suite reproduced its target defect on the original code before inference.

| Trial | Reached review | Resolved by independent tests |
|---|---:|---:|
| Full-file edits, model-written regression | 0/4 | 0/4 |
| Exact text replacements, model-written regression | 0/4 | 0/4 |
| Exact text replacements, operator-supplied regression | 2/4 | 2/4 |

| Case | Full-file edits with model regression | Exact edits with model regression | Exact edits with operator regression |
|---|---|---|---|
| `shipment_count` | Ollama returned HTTP 500 | Regression omitted the production function import | Resolved. All 8 independent and public tests passed, including a large-integer precision check |
| `restock_queue` | Patch used an unsupported `sorted` argument | Regression omitted the production function import | Patch still sorted ties incorrectly |
| `normalize_zone` | Patch removed a neighboring function and mishandled tabs | Patched suite failed | Patch referenced `re` without importing it |
| `next_departure` | Proposal contained invalid Python | Proposal targeted a file outside the reviewed source | Resolved. All 7 independent and public tests passed, including midnight and end-of-day boundaries |

The first trial exposed collateral edits from full-file responses. Exact replacements let FixForge preserve the source outside the matched snippet and reject edits to unreviewed files. Generated regression errors and incorrect patches still prevented repairs. The attempts are a case study of the workflow and the failure gates. The same four defects were reused across trials, and model outputs can vary between runs.

The independent verification runs used image `sha256:07d4824036af339fa1b6ef769cc99d9c10a141769538b52b3b597c84f7a7b535`. The two resolved runs were `5b764cfe3fc0` and `c56a8df045c9`. Each passed the four workbench gates before independent verification.

## Operator-regression repeat on 29 November 2026

The same four cases ran again with `qwen3:4b`, exact text replacements, operator-supplied regressions, one model attempt per issue, and the same Docker image. The repeat reached review on **2 of 4** cases, and those two patches passed independent tests. This is a repeat of the original operator-regression trial on its existing cases.

| Case | Run ID | Outcome | Run time | Model tokens |
|---|---|---|---:|---:|
| `shipment_count` | `a6c4f39233d1` | Passed independent tests | 24.1 s | 925 |
| `restock_queue` | `940330467b48` | Stopped at patch verification | 13.6 s | 990 |
| `normalize_zone` | `52d29933285e` | Stopped at patch verification | 19.0 s | 1,015 |
| `next_departure` | `82fdd748c338` | Passed independent tests | 18.4 s | 977 |

The scheduling pilot’s published billing repair is a separate workbench example and does not contribute to these four-case totals. [Scheduling pilot](../pilot/README.md#recorded-billing-repair)

## Reproduce the evaluation

Install the dependencies in `requirements.lock`, start the Linux Docker engine and pre-pull `python:3.11-slim`. Start [local Ollama](../../README.md#run-ollama-locally) with `qwen3:4b` available. From the FixForge root, run this in the project’s Python environment.

```text
python -m examples.evaluation.run
```

Use `--case next_departure` to run one case, or repeat `--case` to select several. Select a local model with `--model`, a pre-pulled image with `--image`, unified patches with `--patch-format unified_diff`, or a two-candidate limit with `--repair-attempts 2`. Each invocation saves per-case workbench evidence and a JSON report under `.fixforge/evaluation/` by default. The report records run IDs, source and acceptance-test hashes, the image ID, repair attempts and independent test outcomes. An infrastructure failure before a case can be attempted stops the evaluation. A model attempt that fails a gate remains in the reported denominator.

Run `python -m examples.evaluation.run --operator-test` to measure the same cases with a short operator-supplied regression for each public issue example. The independent acceptance tests still run separately.

## How cases are scored

1. The runner copies the public fixture into a new workspace. The public baseline must pass, and independent tests must reproduce the target defect with the public tests still green.
2. It submits the case through FixForge’s source review and run API. Ollama receives the issue and the public Python files. The independent acceptance tests are kept outside the reviewed source tree. The model makes one attempt. By default it writes its own regression.
3. A candidate counts as **reached review** if FixForge completes all four gates and the evidence passes its integrity check.
4. The runner applies the candidate’s production edits to the independent-test workspace. A case counts as **resolved** if the same named public and independent tests all pass there.

The independent tests are published here so readers can reproduce the verification procedure.
