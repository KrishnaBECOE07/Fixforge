# Architecture

## Implemented system

```mermaid
flowchart LR
    UI[React repair workbench] --> API[FastAPI on loopback]
    API --> DB[(SQLite run records)]
    API --> Queue[Single bounded worker]
    Queue --> Index[Python AST / relevance index]
    Queue --> Provider[Fixture recipe, local Ollama or OpenAI Responses]
    Queue --> Policy[Path / size / test policy]
    Queue --> Original[Original source + new regression]
    Queue --> Patched[Patched source + same regression]
    Queue --> Restored[Restored original source + same regression]
    Original --> Runner[Fixed pytest or unittest harness]
    Patched --> Runner
    Restored --> Runner
    Runner --> Evidence[Hashes / logs / event chain]
    Evidence --> Review[Exact-patch human review]
    Review --> Export[Patch / evidence / review Markdown]
    Review --> Confirm[Confirm GitHub destination]
    Confirm --> Publisher[GitHub draft PR]
```

Docker is mandatory for repository and AI runs. The curated demo uses fixed project-owned code and deterministic edits in local Python. Demo issue descriptions never become executable instructions.

## State machine

```text
queued → index → baseline → plan → reproduce → patch → verify (patch + restored-code replay) → evidence → review
                                                                                                        ↘ approve / reject
candidate failure → retry with feedback, up to the configured limit → failed if exhausted
transient provider error or expired lease → queued with backoff → failed if exhausted
queued → cancelled
running → cancelling → cancelled
```

The four test gates record unique discovered test IDs, per-test outcomes, exception classes, failure categories and production traceback paths. A matching count with substituted IDs fails. Original tests must stay green during reproduction; import, collection and test-authoring errors cannot qualify as defect failures. Replay requires the same failing IDs and signatures.

SQLite tracks run status, availability, job attempts, lease expiry and heartbeats. The default capacity is four unfinished repairs with one running at a time. A job has up to three executions with exponential backoff. Jobs rebuild isolated snapshots on retry and revalidate the source review before inference. Shutdown lets the active jobs finish and leaves queued jobs for the next startup.

Atomic transactions enforce admission, claim and review. Workers renew 30-second leases and fence writes with the claim token. An operating-system file lock prevents a second process from running the same job while the original process still holds it. Keep the data directory on a local filesystem and use the same concurrency setting across processes that share it. A worker will attempt to remove named containers from an expired execution before recovering it. Cancellation stops test subprocesses cooperatively and waits for an already-running provider call to return. GitHub publication is a separate explicit action.

## Modules

| Module | Responsibility |
|---|---|
| `config.py` | Local .env parsing, server configuration and repository allowlist |
| `api.py` | Local-only API, request validation, queue submission, cancellation, review, downloads, metrics and UI assets |
| `jobs.py` | Local workers, per-run process locks, job claims, heartbeats and graceful shutdown |
| `engine.py` | Workflow and verification contract; never executes model-generated shell commands |
| `intelligence.py` | Bounded Python snapshots, AST import and call graphs, test mapping and revision-aware ranking |
| `proposals.py` | Proposal schemas and exact replacement or unified diff materialization |
| `provenance.py` | Git/status/source fingerprints and checkout freshness validation |
| `handoff.py` | Approved repair to base-pinned Git commit, bundle and evidence ZIP |
| `publisher.py` | Explicit GitHub branch and draft PR publication from an approved Git handoff |
| `disclosure.py` | Exact source preview, credential pattern checks and review digest |
| `verification.py` | Named-test identity, failure classification and counterfactual replay gates |
| `providers.py` | Deterministic fixture recipes, local Ollama and OpenAI adapters, GitHub issue reader |
| `policy.py` | Allowed existing production edits, immutable existing tests, syntax/heuristic AST checks |
| `sandbox.py` | Fixed commands, bounded logs/time and restricted Docker invocation |
| `python_project.py` | Python version, test layout, dependency pins and approved wheel staging |
| `harness.py` | pytest and unittest discovery, named results and optional statement coverage |
| `github_app.py` | Repository-scoped installation tokens and signed webhook validation |
| `store.py` | SQLite transactions, event hashes, evidence validation, review decisions and recovery |
| `fixtures.py` | Three verified repair fixtures and one incorrect-patch challenge |
| `web/src` | React workbench, investigation, diff, logs, evidence, setup and benchmark views |

## Repository handling

