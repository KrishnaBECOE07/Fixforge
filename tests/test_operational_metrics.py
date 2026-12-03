from fixforge.metrics import operational_metrics


def test_metrics_count_real_requests_and_checks_and_keep_obsolete_fields_optional():
    check = {"label": "Reproduction", "job_attempt": 2, "sequence": 2, "assessment": {"accepted": True},
             "runner": "Docker / network disabled", "duration_ms": 100}
    failed_check = {**check, "label": "Patch verification", "sequence": 3, "assessment": {"accepted": False}}
    first = {"status": "review", "provider": "ollama", "job_attempt": 2, "evidence": {"manifest": "recorded"},
             "created_at": "2026-01-01T00:00:00+00:00", "first_started_at": "2026-01-01T00:00:00.500000+00:00",
             "duration_ms": 2000, "docker_checks": 4, "docker_duration_ms": 600, "checks": [check],
             "repair_attempts": [{"provider": {"dispatched": True, "stop_reason": "timeout"}, "checks": []},
                                 {"provider": {"dispatched": True, "usage": {"input_tokens": 10, "output_tokens": 5,
                                                                             "total_tokens": 15}},
                                  "checks": [check, failed_check]}],
             "publication_attempts": 2, "publication_failures": 1}
    second = {"status": "failed", "provider": "ollama", "duration_ms": 3000}
    third = {"status": "cancelled", "provider": "demo", "duration_ms": 5000}
    report = operational_metrics([first, second, third])
    assert (report["repair_success_rate"], report["p50_repair_ms"], report["p95_repair_ms"]) == (50, 2000, 3000)
    assert report["mean_repair_ms"] == 2500 and report["mean_queue_wait_ms"] == 500
    assert report["model_timeout_rate"] == 50 and report["verification_failure_rate"] == 50
    assert report["retry_rate"] == 100 and report["candidate_retries"] == 1
    assert report["docker_execution_ms"] == 600 and report["mean_docker_check_ms"] == 150
    assert report["total_tokens"] == 15 and report["token_usage_samples"] == 1
    assert report["github_publication_attempts"] == 2 and report["github_publication_failures"] == 1
    assert operational_metrics([])["repair_success_rate"] is None
