from __future__ import annotations

import json
import re
import shutil
import sqlite3
import sys
import time
from pathlib import Path

from .config import Settings
from .disclosure import (REVIEW_POLICY_VERSION, contains_credential, expand_reviewed_edits,
                         prepare_disclosure, require_review)
from .fixtures import FIXTURES
from .intelligence import RepositoryIndex, is_test_path, read_sources, safe_path
from .jobs import Worker
from .legacy_index import legacy_disclosure_order
from .policy import REGRESSION_PATH, regression_change, validate_production_edits
from .providers import (OllamaModelUnavailable, OllamaUnavailable, ProviderResponseError, ProviderTimeoutError,
                        TransientProviderError, propose)
from .proposals import parse_proposal
from .provenance import assert_source_current, capture_source, source_revision
from .python_project import prepare_wheels, project_plan, repository_metadata
from .sandbox import SandboxUnavailable, harness_fingerprint, resolve_docker_image, run_tests, test_control, test_inputs
from .store import JobStopped, Store, digest, issue_payload, now
from .verification import assess_baseline, assess_patch, assess_replay, assess_reproduction
from .workspace import discard_candidate, discard_workspace, workspace_path


FEEDBACK_EXCEPTIONS = {"AssertionError", "AttributeError", "IndexError", "KeyError", "NameError",
                       "TypeError", "ValueError", "ZeroDivisionError", "RuntimeError", "ImportError",
                       "ModuleNotFoundError", "SyntaxError"}
TRANSIENT_ERRORS = (TransientProviderError, SandboxUnavailable)


def repair_failure_kind(exc: Exception, stage: str) -> str:
    if isinstance(exc, (OllamaUnavailable, OllamaModelUnavailable, SandboxUnavailable, OSError, sqlite3.Error)):
        return "infrastructure_failure"
    if isinstance(exc, TransientProviderError):
        return "inference_failure"
    if isinstance(exc, ProviderResponseError):
        stop = exc.provider_record.get("stop_reason")
        return "patch_generation_failure" if stop in {"stop", "completed"} else "inference_failure"
    if not isinstance(exc, (ValueError, SyntaxError)):
        return "infrastructure_failure"
    if stage in {"plan", "patch"}:
        return "patch_generation_failure"
    if stage in {"reproduce", "verify", "replay"}:
        return "verification_failure"
    return "infrastructure_failure"


def failure_message(exc: Exception) -> str:
    if isinstance(exc, ValueError):
        return str(exc)[:1000]
    if isinstance(exc, SyntaxError):
        return f"Invalid Python at line {exc.lineno or '?'}"
    return f"{type(exc).__name__}: execution failed; inspect local configuration"


def related_regression(assessment: dict, check: dict, targets: set[tuple[str, str]],
                       sources: dict[str, str]) -> dict:
    if not assessment["accepted"]:
        return assessment
    failures = [row for row in check["report"]["outcomes"].values() if row["outcome"] in {"failed", "error"}]
    for row in failures:
        seen = {(call["path"], call["symbol"]) for call in row.get("production_calls", [])
                if call["path"] in sources and not is_test_path(call["path"])}
        if not seen or (targets and not any(
                path == target_path and (symbol == target or symbol.startswith(target + "."))
                for path, symbol in seen for target_path, target in targets)):
            return {**assessment, "accepted": False,
                    "reason": "The generated regression did not exercise the production behavior named in the issue. "
                              "Supply an operator regression if the defect cannot be linked automatically."}
    return {**assessment, "production_linkage": True}


