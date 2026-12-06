# FixForge

**Turn Python bug reports into patches backed by test evidence.**

FixForge is a local AI repair workbench that runs a regression against the original, patched, and restored code. Review the diff and named test outcomes, approve the exact patch, then publish an approved repository repair as a GitHub draft PR.

[Watch the demo](#20-second-demo) · [Run it locally](#quick-start) · [See a real repair](#real-repair-results) · [Explore the architecture](docs/ARCHITECTURE.md)

[![Verify FixForge](https://github.com/KrishnaBECOE07/Fixforge/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/KrishnaBECOE07/Fixforge/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-306998)](pyproject.toml)
[![React and TypeScript](https://img.shields.io/badge/UI-React%20%2B%20TypeScript-176c69)](web/package.json)

## 20-second demo

A zero-value invoice crashes with `ZeroDivisionError`. Watch FixForge reproduce the crash, verify a two-line guard, and restore the original code to confirm the same failures return.

[![FixForge payment demo showing two failing regression tests, a two-line fix, four passing tests, and the restored-code replay](docs/demo/payment-repair.gif)](docs/demo/README.md)

The built-in demo uses a curated patch and runs real Python tests. [Read the step-by-step walkthrough](docs/demo/README.md).

## How verification works

| Gate | What FixForge checks |
| --- | --- |
| **Baseline** | The existing tests pass on the original source. |
| **Reproduce** | The new regression fails on the original source while existing tests stay green. |
| **Verify** | The same named tests all pass with the patch applied. |
| **Replay** | Restoring the original production code brings back the same regression failures. |

The workbench records the source revision, test outcomes, execution environment, and patch digest. Approval is tied to that digest. You can export the patch and evidence or publish an approved repository repair as a draft PR.

## Quick start

Install **Python 3.11+** and **Node.js 20.19+ on the 20.x line or Node.js 22.12+**. The sample runs without an API key, an LLM, or Docker.

```bash
git clone https://github.com/KrishnaBECOE07/Fixforge.git
cd Fixforge
```

**Windows (PowerShell)**

```powershell
.\start.ps1
```

<details>
<summary>Windows manual setup</summary>

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.lock
cd web
npm.cmd ci
npm.cmd run build
cd ..
.\.venv\Scripts\python.exe -m fixforge
```

</details>

<details>
<summary>macOS or Linux setup</summary>

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.lock
(cd web && npm ci && npm run build)
.venv/bin/python -m fixforge
```

</details>

Open [http://127.0.0.1:8000](http://127.0.0.1:8000) and select **Try a live demo**. Open **Test evidence** for the four gates and **Code changes** for the diff. The interactive API reference is at [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs).

## Real repair results

- **Billing repair published to GitHub.** Local Qwen3 4B produced a one-line fix for incorrect billing increments. It passed all four Docker gates with an operator-supplied regression, received human approval, and became [draft PR #12](https://github.com/KrishnaBECOE07/Fixforge/pull/12). [Run evidence](examples/pilot/README.md#recorded-billing-repair)
- **Two of four defects resolved in an independent evaluation repeat.** The two accepted patches passed held-out tests using Qwen3 4B and operator-supplied regressions on the four authored cases. [Case results and reproduction commands](examples/evaluation/README.md#operator-regression-repeat-on-29-november-2026)

## Workbench preview

The screenshots show the redesigned interface in [PR #11](https://github.com/KrishnaBECOE07/Fixforge/pull/11). The demo above runs on `main`.

![FixForge workbench showing recent repair activity and run status](docs/screenshots/readme/workbench-light.jpg)

[Dark mode](docs/screenshots/readme/workbench-dark.jpg) · [Benchmark Lab](docs/screenshots/readme/benchmark-lab.jpg) · [Verified billing repair](docs/screenshots/readme/published-billing-repair.jpg) · [System diagnostics](docs/screenshots/readme/system-diagnostics.jpg)

## Try a real repository

Register a small Python repository, choose an inference provider, and use Docker for verification. The [workbench guide](docs/WORKBENCH_GUIDE.md#try-a-real-repository) covers repository limits, source review, and the GitHub draft workflow.

### Run Ollama locally

Use local Ollama for model inference without an API key. The [Ollama setup guide](docs/WORKBENCH_GUIDE.md#run-ollama-locally) covers starting the model, configuring `.env`, and running the readiness check.

## Project documentation

- [Architecture](docs/ARCHITECTURE.md) · Python AST indexing, FastAPI, SQLite, Docker verification, and the React workbench.
- [Workbench guide](docs/WORKBENCH_GUIDE.md) · Repository setup, provider settings, Git handoff, GitHub publication, and development.
- [Security model](docs/SECURITY.md) · Local operation, source disclosure, and the test execution boundary.
- [Evaluation report](examples/evaluation/README.md) · Case-level outcomes and reproduction commands.
