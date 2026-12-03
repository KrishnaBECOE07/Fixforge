# Security and trust boundaries

FixForge v0.2 is a single-user loopback development application. It is not a hostile-code execution service and must not be exposed to the public network.

## Boundaries

1. **User intent vs external data.** Issue descriptions, repository comments, supplied regression code and model responses are data. None may grant access or alter repair policy. The control plane defines permissions independently of the model.
2. **Control plane vs workload.** API and GitHub credentials stay in server environment. They are not injected into the test container. The planner has no executable tools and returns a bounded proposed edit.
3. **Original checkout vs snapshot.** Browser requests select a server-registered repository ID. The engine reads a bounded copy; it does not write into the source checkout. Hidden paths, traversal, symlinks and known dependency/build directories are excluded.
4. **Candidate vs verified patch.** Existing tests cannot be edited. A regression must fail on original production code, existing named tests must remain green, and the identical named suite must pass after changes. Restored-code replay must bring back the same failure signature. Failed or incomplete work cannot be approved or exported as verified evidence.
5. **Verified patch and publication.** The local decision binds the patch, source commit, evidence digest, repository and base branch. Approval and publication revalidate source freshness. Short-lived GitHub App tokens grant repository-scoped access and stay in memory. FixForge publishes a repair branch and draft PR after explicit confirmation. The operator manages merge permissions and GitHub branch rules.

## Docker runner

Real runs require a local Linux Docker daemon using a Unix socket or Windows named pipe. The runner requires seccomp and Docker CPU, memory, swap and PID controls. It applies Docker's enforcing AppArmor profile where the daemon advertises AppArmor. Before importing repository code, the harness checks UID and GID 65534, its private PID namespace, loopback-only interfaces, read-only mounts, seccomp, empty effective capabilities and no-new-privileges. [Docker seccomp](https://docs.docker.com/engine/security/seccomp/) · [Docker AppArmor](https://docs.docker.com/engine/security/apparmor/)

The workload has one CPU, 256 MiB RAM with swap disabled, 64 PIDs and a 30-second deadline. Networking and shared memory IPC are disabled. Writes use a bounded 32 MiB scratch mount and an optional 96 MiB package mount that permits native Python extensions. The image must be pre-pulled and must declare no volumes. The workload gets a minimal environment, and the source, harness, and wheel inputs are mounted read-only. Docker credentials and its socket stay on the control-plane side. Logs are capped at 1 MiB on the daemon and a 256 KB tail in the evidence. The runner terminates the workload container on cancellation and timeout.

Snapshots include bounded, regular Python files. FixForge reads allowlisted Python metadata to derive the execution plan. Symlinks, junctions, hard links, Git metadata, archives, and raw dependency manifests stay outside the workload. The engine screens captured source and candidate edits for recognizable credentials. The operator supplies approved Linux wheels in a private directory outside registered repositories. FixForge stages matching wheels, installs them offline by hash, and disables automatic loading of installed pytest plugins.

FixForge disables Git hooks and executable checkout filters for its inspection and handoff operations. Publication reads a single size-bounded Git bundle from an approved local package, verifies its digest, and imports it in a disposable bare repository. The runner does not extract repository archives.

These restrictions reduce the impact of mistakes; containers share a kernel and are not a complete boundary against malicious code. A hostile repository may tamper with Python internals, test discovery or output. Before a shared service, introduce stronger isolation, report collection outside the workload, pinned image digests, dedicated ephemeral workers and independent security review.

Only built-in deterministic fixture recipes can use local Python. Issue text and arbitrary user paths cannot opt into that mode. Never add a host execution fallback when Docker fails.

## Local web boundary

The launch command permits loopback binding only. The API validates Host against local names, rejects cross-origin writes, requires JSON for mutations, sends no permissive CORS policy, escapes content through React and sets basic browser security headers. The Vite development origin on port 5173 is explicitly allowed. These are defenses for a local tool, not a substitute for authenticated multi-user authorization.

## Data and retention

`.fixforge/` contains diffs, issue content, test logs, review notes and an SQLite database. `.env` contains credentials. Both are ignored by Git. AI repairs require a local review of the exact issue text, selected source and any supplied regression. FixForge detects common credential formats and some literal secret assignments. Credentials may also appear in forms the scanner cannot identify. The Ollama adapter connects directly to loopback and rejects models listed as remote. Cloud inference uses the separate opt-in OpenAI configuration.

The worker deletes candidate and replay copies after verification, discards the remaining attempt files before review, and sweeps managed workspaces at startup and during operation. It checks the per-run process lock before removing stale directories. Evidence, handoff archives and legacy snapshots remain local data managed by the operator. Set `FIXFORGE_DATA_DIR` outside synced storage for private work.

An optional HTTPS relay can forward only the webhook route with the original request body and signature headers. FixForge checks HMAC before parsing, rejects replays and stores delivery metadata and a body digest. Keep the App key, webhook secret and all other workbench routes private.

## Known limitations

- AST safety checks are heuristic and bypassable. They are a rejection filter, not a sandbox or a security proof.
- New tests can be weak, irrelevant or manipulated despite fail-before/pass-after checks. Human review, hidden evaluation and an independent verifier remain necessary.
- Failure classification rejects collection/import/environment and test-authoring errors as defect evidence. This is conservative, not a causal or semantic correctness proof. In-process Python tests can still tamper with Python internals; shared hostile workloads need stronger report isolation.
- Git and content checks observe state at capture, evidence sealing, approval and publication. The draft API can race a base update. FixForge checks the returned base and reports a mismatch for human review.
- Evidence uses local hashes, not cryptographic signatures or external timestamping.
- SQLite leases and local process locks coordinate workers on one machine. Authentication and shared hostile-workload isolation are outside the local deployment model.
- No arbitrary package installation or test command selection is supported.
- No production security guarantees are made from passing unit tests or Docker flag inspection.

Keep secrets out of issue text, source and test output. When reporting a vulnerability, provide a minimal local reproduction without real credentials or private repository data.
