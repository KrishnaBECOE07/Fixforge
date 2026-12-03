# Repair benchmark

The current benchmark has 30 project-owned Python defects, with six cases each for logic, edge cases, validation, API/function contracts, and regressions. Each fixture has passing public tests, a reproducing issue example, independent acceptance tests, and a known reference fix. The four historical cases remain in the corpus.

## Run the comparison

Install the project dependencies, start the Linux Docker engine with `python:3.11-slim` pre-pulled, and start [local Ollama](../../README.md#run-ollama-locally) with the selected model. These commands all run from the FixForge root.

```text
python -m examples.evaluation.run --validate-corpus
python -m examples.evaluation.run --preflight-only
python -m examples.evaluation.run --resume .fixforge/evaluation/trial-<id>
```

An invocation with no flags runs 450 trials, three seeded repetitions of each case in each default configuration. Use repeated `--case` and `--configuration` flags for a pilot, and `--repeats 1` for a smoke run. `--model` and `--endpoint` override `FIXFORGE_OLLAMA_MODEL` and `FIXFORGE_OLLAMA_ENDPOINT`. The endpoint accepts a configurable HTTP port on IPv4 or IPv6 loopback. Preflight checks the server, installed model, pinned Linux image, and model warm-up.

```text
python -m examples.evaluation.run --case shipment_count --case normalize_zone --configuration regression --configuration complete --repeats 1
```

The CLI prints the report directory. It saves results after each trial and pauses on infrastructure failures. Resume reuses finished trials and their SQLite jobs. A runner interrupted after inference can reuse the verified candidate and rerun the acceptance check. The report pins the plan, corpus, runner revision, model digest, and Docker image. Restore these to resume if they change. Model timeouts during generation are scored as inference failures, while unavailable infrastructure is logged and left eligible for a retry.

## Configurations

| Configuration | Model source context | Workbench regression | Candidate limit |
|---|---|---|---|
| `basic` | Lexical search | Private issue example | 1 |
| `indexed` | AST and dependency ranking | Private issue example | 1 |
| `regression` | AST and dependency ranking | Model-generated | 1 |
| `feedback` | Lexical search | Model-generated | 3 with feedback |
| `complete` | AST and dependency ranking | Model-generated | 3 with feedback |

The private issue example is used by the workbench for production-only configurations. Its test source, the independent acceptance test, and the known reference fix stay outside the model's input. All configurations run the same workbench verification gates. The optional `--operator-test` configuration deliberately shares the issue example with the model. Format, source budget, output ceiling, and sampling temperature stay fixed within a comparison. The default temperature is 0.2, with a seed shared across configurations for each repetition.

The paired comparison uses `regression` and `complete` on the same case and seed to isolate the effect of verification feedback. The report counts cases solved by only one of the paired configurations and calculates the difference in independent resolution rates. Use `--context-chars`, `--output-tokens`, `--temperature`, `--patch-format unified_diff`, or `--repair-attempts 2` to set the plan for a new experiment.

The report includes eligible and pending trials, independent resolution rate, policy-valid patch rate, regression pass rate, mean candidate attempts for independently successful repairs, recorded repair time, and input/output token totals with usage coverage. A regression pass is a passing patched workbench suite. Independent resolution requires a review-ready patch that also passes the held-out acceptance suite. Repair time covers recorded worker execution. The artificial fixtures measure these specified behaviors and support comparisons on this corpus.

## Three-case live pilot

On 3 December 2026, local `qwen3:4b` ran all five configurations on `shipment_count`, `normalize_zone`, and `parcel_volume`, with one repetition per case. All 15 trials were scored. Ollama reported token counts for all 19 generation requests.

| Configuration | Independently resolved | Valid production patch | Regression passed | Mean attempts for resolved repairs | Mean repair time | Total tokens |
|---|---:|---:|---:|---:|---:|---:|
| Basic | 1/3 | 2/3 | 1/3 | 1.00 | 27.0 s | 2,803 |
| Indexed | 2/3 | 2/3 | 2/3 | 1.00 | 26.4 s | 2,667 |
| Regression | 1/3 | 3/3 | 1/3 | 1.00 | 34.7 s | 3,315 |
| Feedback | 3/3 | 3/3 | 3/3 | 1.67 | 49.1 s | 5,724 |
| Complete | 2/3 | 3/3 | 2/3 | 1.00 | 43.2 s | 5,769 |

The feedback configuration corrected rejected candidates for `normalize_zone` and `parcel_volume`. Both second candidates passed independent tests. Complete FixForge resolved one more matched case than the one-candidate regression configuration. Both of its successful repairs passed on the first candidate. The 450-trial matrix is needed to estimate the effect of self-correction across the full corpus.

This pilot used model digest `359d7dd4bcdab3d86b87d73ac27966f4dbb9f5efdfcc75d34a8764a09474fae7` and Docker image `sha256:07d4824036af339fa1b6ef769cc99d9c10a141769538b52b3b597c84f7a7b535` on amd64. The pilot used corpus fingerprint `c8c56154d91f3f825c292d83b4e49b5bc9d583ffee66dcc9c9d492d79f5b666d` and runner fingerprint `dfe12b91cc0ed99de8ac5601dd0d8e3410d3a2235b264e31d0eaef2af5594c31`.

```text
python -m examples.evaluation.run --case shipment_count --case normalize_zone --case parcel_volume --repeats 1 --model qwen3:4b
```

## Historical four-case evaluation

The original evaluation used four functional defects from two small standard-library repositories.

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


Run `python -m examples.evaluation.run --operator-test` to measure the same cases with a short operator-supplied regression for each public issue example. The independent acceptance tests still run separately.

## How cases are scored

1. The runner copies the public fixture into a new workspace. The public baseline must pass, and independent tests must reproduce the target defect with the public tests still green.
2. It submits the case through FixForge’s source review and run API. Ollama receives the issue and the public Python files. The independent acceptance tests are kept outside the reviewed source tree. The model makes one attempt. By default it writes its own regression.
3. A candidate counts as **reached review** if FixForge completes all four gates and the evidence passes its integrity check.
4. The runner applies the candidate’s production edits to the independent-test workspace. A case counts as **resolved** if the same named public and independent tests all pass there.

The independent tests are published here so readers can reproduce the verification procedure.