class Engine:
    def __init__(self, settings: Settings, store: Store):
        self.settings, self.store = settings, store
        self.worker = Worker(settings, store, self._run_job)
        self.repository_index = RepositoryIndex()

    def analyze_source(self, repository: Path | None, files: dict, issue: str, revision: dict) -> tuple[list, dict]:
        key = str(repository.resolve()) if repository else "trusted-fixtures"
        return self.repository_index.analyze(files, issue, revision_key=revision["identity_sha256"], repository_key=key)

    def execute(self, run_id: str) -> None:
        """Synchronous entry point for an individual queued repair."""
        self.worker.work_once(run_id)

    def _disclose(self, run: dict, files: dict, index: list, revision: dict) -> dict:
        return prepare_disclosure(self.settings, run, files, index, revision)

    def _capture(self, repository: Path, destination: Path | None = None) -> tuple[dict, dict]:
        return capture_source(repository, destination)

    def _check_source(self, repository: Path, revision: dict) -> None:
        assert_source_current(repository, revision)

    def _generate(self, run: dict, disclosure: dict, on_request, feedback, locked) -> dict:
        return propose(self.settings, run, disclosure, on_request, feedback, locked)

    def _run_job(self, run_id: str) -> str | None:
        started = time.monotonic()
        try:
            self._execute(run_id, started)
        except (JobStopped, sqlite3.Error):
            raise
        except TRANSIENT_ERRORS as exc:
            prior = self.store.get(run_id).get("prior_execution_ms", 0)
            duration = prior + round((time.monotonic() - started) * 1000)
            self.store.update(run_id, provider_timed_out=isinstance(exc, ProviderTimeoutError),
                              failure_kind=repair_failure_kind(exc, ""),
                              prior_execution_ms=duration, duration_ms=duration)
            return failure_message(exc)
        except Exception as exc:
            message = failure_message(exc)
            current = self.store.get(run_id)
            failure_kind = repair_failure_kind(exc, current["stage"])
            last = (current.get("repair_attempts") or [{}])[-1]
            if last.get("job_attempt") == current.get("job_attempt") and last.get("verification") == "failed":
                failure_kind = last.get("failure_kind") or failure_kind
            self.store.event(run_id, "failed", "Verification stopped", message, status="failed", error=message,
                             failure_kind=failure_kind,
                             duration_ms=current.get("prior_execution_ms", 0) + round((time.monotonic() - started) * 1000))
        return None

    def _execute(self, run_id: str, started: float) -> None:
        run = self.store.get(run_id)
        demo = run["provider"] == "demo"
        job_attempt = run["job_attempt"]
        root = workspace_path(self.settings.data_dir, run_id, job_attempt)
        original = root / "original"
        original.mkdir(parents=True)
        self.store.event(run_id, "index", "Mapping the repository",
                         "Building a bounded source snapshot and mapping Python symbols and dependencies.")
        repository = None
        if demo:
            fixture = FIXTURES[run["fixture_id"]]
            files = {fixture.path: fixture.original, "tests/__init__.py": "",
                     "tests/test_existing.py": fixture.existing_test}
            for relative, content in files.items():
                target = safe_path(original, relative)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
            revision = source_revision(files, dict(kind="trusted_fixture", commit=None, dirty=False,
                                                   git_status_sha256=None))
        else:
            repository = (self.settings.repositories or {}).get(run["repository_id"])
            if repository is None:
                raise ValueError("Repository is not in the server allowlist")
            files, revision = self._capture(repository, original)
            if any(contains_credential(path) or contains_credential(source) for path, source in files.items()):
                raise ValueError("A captured Python file contains a potential credential. Remove it before executing tests.")
        issue = run["title"] + " " + run["body"]
        index, index_receipt = self.analyze_source(repository, files, issue, revision)
        disclosure = None
        if not demo:
            version = run.get("review_policy_version")
            if version == 2:
                disclosure = prepare_disclosure(self.settings, run, files, legacy_disclosure_order(files, issue, version=2),
                                                revision, policy_version=2)
            elif version is None:
                disclosure = prepare_disclosure(self.settings, run, files, legacy_disclosure_order(files, issue),
                                                revision, policy_version=1)
            elif version == REVIEW_POLICY_VERSION:
                disclosure = self._disclose(run, files, index, revision)
            else:
                raise ValueError("The source review policy changed. Review the current context before starting.")
            require_review(run.get("source_review_sha256"), disclosure)
        harness_sha = harness_fingerprint()
        inputs = None
        plan = None
        if demo:
            execution = {"runner": "local Python", "python_version": sys.version.split()[0]}
            image_id = None
        else:
            metadata = repository_metadata(repository)
            if (digest(metadata) if metadata else None) != revision.get("python_metadata_sha256"):
                raise ValueError("Python test configuration changed while taking the snapshot.")
            plan = project_plan(repository, files, metadata, self.settings)
            image_id, architecture = resolve_docker_image(plan["image"])
            execution = {"runner": "Docker", "image_id": image_id,
                         "image_reference": plan["image"], "architecture": architecture}
            inputs = root / "inputs"
            inputs.mkdir()
            pinned = prepare_wheels(plan, self.settings.wheelhouse, inputs / "w")
            if pinned:
                (inputs / "requirements.lock").write_text("\n".join(pinned) + "\n", encoding="utf-8")
            workload_plan = {name: plan[name] for name in ("framework", "python_minor", "requested", "requires_python",
                                                           "testpaths", "pythonpath", "python_files", "test_files", "coverage")}
            (inputs / "plan.json").write_text(json.dumps(workload_plan), encoding="utf-8")
            execution.update(framework=plan["framework"], python_minor=plan["python_minor"],
                             coverage=plan["coverage"], dependency_input=plan["dependency_file"],
                             dependency_lock_sha256=digest(pinned) if pinned else None,
                             test_plan_sha256=digest(workload_plan))
        execution["harness_sha256"] = harness_sha
        test_number = 0

        def execute_check(workspace: Path, label: str) -> dict:
            nonlocal test_number
            self.store.checkpoint(run_id)
            if harness_fingerprint() != harness_sha:
                raise ValueError("Test harness changed during verification. Start a new repair.")
            test_number += 1
            scope = test_control.set((f"fixforge-{run_id}-{job_attempt}-{test_number}",
                                      lambda: self.store.checkpoint(run_id)))
            input_scope = test_inputs.set(inputs)
            try:
                check = run_tests(workspace, demo, image_id or "", label)
            except OSError:
                if not demo:
                    raise SandboxUnavailable("Could not start a Docker test workload.") from None
                raise
            finally:
                test_inputs.reset(input_scope)
                test_control.reset(scope)
            self.store.checkpoint(run_id)
            if harness_fingerprint() != harness_sha:
                raise ValueError("Test harness changed during verification. Start a new repair.")
            if not demo and check["exit_code"] == 125 and check.get("report") is None:
                raise SandboxUnavailable("Docker could not start the test container.")
            check["sequence"] = test_number
            check["job_attempt"] = job_attempt
            if not demo:
                self.store.record_docker_check(run_id, check["duration_ms"])
            return check

        source_sha = digest(files)
        framework = plan["framework"] if plan else "unittest"
        self.store.event(run_id, "baseline", "Checking the starting point",
                         f"Indexed {len(files)} files. Running the existing {framework} suite before making changes.",
                         index=index, index_receipt=index_receipt, source_sha256=source_sha,
                         source_revision=revision, execution_record=execution)
        baseline = execute_check(original, "Existing suite · original code")
        baseline["assessment"] = assess_baseline(baseline)
        if baseline.get("sandbox_profile"):
            execution["sandbox_profile"] = baseline["sandbox_profile"]
        if (baseline.get("report") or {}).get("python_version"):
            execution["python_version"] = baseline["report"]["python_version"]
        self.store.update(run_id, checks=[baseline], execution_record=execution)
        if not baseline["assessment"]["accepted"]:
            raise ValueError(baseline["assessment"]["reason"])

        named = {first or second for first, second in re.findall(
            r"`([A-Za-z_]\w*(?:\.\w+)*)(?:\(\))?`|\b([A-Za-z_]\w*(?:\.\w+)*)\s*\(", issue)}
        named = {name.lower() for name in named}
        targets = {(row["path"], symbol["qualified_name"]) for row in index if not is_test_path(row["path"])
                   for symbol in row["symbols"] if named & {symbol["name"].lower(), symbol["qualified_name"].lower()}}
        proposal, changes, checks, attempts = self._repair(
            run, files, original, root, disclosure, baseline, targets, execute_check,
            frozenset(plan["test_files"]) if plan else frozenset())
        if not demo:
            self._check_source(repository, revision)
        provider = self.store.get(run_id)["provider_record"]
        self.store.event(run_id, "evidence", "Sealing the verification record",
                         "Binding the source snapshot, exact patch, test output, attempts and event history.")
        current = self.store.get(run_id)
        evidence = dict(version=5, generated_at=now(), source_sha256=source_sha,
                        patch_sha256=digest(changes), checks_sha256=digest(checks),
                        source_revision_sha256=digest(revision), provider_record_sha256=digest(provider),
                        execution_record_sha256=digest(execution), repair_attempts_sha256=digest(attempts),
                        repository_index_sha256=digest({"rows": index, "receipt": index_receipt}),
                        issue_sha256=digest(issue_payload(current)),
                        explanation_sha256=digest({"rationale": proposal["rationale"], "plan": proposal["plan"]}),
                        event_head=current["events"][-1]["hash"],
                        execution_mode="trusted_demo" if demo else "docker",
                        provider=provider["model"],
                        contracts={"baseline_passed": True, "regression_failed_before": True,
                                   "full_suite_passed_after": True, "existing_tests_preserved": True,
                                   "test_identities_preserved": True, "failure_classification_passed": True,
                                   "counterfactual_replayed": True, "source_identity_captured": True,
                                   "patch_policy_passed": True, "human_review_required": True},
                        limitations=["Passing tests do not prove semantic correctness or security.",
                                     "Generated regression linkage is heuristic. Review it against the issue.",
                                     "Event hashes detect accidental changes; they are not externally signed attestations.",
                                     "Static policy checks are heuristic, not a security proof."])
        evidence["manifest_sha256"] = digest(evidence)
        discard_workspace(self.settings.data_dir, run_id, job_attempt)
        self.store.event(run_id, "review", "Ready for human review",
                         "Verification contracts passed. Review the diff and evidence before recording a decision.",
                         status="review", evidence=evidence,
                         duration_ms=run.get("prior_execution_ms", 0) + round((time.monotonic() - started) * 1000))

    def _repair(self, run, files, original, root, disclosure, baseline, targets, execute_check, protected_tests):
        run_id, demo = run["id"], run["provider"] == "demo"
        supplied = run.get("supplied_regression")
        locked = run.get("locked_regression")
        regression = locked if locked is not None else supplied
        attempts = run.get("repair_attempts", [])
        maximum = 1 if demo or "repair_policy" not in disclosure else self.settings.repair_attempts
        used = sum(item["verification"] in {"failed", "passed"} or
                   bool((item.get("provider") or {}).get("candidate_sha256")) for item in attempts)
        if used >= maximum:
            raise ValueError("The repair reached its candidate limit before verification completed.")
        feedback = next((item["correction_feedback"] for item in reversed(attempts) if "correction_feedback" in item), None)
        reproduction = None

        for number in range(used + 1, maximum + 1):
            stage = "plan"
            checks = [baseline]
            changes = []
            candidate_name = "patched" if number == 1 else f"patch-{number}"
            replay_name = "rollback" if number == 1 else f"replay-{number}"
            attempt = dict(number=len(attempts) + 1, job_attempt=run["job_attempt"],
                           started_at=now(), verification="in_progress", provider=None, patch_sha256=None)
            attempts.append(attempt)

            def record_request(receipt: dict) -> None:
                attempt["provider"] = dict(receipt)
                self.store.update(run_id, repair_attempts=attempts)

            def finish(outcome: str, error: str | None = None) -> None:
                attempt.update(verification=outcome, finished_at=now(), stage=stage,
                               error=error, checks=checks[1:])
                provider = attempt["provider"]
                if provider:
                    provider = {**provider, "verification": outcome, "patch_sha256": attempt["patch_sha256"]}
                    attempt["provider"] = provider
                    receipts = [item["provider"] for item in attempts if item["provider"] and
                                item["provider"].get("dispatched", bool(item["provider"].get("request_id")))]
                    usage = [item["usage"] for item in receipts if item.get("usage")]
                    summary = {**provider, "attempts": len(receipts),
                               "usage": {key: sum(item[key] for item in usage) for key in usage[0]} if usage else provider.get("usage")}
                else:
                    summary = self.store.get(run_id).get("provider_record")
                self.store.update(run_id, allow_cancelling=True, checks=checks, files=changes,
                                  provider_record=summary, repair_attempts=attempts)

            self.store.event(run_id, "plan", f"Preparing candidate {number} of {maximum}",
                             "Using a deterministic fixture recipe." if demo else
                             "Using the reviewed source and any available verification feedback.",
                             repair_attempts=attempts, files=[], checks=[baseline])
            try:
                if demo:
                    raw = propose(self.settings, run, disclosure)
                else:
                    raw = self._generate(run, disclosure, record_request, feedback, locked)
                if not isinstance(raw, dict):
                    raise ValueError("Repair proposal must be an object")
                attempt["provider"] = raw.get("_provider") or {
                    "model": "deterministic fixture" if demo else disclosure["model"],
                    "usage": dict(input_tokens=0, output_tokens=0, total_tokens=0) if demo else None,
                    "attempts": 0 if demo else 1, "limits": {},
                }
                self.store.update(run_id, allow_cancelling=True, repair_attempts=attempts)
                self.store.checkpoint(run_id)
                proposal = parse_proposal({k: v for k, v in raw.items() if k != "_provider"})
                if not demo and any(contains_credential(content) for content in
                                    [proposal["regression"], *(edit["content"] for edit in proposal["edits"])]):
                    raise ValueError("The candidate contains a potential credential and cannot enter the test sandbox.")
                attempt.update(rationale=proposal["rationale"], plan=proposal["plan"])
                stage = "patch"
                edits = proposal["edits"] if demo else expand_reviewed_edits(proposal["edits"], files, disclosure)
                production = validate_production_edits(original, files, edits, protected_tests=protected_tests)
                attempt["production_patch_sha256"] = digest(production)
                stage = "reproduce"
                if regression is not None and proposal["regression"] != regression:
                    raise ValueError("The repair proposal changed the fixed regression.")
                candidate_test = proposal["regression"]
                attempt["regression_sha256"] = digest(candidate_test)
                regression_edit = regression_change(candidate_test, files)
                if reproduction is None:
                    self.store.event(run_id, stage, "Testing the failure hypothesis",
                                     "The proposed test must demonstrate the reported failure on the original code.",
                                     rationale=proposal["rationale"], plan=proposal["plan"])
                    test_path = safe_path(original, REGRESSION_PATH)
                    test_path.parent.mkdir(parents=True, exist_ok=True)
                    test_path.write_text(candidate_test, encoding="utf-8")
                    before = execute_check(original, "New regression · original code")
                    assessment = assess_reproduction(baseline, before)
                    if not demo and supplied is None:
                        assessment = related_regression(assessment, before, targets, files)
                    before["assessment"] = assessment
                    checks.append(before)
                    if not assessment["accepted"]:
                        raise ValueError(assessment["reason"])
                    reproduction = before
                    regression = candidate_test
                    if supplied is None and not demo:
                        locked = regression
                        self.store.update(run_id, locked_regression=regression)
                else:
                    checks.append(reproduction)

                stage = "patch"
                self.store.event(run_id, stage, "Applying the candidate patch",
                                 "Checking syntax, allowed paths, and exact source before applying the production edits.",
                                 rationale=proposal["rationale"], plan=proposal["plan"])
                changes = [*production, regression_edit]
                attempt["patch_sha256"] = digest(changes)
                if not demo:
                    edited = {change["path"] for change in production}
                    if supplied is None:
                        for row in reproduction["report"]["outcomes"].values():
                            if row["outcome"] in {"failed", "error"} and not any(
                                call["path"] in edited for call in row.get("production_calls", [])
                            ):
                                raise ValueError("The patch does not touch production code exercised by the failing regression.")
                patched = root / candidate_name
                shutil.copytree(original, patched)
                for change in changes:
                    safe_path(patched, change["path"]).write_text(change["after"], encoding="utf-8")
                expected = {**files, **{change["path"]: change["after"] for change in changes}}
                if read_sources(patched) != expected:
                    raise ValueError("The materialized snapshot contains unexpected file changes.")
                stage = "verify"
                self.store.event(run_id, stage, "Checking the counterfactual",
                                 "Running the same named tests and unchanged regression on the patched snapshot.")
                after = execute_check(patched, "Full suite · patched code")
                after["assessment"] = assess_patch(reproduction, after)
                checks.append(after)
                if not after["assessment"]["accepted"]:
                    raise ValueError(after["assessment"]["reason"])

                stage = "replay"
                self.store.event(run_id, "verify", "Replaying the counterfactual",
                                 "Restoring original production code and requiring the same regression failure.")
                rollback = root / replay_name
                shutil.copytree(patched, rollback)
                for change in changes:
                    if change["kind"] == "modified":
                        safe_path(rollback, change["path"]).write_text(change["before"], encoding="utf-8")
                if read_sources(rollback) != {**files, REGRESSION_PATH: candidate_test}:
                    raise ValueError("The replay snapshot differs from the original code and fixed regression.")
                replay = execute_check(rollback, "Counterfactual replay · restored code")
                replay["assessment"] = assess_replay(baseline, reproduction, replay)
                checks.append(replay)
                if not replay["assessment"]["accepted"]:
                    raise ValueError(replay["assessment"]["reason"])
            except JobStopped:
                raise
            except Exception as exc:
                if hasattr(exc, "provider_record"):
                    attempt["provider"] = exc.provider_record
                attempt["failure_kind"] = repair_failure_kind(exc, stage)
                reason = failure_message(exc)
                transient = isinstance(exc, TRANSIENT_ERRORS)
                if (transient or number == maximum
                        or not isinstance(exc, (ValueError, SyntaxError))
                        or (stage == "plan" and not isinstance(exc, ProviderResponseError))
                        or (stage == "reproduce" and regression is not None)
                        or stage == "replay"
                        or "Test harness changed" in reason):
                    finish("transient_failure" if transient else "failed", reason)
                    raise
                failure_rows = (checks[-1].get("report") or {}).get("outcomes", {}).values()
                exceptions = sorted({row.get("exception") for row in failure_rows
                                     if row.get("exception") in FEEDBACK_EXCEPTIONS})
                feedback = {"stage": stage, "reason": reason, "exceptions": exceptions}
                if run["provider"] == "ollama" and changes:
                    patch = "".join(change["diff"] for change in changes if change["kind"] == "modified")[:2000]
                    if not contains_credential(patch):
                        feedback["previous_patch_excerpt"] = patch
                attempt["correction_feedback"] = feedback
                finish("failed", reason)
                continue
            finally:
                discard_candidate(root, candidate_name)
                discard_candidate(root, replay_name)

            finish("passed")
            return proposal, changes, checks, attempts
        raise RuntimeError("Repair attempt limit reached")


