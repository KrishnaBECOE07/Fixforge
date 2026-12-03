"""Atomic experiment checkpoints and denominator-aware benchmark summaries."""
from __future__ import annotations

import json
import os
from collections import Counter
from pathlib import Path
from statistics import mean


SCHEMA_VERSION = 2
INFRASTRUCTURE_FAILURE = "infrastructure_failure"


def checkpoint(path: Path, report: dict) -> None:
    report["summary"] = summarize(report)
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as target:
        json.dump(report, target, indent=2, allow_nan=False)
        target.write("\n")
        target.flush()
        os.fsync(target.fileno())
    os.replace(temporary, path)


def rate(count: int, total: int) -> dict:
    return {"count": count, "eligible": total, "percent": round(100 * count / total, 2) if total else None}


def average(values: list[int]) -> float | None:
    return round(mean(values), 2) if values else None


def summarize(report: dict) -> dict:
    rows = report["trials"]
    by_profile = {}
    for name in report["plan"]["configurations"]:
        planned = [row for row in rows.values() if row["configuration"] == name]
        finished = [row for row in planned if row.get("result") is not None]
        results = [row["result"] for row in finished]
        successful = [result for result in results if result["resolved"]]
        totals = Counter(result["classification"] for result in results)
        timings = [r["duration_ms"] for r in results if r["duration_ms"] is not None]
        usage = [r["usage"] for r in results]
        by_profile[name] = {
            "planned": len(planned), "eligible": len(finished), "pending": len(planned) - len(finished),
            "infrastructure_incidents": sum(len(row["infrastructure_failures"]) for row in planned) + sum(
                failure["classification"] == INFRASTRUCTURE_FAILURE
                for result in results for failure in result.get("job_failures", [])
            ),
            "outcomes": dict(sorted(totals.items())),
            "independent_resolution_rate": rate(len(successful), len(results)),
            "valid_patch_rate": rate(sum(r["valid_patch"] for r in results), len(results)),
            "regression_pass_rate": rate(sum(r["regression_passed"] for r in results), len(results)),
            "average_attempts_successful": average([r["candidate_attempts"] for r in successful]),
            "average_repair_ms": average(timings), "repairs_with_timing": len(timings),
            "tokens": {key: sum(r[key] for r in usage) for key in ("input_tokens", "output_tokens", "total_tokens")},
            "requests_with_token_counts": sum(r["requests_with_usage"] for r in usage),
            "model_requests": sum(r["model_requests"] for r in usage),
        }

    by_pair = {(row["case"], row["repeat"], row["configuration"]): row["result"]
               for row in rows.values() if row.get("result") is not None}
    pairs = [(regression, by_pair[case, repeat, "complete"]) for (case, repeat, config), regression in by_pair.items()
             if config == "regression" and (case, repeat, "complete") in by_pair]
    gains = sum(not before["resolved"] and after["resolved"] for before, after in pairs)
    losses = sum(before["resolved"] and not after["resolved"] for before, after in pairs)
    return {"configurations": by_profile,
            "setup_infrastructure_incidents": sum(event["classification"] == INFRASTRUCTURE_FAILURE
                                                  for event in report["events"]),
            "paired_self_correction": {
                "matched_trials": len(pairs), "only_complete_resolved": gains, "only_regression_resolved": losses,
                "resolution_delta_percentage_points": round(100 * (gains - losses) / len(pairs), 2) if pairs else None,
            }}