The backend configuration maps short IDs to reviewed local paths. A browser cannot supply a raw path. A snapshot includes non-hidden `.py` files only, excluding dependency/build and metadata directories, symlinks and junctions. Hard caps: 200 files, 64 KB per file, 2 MB total. Source content is never imported into the control plane.

The repository inventory returns checkout metadata and readiness for registered IDs. The repair form and Settings reuse checks for Python source and test layout, model access, Linux Docker, and the local test image. Settings can also check read access to the configured GitHub base branch.

Indexing caches up to eight checkouts per process. Each revision receipt records the index version, changed paths, reused AST facts and relinked dependencies. The dependency graph follows module imports, re-exports, class inheritance, statically resolvable calls and related tests. Changed Python files are reparsed, while dependent edges are relinked and unaffected edges are reused. Dynamic dispatch can escape static resolution.

Context selection prioritizes matching symbols, their callers and dependencies, and related tests. It sends whole files or reviewed line ranges under both the character ceiling and a conservative serialized-input token budget. The model can edit only reviewed production files or line ranges. For an excerpt, exact replacements, full-text proposals and unified hunks are applied against that excerpt, then spliced into the original source. The worker verifies source identity, syntax and the final materialized snapshot.

`POST /api/source-preview` returns the selected source, issue text, repair policy and optional operator regression with `Cache-Control: no-store`. Its digest binds the provider, model, repository ID, source identity, repair policy and initial inference input. Submission and execution both revalidate it. Corrections can include bounded verification diagnostics and the fixed regression. Ollama corrections can also use an excerpt from the previous candidate diff.

For GitHub issue URLs, the reader checks the configured GitHub target for the selected checkout before requesting the issue. It verifies the returned issue identity, requires the current URL for a transferred issue, and carries the canonical link in the source review. The draft publisher only references an issue whose repository and number match the verified record and the publication target.

The original snapshot receives the proposed regression. The harness records production calls from failing tests and uses named symbols in the issue as a relevance check for generated regressions. An accepted regression is frozen for later attempts. The patched snapshot preserves existing tests, and a third copy restores the original production source after the patch passes to confirm the same failures return. Git HEAD, status and file hashes bind supported Python source to the run. The independent evaluation runs separately authored acceptance tests against the original and repaired snapshots.

The benchmark CLI uses the same leased repair engine with controlled variations in the context, test author and candidate limit. It prepares model-free controls separately, keeps reference patches and independent tests outside the model's source snapshot, and scores candidates that reach review against the held-out suite. It records a fingerprint of the corpus and runner, pins the model digest and Docker image, and can resume an interrupted matrix using its SQLite jobs and atomic report.

## Evidence

Each event is hashed over canonical JSON, sequence, timestamp, stage, title, detail and previous event hash. A manifest records the original source hash, patch hash, all test check/log hashes, an event-chain head, verification contracts, mode and limitations. A manifest hash covers the manifest itself excluding its hash field.

Approval checks the current run state, submitted patch digest and record integrity. For repository runs it rechecks source identity under the review transaction and rejects drift or an unregistered repository. The decision records source and manifest identities as well as the patch digest. The UI can export an intact verified run before or after review. A review package does not create a GitHub PR.

The local `handoff` command additionally binds the approval to the verified commit. It checks that the clean base tree contains the Python files used in verification and that each committed blob matches the captured source. It assembles one child commit in a temporary bare repository, preserving existing file modes and LF or CRLF line endings on modified files. It checks the changed paths, revalidates source freshness, and atomically writes a ZIP containing the incremental Git bundle and review evidence. The commit uses the approval timestamp so it can be reproduced for the same run.

The workbench and `publish` command use the same GitHub publisher. The workbench first previews the repository, base branch and commit, repair branch, and approved digests without contacting GitHub. The confirmation is bound to the displayed details and the approval record. The publisher imports the prepared bundle in a temporary repository and only creates a new remote repair ref or reuses the exact prepared commit already present. It rechecks the remote base before draft creation and verifies the returned GitHub base SHA. Retries look up the same head branch and evidence marker, including after ambiguous network failures. The PR contains digests and a link to the matching GitHub issue when available. On success, the run stores the confirmed GitHub URL and publication state alongside its sealed evidence.

Evidence v2 also binds issue metadata, root-cause explanation, source revision and the provider usage/limits receipt. Legacy v1 records remain inspectable; real-repository v1 approvals require a new run.

