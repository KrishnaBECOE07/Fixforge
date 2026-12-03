# FixForge

**FixForge turns a Python bug report into a patch you can verify and review.**

The workbench runs the original test suite, reproduces the defect with a new regression, checks the patch, then restores the original code and confirms the same failure returns. Reviewers can inspect the diff, named test outcomes, and source revision before approving the exact patch. An approved repository repair can then be published as a GitHub draft PR.

[Quick start](#quick-start) · [Workbench preview](#workbench-preview) · [Repair benchmark](examples/evaluation/README.md) · [Published billing repair](https://github.com/KrishnaBECOE07/Fixforge/pull/12) · [Architecture](docs/ARCHITECTURE.md)

## Workbench preview

![FixForge workbench in light mode with curated repair activity](docs/screenshots/readme/workbench-light.jpg)

[Dark mode with AI repair activity](docs/screenshots/readme/workbench-dark.jpg) · [Benchmark Lab](docs/screenshots/readme/benchmark-lab.jpg) · [System diagnostics](docs/screenshots/readme/system-diagnostics.jpg)

<details>
<summary>See the verified billing repair and its GitHub draft</summary>

![Verified billing patch with four accepted Docker gates, human approval, and the published draft PR](docs/screenshots/readme/published-billing-repair.jpg)

</details>

The scheduling pilot records a real Ollama-generated patch that passed all four Docker gates, received human approval, and was published as draft PR #12. The evaluation documents a separate repeat on the same four defects, with two repairs passing independent tests. [Billing repair record](examples/pilot/README.md#recorded-billing-repair) · [Evaluation repeat](examples/evaluation/README.md#operator-regression-repeat-on-29-november-2026) · [Payment repair walkthrough](docs/demo/README.md)

## Quick start

Clone the repository and open a terminal in the clone. You need Python 3.11+ and Node.js 20.19+ / 22.12+. The curated demo runs locally without an API key, a model, or Docker.

On Windows, from this folder:

```powershell
.\start.ps1
```

If your PowerShell policy disallows scripts, use the manual commands below. There is no need to change the policy.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.lock
cd web
npm.cmd ci
npm.cmd run build
cd ..
.\.venv\Scripts\python.exe -m fixforge
```

On macOS/Linux, use `.venv/bin/python` and replace `npm.cmd` with `npm`.

Open **[http://127.0.0.1:8000](http://127.0.0.1:8000)** and select **Run sample repair**. In **Test evidence**, expand a verification gate to see named test results and the raw log. Use **Code changes** to review the patch. The API reference is at [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs).

The app persists run history, test logs, source receipts and patch snapshots in `.fixforge/`. It binds to loopback and supports one local operator. Keep one server process running for each data directory.

## What works today

- Responsive React/TypeScript workbench with light, dark and system themes, live run updates, and activity filters by run source and status.
- Python AST indexing: functions, classes, imports, source hashes and lexical relevance ranking.
- A bounded repair state machine with SQLite history and interrupted-worker recovery.
- Four curated challenges run actual Python tests. Three verify repairs for payments, pagination, and whitespace. The incorrect-patch challenge shows the full suite blocking a candidate that only satisfies the new regression.
- Durable SQLite repair queue with cancellation, crash recovery and retry backoff.
- Local Ollama and optional OpenAI Responses adapters with bounded patch correction, strict unified diff support and per-request receipts for standard-library Python repositories.
- Local source review before inference. The review binds the issue text and Python files to the model and source revision.
- Public/private GitHub **issue reading**, with an optional server-side token.
- Separate original and patched snapshots; your checkout remains untouched.
- Four verification gates: existing named tests pass; new regression fails on original code while existing tests stay green; the identical named suite passes after the fix; restoring original production code reproduces the same failures.
- Failure classification rejects test-authoring, collection, dependency/import and interrupted execution errors as defect proof.
- Git commit/status and Python-content fingerprints, checked during capture, before sealing evidence and again before approval of repository repairs.
- Docker runner for all repository/AI code; no local fallback. Trusted, fixed demo code can use local Python.
- Evidence v3 binds the source revision, issue, explanation, provider receipt, patch, test logs and execution environment to a linked event history. Every Docker check in a run uses the same local image ID and records it alongside the test harness hash.
- Approval/rejection bound to the exact verified patch digest.
- Downloads: unified `.patch`, full evidence `.json`, and a Markdown review description.
- Local Git handoff for an approved repair at a clean commit, with the patch and evidence in one ZIP.
- Explicit publication of an approved repair to GitHub as a draft pull request from the workbench or CLI. The repair record saves the confirmed PR link.
- The Benchmark Lab displays the published four-case evaluation alongside separate local AI outcomes and curated challenges. Local results show model and regression author, how many runs reached review, where they stopped, p50 and p95 times, and token totals when recorded.
- The resumable benchmark CLI compares five repair configurations across 30 Python defects. It runs independent acceptance tests in Docker and reports infrastructure incidents separately from scored repairs. [Benchmark method and commands](examples/evaluation/README.md)
- Repositories shows each registered checkout’s Git revision, working tree, Python file count, GitHub mapping, and recorded AI repairs. Settings runs the same preflight checks and verifies read access to the configured GitHub base branch.

## Try a real repository

v0.2 supports **small Python repositories using standard-library dependencies and `unittest`**, with 1–200 discovered tests under `tests/test_*.py` (including the generated regression). Use `tests/__init__.py` for portable discovery and package subdirectories. Only Python files are copied; configuration, assets, data and installed dependencies are not copied. Limit: 200 files, 2 MB in total, 64 KB per file.

1. Copy `.env.example` to `.env` if you haven't already created it.
2. Use [local Ollama](#run-ollama-locally) for inference. To enable OpenAI, configure `OPENAI_API_KEY`, `FIXFORGE_MODEL` and the workspace budget and model rates in [.env.example](.env.example).
3. Register a repository path in `FIXFORGE_REPOSITORIES`. The UI accepts registered IDs only.
4. Start Docker Desktop with the Linux engine, then pull `python:3.11-slim` (or the image configured in `.env`). Tests never pull images automatically.
5. Restart the FixForge server. Select **New repair → AI repository repair**, choose a provider and repository, and select **Check readiness**. FixForge checks the Python source and test layout, model access, Linux Docker, and the local test image. The OpenAI check uses model metadata and verifies that a workspace budget is configured. [OpenAI model metadata](https://developers.openai.com/api/reference/resources/models/methods/retrieve)
6. Enter an issue title, expected behavior, and reproduction steps. To import a GitHub issue, first map your checkout in `FIXFORGE_GITHUB_TARGETS`. FixForge accepts issues from that mapped repository and shows the imported text for review.
7. Choose **Model-written** to have the model propose the regression and patch. Choose **Operator-supplied** to paste your own Python `unittest` module and have the model propose the production patch.
8. Select **Review source** to inspect what the model will receive. Once preflight passes, select **Start local repair** for Ollama or **Send to OpenAI and start** for OpenAI. Changes to the issue, test, checkout, provider or repair policy require a new review.

Example configuration:

```dotenv
OPENAI_API_KEY=your-key-here
FIXFORGE_MODEL=gpt-4.1
FIXFORGE_REPOSITORIES={"my-api":"C:/dev/my-api"}
```

The preview works without a running model or Docker. It shows the issue text, optional regression and up to 20 ranked Python files. The test shares the source budget with the selected files. FixForge blocks common credential patterns and checks supplied tests against its Python test policy. All repairs go through the same four verification gates. The inference receipt records the model, reviewed digest, file paths and token counts when the provider reports them.

### Run Ollama locally

Start the Linux Docker engine. Run these commands once to start Ollama and download the model:

```powershell
docker run --detach --name fixforge-ollama --restart unless-stopped --publish 127.0.0.1:11434:11434 --volume fixforge-ollama-models:/root/.ollama --env OLLAMA_NO_CLOUD=1 --env OLLAMA_NUM_PARALLEL=1 ollama/ollama:0.40.17
docker exec fixforge-ollama ollama pull qwen3:4b
```

A native Ollama installation also works. Start it with `OLLAMA_NO_CLOUD=1` and pull `qwen3:4b`. FixForge connects directly to `127.0.0.1:11434` and checks that the configured model is local. [Ollama on Windows](https://docs.ollama.com/windows) · [Ollama local-only mode](https://docs.ollama.com/faq#how-do-i-disable-ollamas-cloud-features)

For the portable Windows release, run this from the folder containing `ollama.exe`. Keep it running while you use FixForge.

```powershell
$env:OLLAMA_NO_CLOUD = '1'
$env:OLLAMA_HOST = '127.0.0.1:11434'
.\ollama.exe serve
```

Set these variables in the existing `.env`, then restart FixForge. Ollama requires no API key.

```dotenv
FIXFORGE_INFERENCE_PROVIDER=ollama
FIXFORGE_OLLAMA_MODEL=qwen3:4b
```

Run `python -m fixforge doctor` to check the model, registered checkout and Docker test image. Use `docker start fixforge-ollama` to restart the container if you stopped it manually.

## Bound inference requests

Set `FIXFORGE_MAX_OUTPUT_TOKENS`, `FIXFORGE_MAX_CONTEXT_CHARS` and `FIXFORGE_MAX_CONTEXT_TOKENS` in `.env`. The source review shows the selected files or line ranges and a conservative token estimate for the serialized input. Ollama reserves room in its 8,192-token context window for provider instructions and generation. It caps generation at 4,096 output tokens and defaults to a 300-second request timeout. OpenAI defaults to 10,000 output tokens and a 90-second request timeout.

AI repairs try up to three candidates per repair, including after recovery. Set `FIXFORGE_REPAIR_ATTEMPTS=2` for a shorter loop or `FIXFORGE_PATCH_FORMAT=unified_diff` to request exact unified hunks. Each candidate has its own receipt and verification result. Once a regression reliably reproduces the failure, later candidates use the same test. Compare repair quality using the [independent benchmark](examples/evaluation).

The queue accepts four active repairs and runs one at a time by default. Configure `FIXFORGE_QUEUE_CAPACITY` and `FIXFORGE_MAX_CONCURRENT_JOBS` to change those limits. Queued repairs survive restarts. After a crash or a transient provider failure, the same repair has up to three job executions with backoff. Select **Cancel repair** to stop a queued job immediately or halt a running job at a safe checkpoint. An inference request already in flight may continue until its configured deadline.

OpenAI is opt-in and FixForge never falls back from Ollama to a paid provider. FixForge reserves an estimated upper cost before each OpenAI request against the cumulative SQLite workspace budget. Supply upper-bound model rates in micro-USD per million tokens, and use a provider-side account cap where a hard billing ceiling is required. Reservations survive crashes and ambiguous timeouts. Reported usage is saved when available.

Ollama proposes a text replacement for each edited file. FixForge requires the original text to match exactly once in the reviewed source before reconstructing the file and applying the same patch policy and verification gates.

The workbench shows named outcomes and a reason for each gate. Source, inference and execution receipts appear in the Evidence record. Earlier records remain readable. Start a new run to capture the execution receipt.

## Pilot repository

The [scheduling pilot](examples/pilot/README.md) contains three bugs and five passing baseline tests. Run `python -m fixforge doctor` from the project environment to check the configured provider, registered repositories, Linux Docker engine and pre-pulled image.

For the separate Docker smoke test, pre-pull `python:3.11-slim`, set `FIXFORGE_TEST_DOCKER=1`, and run `python -m pytest -q tests/test_real_repository.py -k test_docker_runs_all_four_gates`. It exercises all four gates with a fixture patch and needs no provider key. The Linux CI job runs the same check.

## Prepare a Git handoff

After approving a repository repair, copy its run ID from the workbench and run this from the FixForge folder.

```powershell
.\.venv\Scripts\python.exe -m fixforge handoff RUN_ID
```

The command requires a registered Git repository root at the same clean commit and Python source snapshot used for verification. Git must have the base objects locally. The ZIP appears under `.fixforge/handoffs/` (or under the configured data directory). It contains `repair.bundle`, the approved diff, the evidence JSON, the review description, and `handoff.json` with the base commit, prepared commit, branch and hashes.

To import the prepared branch, extract the ZIP and run these commands in a clone that contains the recorded base. Use the branch name printed by the handoff command or listed in `handoff.json`.

```powershell
$bundle = 'C:/path/to/extracted/repair.bundle'
$branch = 'codex/fixforge-RUN_ID'
git bundle verify $bundle
git fetch --no-tags $bundle "refs/heads/${branch}:refs/heads/${branch}"
git show --stat $branch
```

Git imports the branch while keeping the current checkout in place. See the [Git bundle reference](https://git-scm.com/docs/git-bundle) for its base-commit prerequisites.

## Publish a GitHub draft

1. Choose the GitHub repository and base branch for a registered checkout. The branch must point to the exact Git commit FixForge verifies. Start a fresh repair if it has moved.
2. Create a fine-grained token scoped to that repository with **Contents** and **Pull requests** read/write. Put the token in your local `.env`. GitHub also supports an installation token with the same repository permissions. [Manage GitHub tokens](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens)

   ```dotenv
   FIXFORGE_GITHUB_TARGETS={"my-api":{"repo":"owner/my-api","base":"main"}}
   FIXFORGE_GITHUB_PUBLISH_TOKEN=
   ```

3. Restart the workbench after changing `.env`. On an approved Git repair, select **Review GitHub destination**, confirm the repository, base, and patch, then select **Publish draft PR**. The workbench shows the pull request link after GitHub confirms it.

   To publish from the CLI, run:

   ```powershell
   .\.venv\Scripts\python.exe -m fixforge publish RUN_ID
   ```

FixForge creates an isolated repair branch and opens a draft PR with the verified base, prepared commit, patch digest and evidence digest. The local evidence archive stays on disk. Repeating publication reuses the matching PR. If the branch was pushed before GitHub confirmed the draft, publication can resume with the same commit. GitHub accepts a branch name for the base, so FixForge checks the base SHA in the returned draft as well. If the base moves during creation, FixForge reports the draft URL and the mismatch for review. [GitHub pull request API](https://docs.github.com/en/rest/pulls/pulls#create-a-pull-request)

## Development

Build the UI once before starting the Python server. During UI development, run the engine on port 8000 and Vite in a second terminal:

```powershell
cd web
npm run dev
```

Vite proxies `/api` to the engine. Open the printed local port 5173 URL. The main Python app serves the production build at port 8000.

```powershell
.\.venv\Scripts\python.exe -m pytest -q
cd web
npm run build
```

Tests execute the real fail-before/pass-after workflow and negative verification paths, API review and exports, integrity checks, path restrictions, immutable tests and sandbox configuration. CI runs the backend suite and TypeScript/production build on Windows and Linux.

## Deliberate boundaries

Repository repair supports standard-library Python and `unittest`. Approval takes place locally. The explicit publish command creates a repair branch and a draft PR. Merging stays in GitHub's review workflow.

Docker resource restrictions and static AST checks reduce risk; neither makes this suitable for executing hostile public repositories as a shared service. Review [the threat model](docs/SECURITY.md) before enabling real runs.

## Project documents

- [Full product and delivery plan](docs/PROJECT_PLAN.md): differentiation, dated milestones, acceptance gates, evaluation, costs and launch plan.
- [Architecture](docs/ARCHITECTURE.md): workflow, modules, API, data and design decisions.
- [Security model](docs/SECURITY.md): trust boundaries and remaining risks.
- [Development log](docs/DEVELOPMENT_LOG.md): what was built and verified today.

## Technical references

The integration contracts follow the official [OpenAI Responses reference](https://developers.openai.com/api/reference/resources/responses/methods/create), [Docker run documentation](https://docs.docker.com/engine/containers/run/), and [GitHub pull request API reference](https://docs.github.com/en/rest/pulls/pulls).
