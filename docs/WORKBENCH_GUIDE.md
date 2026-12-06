# Workbench guide

Start with the [README quick start](../README.md#quick-start) to run a built-in repair. This guide covers repository repairs, local inference, GitHub publication, and development.

## Try a real repository

v0.2 supports **small Python repositories using standard-library dependencies and `unittest`**, with 1–200 discovered tests under `tests/test_*.py` (including the generated regression). Use `tests/__init__.py` for portable discovery and package subdirectories. Only Python files are copied; configuration, assets, data and installed dependencies are not copied. Limit: 200 files, 2 MB in total, 64 KB per file.

1. Copy `.env.example` to `.env` if you haven't already created it.
2. Choose [local Ollama](#run-ollama-locally) or set `OPENAI_API_KEY` and `FIXFORGE_MODEL` for OpenAI.
3. Register a repository path in `FIXFORGE_REPOSITORIES`. The UI accepts registered IDs only.
4. Start Docker Desktop with the Linux engine, then pull `python:3.11-slim` (or the image configured in `.env`). Tests never pull images automatically.
5. Restart the FixForge server. Select **New repair → AI repository repair**.
6. Supply an issue title and reproduction, or a GitHub issue URL. When the checkout has a GitHub target in `FIXFORGE_GITHUB_TARGETS`, FixForge checks that the issue belongs to that repository. The source review links to the issue and shows the text selected for inference.
7. If you already have a failing test, expand **Supply a regression test** and paste a complete Python `unittest` module. The model proposes the production edits. Leave the field blank to ask the model for both the edits and the test.
8. Select **Review source** to inspect what the model will receive, including any supplied test. Select **Start local repair** for Ollama or **Send to OpenAI and start** for OpenAI. Changes to the issue, test, checkout, or inference provider require a new review.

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

Configure `FIXFORGE_MAX_OUTPUT_TOKENS` (256–16,000) and `FIXFORGE_MAX_CONTEXT_CHARS` (1,000–120,000) in `.env`. OpenAI defaults are 10,000 output tokens, 90,000 selected source characters and a 90-second request timeout (`FIXFORGE_PROVIDER_TIMEOUT_SECONDS`, 5–120). Ollama caps the shared budgets at 4,096 output tokens and 16,000 selected source characters and uses an 8,192-token context window. Its default timeout is 300 seconds (`FIXFORGE_OLLAMA_TIMEOUT_SECONDS`, 5–600) to allow local hardware time to generate a repair. Each run makes one model attempt. Reported token usage is retained even for incomplete or schema-invalid provider responses when available.

Ollama proposes a text replacement for each edited file. FixForge requires the original text to match exactly once in the reviewed source before reconstructing the file and applying the same patch policy and verification gates.

The workbench shows named outcomes and a reason for each gate. Source, inference and execution receipts appear in the Evidence record. Earlier records remain readable. Start a new run to capture the execution receipt.

## Pilot repository

The [scheduling pilot](../examples/pilot/README.md) contains three bugs and five passing baseline tests. Run `python -m fixforge doctor` from the project environment to check the configured provider, registered repositories, Linux Docker engine and pre-pulled image.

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

Docker resource restrictions and static AST checks reduce risk; neither makes this suitable for executing hostile public repositories as a shared service. Review [the threat model](SECURITY.md) before enabling real runs.

## Technical references

The integration contracts follow the official [OpenAI Responses reference](https://developers.openai.com/api/reference/resources/responses/methods/create), [Docker run documentation](https://docs.docker.com/engine/containers/run/), and [GitHub pull request API reference](https://docs.github.com/en/rest/pulls/pulls).