Evidence v3 adds the execution receipt. The worker resolves the configured Docker reference to a local SHA-256 image ID once and passes that ID to every gate. The receipt also records the architecture and test harness SHA-256. Demo receipts identify the local Python version. The worker checks the harness file before and after each gate. [Docker image inspection](https://docs.docker.com/reference/cli/docker/image/inspect/)

Evidence v4 binds the complete candidate history. Request receipts record the model identity when reported, prompt template and input hashes, parameters, usage, response duration, stop reason, patch hash and verification result. Ollama records the installed model digest when available. OpenAI reserves estimated spend in SQLite before dispatch, including retry requests. [Ollama model listing](https://docs.ollama.com/api/tags)

Evidence v5 binds the repository index and change receipt. Docker execution records include the enforced sandbox profile. Disposable snapshots are removed before review. The evidence retains the material needed for local review and Git handoff.

The execution receipt binds the selected Docker image ID, actual Python version, sanitized test plan and exact staged wheel hashes. The source identity binds Python execution metadata. The isolated workload installs the approved wheels from read-only inputs in a bounded temporary filesystem. Optional coverage adds per-file statement counts to each gate receipt.

The review decision binds the exact GitHub destination, commit, patch hash, and evidence hash. A per-run process lock coordinates publication across the API and CLI. GitHub App installation tokens stay in memory and refresh before expiry. SQLite stores signed webhook receipt metadata and deduplicates both delivery IDs and body hashes before processing.

Operational metrics use first worker claims, job and candidate attempts, provider receipts, assessed checks and publication outcomes. Repair rates use completed runs. Queue wait measures submission to first claim. A failing regression counts as accepted when it passes the reproduction evidence gate. Docker timing covers completed test workloads, including offline dependency setup. The worker discards candidate copies during verification and sweeps abandoned directories under the managed workspace.
Local hashes detect accidental alteration and inconsistent artifacts. They do not establish externally verifiable authorship or resist an attacker who can rewrite the entire database and recompute the chain. The evidence directory and database contain source code and should be treated as private.

## API

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/health` | Process readiness |
| GET | `/api/config` | Non-secret capability state and repository IDs |
| GET | `/api/fixtures` | Available curated cases |
| GET / POST | `/api/runs` | List or enqueue repairs. POST accepts an optional `Idempotency-Key` header |
| GET | `/api/runs/{id}` | Run, events, diff, checks and integrity result |
| POST | `/api/runs/{id}/cancel` | Cancel a queued or active repair using an empty JSON object |
| POST | `/api/runs/{id}/review` | Exact-digest approval or rejection |
| GET | `/api/runs/{id}/export/patch` | Unified diff |
| GET | `/api/runs/{id}/export/evidence` | Full JSON record |
| GET | `/api/runs/{id}/export/review` | Markdown review description |
| GET | `/api/metrics` | Local observed run metrics |
| POST | `/api/github/webhook` | Accept a signed GitHub delivery |
| GET | `/api/github/deliveries` | Latest local delivery receipts |

The UI polls every 1.6 seconds. This is adequate for one operator; paginated summaries, event streaming and artifact separation become necessary as run count grows. Current list responses include full logs and file contents.

## Deployment decision

Keep this as a local application while building and validating the execution boundary. A static website or general edge Worker cannot execute repository test workloads. A hosted version needs a control plane plus separately isolated workers, a durable queue, authentication, database ownership and private artifact storage. This repository does not expose the app publicly or register hosting resources.

## Integration references

- [OpenAI Responses create](https://developers.openai.com/api/reference/resources/responses/methods/create): server-side HTTPS request, `store=false`, bounded output, JSON response.
- [Docker run](https://docs.docker.com/engine/containers/run/): network, filesystem, user, capability and resource controls.
- [GitHub issues](https://docs.github.com/en/rest/issues/issues) for issue details.
- [GitHub pull requests](https://docs.github.com/en/rest/pulls/pulls) for explicit draft creation.

## v0.2 inference boundary

The Responses request uses a strict JSON schema for shape and rejects extra keys. Pydantic independently enforces local types, lengths and edit counts before policy checks or execution. Output and response bytes, selected context characters, request timeout and attempt count are bounded. Reported token usage is captured for successful, incomplete and schema-rejected responses when supplied by the provider; missing usage stays unknown. No dollar cap or live-model quality claim is implied.

Ollama sends an original snippet and replacement per edited file. The adapter reconstructs the candidate only when the path was reviewed and the original snippet matches at a single location. It then hands the resulting file to the same policy and verification workflow. The provider receipt records `exact_replacement` as the edit format.

Freshness checks observe local and remote state at specific points. GitHub's draft API accepts a base branch name, so a base update can race the POST. FixForge reports the draft URL and blocks a success result when GitHub returns a different base SHA.