def review_markdown(run: dict) -> str:
    evidence = run.get("evidence") or {}
    revision = run.get("source_revision") or {}
    provider = run.get("provider_record") or {}
    execution = run.get("execution_record") or {}
    regression_author = ("Operator-supplied" if "supplied_regression" in run else
                         "Curated fixture" if run["provider"] == "demo" else "Model-generated")
    rows = "\n".join(f"| {c['label']} | {'PASS' if c['passed'] else 'FAIL (expected counterfactual)' if (c.get('assessment') or {}).get('accepted') else 'FAIL'} | "
                     f"{(c.get('report') or {}).get('tests', 'n/a')} | {c['duration_ms']} ms |" for c in run["checks"])
    return (f"# Fix: {run['title']}\n\nRepository: {run['repo']}\nRun: `{run['id']}`\n\n"
            f"## Root cause and change\n\n{run.get('rationale', 'Verification did not complete.')}\n\n"
            f"## Verification\n\nRegression test: {regression_author}\n\n"
            f"| Check | Result | Tests | Duration |\n|---|---|---|---|\n{rows}\n\n"
            f"## Evidence\n\nSource snapshot: `{evidence.get('source_sha256', 'unverified')}`\n\n"
            f"Git commit: `{revision.get('commit') or 'not available / curated fixture'}`\n\n"
            f"Source identity: `{revision.get('identity_sha256', 'legacy record')}`\n\n"
            f"Sandbox image ID: `{execution.get('image_id', 'not recorded / curated fixture')}`\n\n"
            f"Test harness: `{execution.get('harness_sha256', 'legacy record')}`\n\n"
            f"Patch: `{evidence.get('patch_sha256', 'unverified')}`\n\n"
            f"Manifest: `{evidence.get('manifest_sha256', 'unverified')}`\n\n"
            f"Mode: {run['provider']}\nDecision: {(run.get('decision') or {}).get('action', 'pending')}\n\n"
            f"Provider usage: `{provider.get('usage')}`\n\n"
            "## Review notes\n\nPassing tests do not prove correctness. Check issue scope and edge cases. "
            "This package records local verification. GitHub publication uses the separate publish command.\n")
