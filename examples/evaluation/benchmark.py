"""Execute benchmark configurations with the repair engine and isolated acceptance tests."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory

from fixforge.config import Settings
from fixforge.disclosure import REVIEW_POLICY_VERSION, prepare_disclosure, require_review
from fixforge.engine import Engine
from fixforge.intelligence import index_repository, read_sources, safe_path, snapshot
from fixforge.policy import REGRESSION_PATH
from fixforge.provenance import source_revision
from fixforge.providers import propose_ollama
from fixforge.sandbox import SandboxUnavailable, run_tests
from fixforge.store import ACTIVE_STATUSES, Store, digest, verify_record
from fixforge.verification import assess_baseline, assess_patch, assess_reproduction, valid_report

from .corpus import Case
from .report import INFRASTRUCTURE_FAILURE


@dataclass(frozen=True)
class Configuration:
    ranked: bool
    regression: str
    corrections: bool


CONFIGURATIONS = {
    "basic": Configuration(False, "held_out_example", False),
    "indexed": Configuration(True, "held_out_example", False),
    "regression": Configuration(True, "generated", False),
    "feedback": Configuration(False, "generated", True),
    "complete": Configuration(True, "generated", True),
    "operator": Configuration(True, "operator", True),
}
DEFAULT_CONFIGURATIONS = ("basic", "indexed", "regression", "feedback", "complete")


class InfrastructureFailure(ValueError):
    def __init__(self, phase: str, message: str, *, retry_repair: bool = False):
        super().__init__(message)
        self.phase = phase
        self.retry_repair = retry_repair


class BenchmarkEngine(Engine):
    """Run ablations locally without adding experimental modes to the public API."""

    def __init__(self, settings: Settings, store: Store, configuration: Configuration):
        super().__init__(settings, store)
        self.configuration = configuration

    def _capture(self, repository: Path, destination: Path | None = None) -> tuple[dict, dict]:
        files = read_sources(repository) if destination is None else snapshot(repository, destination)
        revision = source_revision(files, {"kind": "directory", "commit": None, "dirty": None, "git_status_sha256": None})
        return files, revision

    def _check_source(self, repository: Path, revision: dict) -> None:
        if self._capture(repository)[1]["identity_sha256"] != revision["identity_sha256"]:
            raise InfrastructureFailure("fixture", "The benchmark fixture changed during repair.")

    def _disclose(self, run: dict, files: dict, index: list, revision: dict) -> dict:
        config = self.configuration
        if not config.ranked:
            terms = set(re.findall(r"[a-z][a-z0-9_]{2,}", (run["title"] + " " + run["body"]).lower()))

            def relevance(path: str) -> tuple[int, str]:
                tokens = set(re.findall(r"[a-z][a-z0-9_]{2,}", (path + " " + files[path]).lower()))
                return -len(terms & tokens), path

            index = [{"path": path} for path in sorted(files, key=relevance)]
        visible = dict(run)
        held = visible.pop("supplied_regression") if config.regression == "held_out_example" else None
        disclosure = prepare_disclosure(self.settings, visible, files, index, revision)
        disclosure.pop("sha256")
        disclosure["experiment"] = {**vars(config), "seed": self.settings.ollama_seed,
                                    "held_example_sha256": digest(held) if held is not None else None}
        return {**disclosure, "sha256": digest(disclosure)}

    def _generate(self, run: dict, disclosure: dict, on_request, feedback, locked) -> dict:
        if self.configuration.regression != "held_out_example":
            return super()._generate(run, disclosure, on_request, feedback, locked)
        require_review(run.get("source_review_sha256"), disclosure)
        return propose_ollama(self.settings, disclosure, disclosure["input"], on_request,
                              held_regression=run["supplied_regression"])

    def prepare(self, key: str, case_id: str, case: Case, repository: Path) -> dict:
        existing = self.store.existing_submission(key, key)
        if existing is not None:
            return existing
        values = {"provider": "ollama", "repository_id": case_id, "repo": case_id, "number": None,
                  "fixture_id": None, "title": case.title, "body": case.issue, "tags": ["benchmark"],
                  "review_policy_version": REVIEW_POLICY_VERSION, "reviewed_model": self.settings.ollama_model}
        if self.configuration.regression in {"operator", "held_out_example"}:
            values["supplied_regression"] = case.example_test
        files, revision = self._capture(repository)
        index = index_repository(files, case.title + " " + case.issue, revision_key=revision["identity_sha256"])
        disclosure = self._disclose(values, files, index, revision)
        return self.store.create(idempotency_key=key, request_sha256=key,
                                 source_review_sha256=disclosure["sha256"], **values)


def write_files(destination: Path, files: dict[str, str]) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    for relative, content in files.items():
        path = safe_path(destination, relative)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")


def materialize(destination: Path, case: Case) -> Path:
    destination.mkdir(parents=True, exist_ok=True)
    missing = {name: source for name, source in case.files.items() if not safe_path(destination, name).exists()}
    write_files(destination, missing)
    if read_sources(destination) != case.files:
        raise InfrastructureFailure("fixture", "The benchmark fixture differs from the catalog. Restore it before resuming.")
    return destination


def check(workspace: Path, image: str, label: str) -> dict:
    try:
        result = run_tests(workspace, False, image, label)
    except (OSError, SandboxUnavailable) as exc:
        raise InfrastructureFailure("docker", "Docker could not start the independent test workload.") from exc
    if result["exit_code"] == 125 and result.get("report") is None:
        detail = result["log"].splitlines()[:1] or ["No Docker output was recorded."]
        raise InfrastructureFailure("docker", f"Docker rejected the independent test workload. {detail[0][:300]}")
    return result


def validate_control(output: Path, case: Case, image: str, *, reference: bool = False) -> dict:
    with TemporaryDirectory(prefix="h-", dir=output) as directory:
        root = Path(directory)

        def check_snapshot(name: str, label: str, files: dict[str, str]) -> dict:
            workspace = root / name
            write_files(workspace, files)
            result = check(workspace, image, label)
            if result["timed_out"] or not valid_report(result):
                detail = result["log"].splitlines()[-1:] or ["No test output was recorded."]
                raise InfrastructureFailure("docker", f"{label} returned incomplete test evidence "
                                            f"(exit {result['exit_code']}). {detail[0][:240]}")
            return result

        baseline = check_snapshot("o", "Public tests · original code", case.files)
        if not assess_baseline(baseline)["accepted"]:
            raise InfrastructureFailure("fixture", "The original fixture failed its public control tests.")
        example_files = {**case.files, REGRESSION_PATH: case.example_test}
        example = check_snapshot("e", "Issue example · original code", example_files)
        if not assess_reproduction(baseline, example)["accepted"]:
            raise InfrastructureFailure("fixture", "The issue example did not reproduce on its original fixture.")
        acceptance_files = {**case.files, REGRESSION_PATH: case.acceptance}
        before = check_snapshot("a", "Independent acceptance · original code", acceptance_files)
        reproduction = assess_reproduction(baseline, before)
        if not reproduction["accepted"]:
            reason = reproduction["reason"]
            raise InfrastructureFailure("fixture", f"The independent tests did not reproduce the defect. {reason}")
        if reference:
            fixed = check_snapshot("f", "Independent acceptance · fixed reference", {**acceptance_files, **case.reference})
            if not assess_patch(before, fixed)["accepted"]:
                raise InfrastructureFailure("fixture", "The reference failed its public or independent acceptance tests.")
            fixed_example = check_snapshot("g", "Issue example · fixed reference", {**example_files, **case.reference})
            if not assess_patch(example, fixed_example)["accepted"]:
                raise InfrastructureFailure("fixture", "The reference failed the issue example.")
    return before


def execute(engine: BenchmarkEngine, run_id: str) -> dict:
    # A resumed process reuses the same SQLite run and waits for any surviving lease.
    while True:
        run = engine.store.get(run_id)
        if run["status"] not in ACTIVE_STATUSES:
            return run
        if not engine.worker.work_once(run_id):
            time.sleep(0.25)


def acceptance_result(output: Path, case: Case, image: str, before: dict, run: dict) -> dict | None:
    if run["status"] != "review":
        return None
    if not verify_record(run):
        raise InfrastructureFailure("evidence", "The workbench evidence failed its integrity check.")
    with TemporaryDirectory(prefix="h-", dir=output) as directory:
        workspace = Path(directory) / "patched"
        write_files(workspace, case.files)
        for change in run["files"]:
            if change["path"] != REGRESSION_PATH:
                if change["kind"] != "modified" or case.files.get(change["path"]) != change["before"]:
                    raise InfrastructureFailure("evidence", "A verified patch did not match the held-out fixture.")
                safe_path(workspace, change["path"]).write_text(change["after"], encoding="utf-8", newline="\n")
        write_files(workspace, {REGRESSION_PATH: case.acceptance})
        return check(workspace, image, "Independent acceptance · patched code")


def result_for(run: dict, before: dict, after: dict | None) -> dict:
    attempts = run.get("repair_attempts", [])
    outcome = run.get("failure_kind")
    if outcome == INFRASTRUCTURE_FAILURE or run["status"] == "cancelled" or run.get("stage") == "interrupted":
        raise InfrastructureFailure("repair", run.get("error") or "The repair was interrupted.", retry_repair=True)
    reached_review = run["status"] == "review"
    resolved = bool(reached_review and after and assess_patch(before, after)["accepted"])
    if reached_review:
        outcome = "successful_repair" if resolved else "verification_failure"
    if outcome not in {"successful_repair", "inference_failure", "patch_generation_failure", "verification_failure"}:
        raise InfrastructureFailure("repair", run.get("error") or "The repair stopped before a scored outcome.",
                                    retry_repair=True)

    receipts = [receipt for item in attempts if (receipt := item.get("provider")) and receipt.get("dispatched")]
    reported = [receipt["usage"] for receipt in receipts if receipt.get("usage") is not None]
    usage = {key: sum(row[key] for row in reported) for key in ("input_tokens", "output_tokens", "total_tokens")}
    usage.update(model_requests=len(receipts), requests_with_usage=len(reported))
    return dict(run_id=run["id"], classification=outcome, resolved=resolved, reached_review=reached_review,
                error=run.get("error"), duration_ms=run.get("duration_ms"), usage=usage,
                job_failures=run.get("job_failures", []),
                valid_patch=any(item.get("production_patch_sha256") for item in attempts),
                regression_passed=any(
                    check["label"].startswith("Full suite") and check.get("assessment", {}).get("accepted")
                    for check in run["checks"]
                ),
                candidate_attempts=sum(item["verification"] in {"passed", "failed"} or
                                       bool((item.get("provider") or {}).get("candidate_sha256")) for item in attempts),
                source_sha256=run.get("source_sha256"), independent_test_ids=before["report"]["test_ids"],
                independent_after=after["report"] if after else None)


def engine_for(settings: Settings, store: Store, name: str, repeat: int) -> BenchmarkEngine:
    profile = CONFIGURATIONS[name]
    return BenchmarkEngine(replace(settings, repair_attempts=settings.repair_attempts if profile.corrections else 1,
                                   ollama_seed=repeat - 1), store, profile)
