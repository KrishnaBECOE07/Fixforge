from collections import Counter, defaultdict
from datetime import datetime
from math import ceil

from .store import ACTIVE_STATUSES

FAILURE_PHASES = {
    "index": "setup",
    "baseline": "baseline",
    "plan": "proposal",
    "reproduce": "reproduction",
    "patch": "verification",
    "verify": "verification",
    "evidence": "evidence",
}


def _mean(values: list[int]) -> int | None:
    return round(sum(values) / len(values)) if values else None


def _percentile(ordered: list[int], fraction: float) -> int | None:
    return ordered[ceil(len(ordered) * fraction) - 1] if ordered else None


def _rate(count: int, total: int) -> float | None:
    return round(100 * count / total, 1) if total else None


def _observed_checks(run: dict) -> list[dict]:
    checks = [*run.get("checks", []), *(check for attempt in run.get("repair_attempts", [])
                                        for check in attempt.get("checks", []))]
    # Reproduction can be reused by subsequent candidates. Count each actual check once.
    unique = {}
    for check in checks:
        if "sequence" in check:
            key = (check["job_attempt"], check["sequence"])
        else:
            key = (check.get("label"), check.get("duration_ms"), check.get("log"))
        unique[key] = check
    return list(unique.values())


def operational_metrics(runs: list[dict]) -> dict:
    complete = [run for run in runs if run["status"] not in ACTIVE_STATUSES | {"cancelled"}]
    verified = sum(bool(run.get("evidence")) for run in complete)
    elapsed = sorted(run["duration_ms"] for run in complete if run.get("duration_ms") is not None)
    waits = []
    model_requests = model_timeouts = retried = started = candidate_retries = 0
    assessed = rejected = docker_checks = docker_ms = 0
    input_tokens = output_tokens = total_tokens = usage_samples = 0
    publication_attempts = publication_failures = 0
    for run in runs:
        if run.get("job_attempt"):
            started += 1
            retried += run["job_attempt"] > 1
        first = run.get("first_started_at") or next(
            (event.get("at") for event in run.get("events", []) if event.get("stage") == "starting"), None)
        if first and run.get("created_at"):
            wait = datetime.fromisoformat(first) - datetime.fromisoformat(run["created_at"])
            waits.append(max(0, round(wait.total_seconds() * 1000)))
        attempts = run.get("repair_attempts", [])
        candidate_retries += max(0, len(attempts) - 1)
        if run["provider"] != "demo":
            receipts = [row["provider"] for row in attempts if row.get("provider")]
            summary = run.get("provider_record") or {}
            if receipts:
                model_requests += sum(bool(row.get("dispatched", row.get("request_id"))) for row in receipts)
                model_timeouts += sum(row.get("stop_reason") == "timeout" for row in receipts)
            else:
                timed_out = failure_category(run) == "provider_timeout"
                request_count = summary.get("attempts", 0) or int(timed_out)
                model_requests += request_count
                model_timeouts += timed_out
            usage = [row.get("usage") for row in receipts] if receipts else [summary.get("usage")]
            for row in filter(None, usage):
                input_tokens += row.get("input_tokens", 0)
                output_tokens += row.get("output_tokens", 0)
                total_tokens += row.get("total_tokens", 0)
                usage_samples += 1
        checks = _observed_checks(run)
        for check in checks:
            if (assessment := check.get("assessment")) is not None:
                assessed += 1
                rejected += not assessment["accepted"]
        historical = [check for check in checks if check.get("runner") == "Docker / network disabled"]
        docker_checks += run.get("docker_checks", len(historical))
        docker_ms += run.get("docker_duration_ms", sum(check.get("duration_ms", 0) for check in historical))
        publication_attempts += run.get("publication_attempts", int(bool(run.get("publication"))))
        publication_failures += run.get("publication_failures", 0)
    return dict(completed=len(complete), verified=verified, repair_success_rate=_rate(verified, len(complete)),
                timed_runs=len(elapsed), mean_repair_ms=_mean(elapsed), p50_repair_ms=_percentile(elapsed, .50),
                p95_repair_ms=_percentile(elapsed, .95), queued_runs_measured=len(waits), mean_queue_wait_ms=_mean(waits),
                model_requests=model_requests, model_timeouts=model_timeouts,
                model_timeout_rate=_rate(model_timeouts, model_requests),
                verification_checks=assessed, verification_failures=rejected,
                verification_failure_rate=_rate(rejected, assessed), started_runs=started, retried_runs=retried,
                retry_rate=_rate(retried, started), candidate_retries=candidate_retries,
                docker_checks=docker_checks, docker_execution_ms=docker_ms,
                mean_docker_check_ms=round(docker_ms / docker_checks) if docker_checks else None,
                input_tokens=input_tokens, output_tokens=output_tokens, total_tokens=total_tokens,
                token_usage_samples=usage_samples, github_publication_attempts=publication_attempts,
                github_publication_failures=publication_failures)


def failure_category(run: dict) -> str:
    if run.get("stage") == "interrupted":
        return "interrupted"
    if (run.get("provider_timed_out")
            or run.get("error") == "Local Ollama did not respond before the request deadline."):
        return "provider_timeout"
    events = run.get("events", [])
    checks = run.get("checks", [])
    if checks and checks[-1].get("timed_out"):
        return "test_timeout"
    for event in reversed(events):
        phase = FAILURE_PHASES.get(event["stage"])
        if phase:
            return phase
    return "unknown"


def model_outcomes(runs: list[dict]) -> list[dict]:
    groups = defaultdict(list)
    for run in runs:
        if run["provider"] == "demo":
            continue
        receipt = run.get("provider_record") or {}
        model = receipt.get("model") or run.get("reviewed_model") or ""
        origin = "operator" if "supplied_regression" in run else "model"
        groups[run["provider"], model, origin].append(run)

    outcomes = []
    for (provider, model, origin), group in sorted(groups.items()):
        completed = [run for run in group if run["status"] not in ACTIVE_STATUSES | {"cancelled"}]
        failures = Counter(failure_category(run) for run in completed if run["status"] == "failed")
        durations = sorted(run["duration_ms"] for run in completed if run.get("duration_ms") is not None)
        outcomes.append(dict(
            provider=provider, model=model or None, regression_origin=origin,
            completed=len(completed), in_progress=sum(run["status"] in ACTIVE_STATUSES for run in group),
            reached_review=sum(run["status"] in {"review", "approved", "rejected"} for run in completed),
            failures=dict(sorted(failures.items())), timed_runs=len(durations),
            p50_duration_ms=_percentile(durations, .50), p95_duration_ms=_percentile(durations, .95),
        ))
    return outcomes
