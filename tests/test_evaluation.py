import json
from collections import Counter

import pytest

from examples.evaluation import benchmark, run as evaluation
from examples.evaluation.corpus import CASES
from examples.evaluation.report import summarize
from fixforge.engine import repair_failure_kind
from fixforge.providers import OllamaUnavailable, ProviderResponseError, ProviderTimeoutError
from fixforge.sandbox import run_tests


@pytest.fixture
def trusted_controls(monkeypatch):
    # Only the project-owned code and hard-coded test responses below run on the host.
    def test_fixture(workspace, trusted, image, label):
        assert trusted is False and image == "sha256:" + "a" * 64
        return run_tests(workspace, True, image, label)

    monkeypatch.setattr(benchmark, "run_tests", test_fixture)
    monkeypatch.setattr("fixforge.engine.run_tests", test_fixture)


@pytest.mark.parametrize("name", CASES)
def test_benchmark_reference_satisfies_held_out_tests(tmp_path, name, trusted_controls):
    assert Counter(case.category for case in CASES.values()) == {
        "logic": 6, "edge": 6, "validation": 6, "api": 6, "regression": 6,
    }
    original = benchmark.validate_control(tmp_path, CASES[name], "sha256:" + "a" * 64, reference=True)
    assert original["report"]["failures"] + original["report"]["errors"] > 0


@pytest.mark.parametrize("integer_math", [True, False])
def test_independent_tests_replace_the_workbench_regression(tmp_path, monkeypatch, integer_math, trusted_controls):
    case = CASES["shipment_count"]
    source = case.files["stock.py"]
    calculation = "(units + capacity - 1) // capacity" if integer_math else "-int(-units / capacity // 1)"
    run = {
        "id": "fixture-candidate", "status": "review", "error": None,
        "files": [{"path": "stock.py", "kind": "modified", "before": source,
                   "after": source.replace("units // capacity", calculation)},
                  {"path": benchmark.REGRESSION_PATH, "after": "raise RuntimeError('Wrong test')"}],
        "checks": [],
    }
    monkeypatch.setattr(benchmark, "verify_record", lambda _: True)
    image = "sha256:" + "a" * 64
    before = benchmark.validate_control(tmp_path, case, image)
    after = benchmark.acceptance_result(tmp_path, case, image, before, run)
    result = benchmark.result_for(run, before, after)
    assert result["resolved"] is integer_math
    assert before["report"]["failures"] == 3
    assert result["independent_after"]["failures"] == (0 if integer_math else 1)


@pytest.mark.parametrize("error,stage,expected", [
    (OllamaUnavailable("Server down"), "plan", "infrastructure_failure"),
    (ProviderTimeoutError("Slow model"), "plan", "inference_failure"),
    (ProviderResponseError("Contract issue", {"stop_reason": "stop"}), "plan", "patch_generation_failure"),
    (ValueError("Invalid syntax"), "patch", "patch_generation_failure"),
    (ValueError("Bad regression"), "reproduce", "verification_failure"),
    (ValueError("Patched tests failed"), "verify", "verification_failure"),
])
def test_benchmark_failure_classification(error, stage, expected):
    assert repair_failure_kind(error, stage) == expected


def test_unavailable_model_is_checkpointed_and_excluded(tmp_path, monkeypatch):
    def unavailable(_endpoint):
        raise OllamaUnavailable("Could not reach the local provider.")

    monkeypatch.setattr(evaluation, "list_ollama_models", unavailable)
    assert evaluation.main(["--output", str(tmp_path), "--case", "shipment_count", "--repeats", "1"]) == 2
    path, = tmp_path.glob("*/report.json")
    first = json.loads(path.read_text(encoding="utf-8"))
    assert first["status"] == "paused"
    assert first["events"][0]["phase"] == "provider_health"
    assert first["summary"]["setup_infrastructure_incidents"] == 1
    assert all(row["eligible"] == 0 and row["pending"] == 1
               for row in first["summary"]["configurations"].values())
    assert evaluation.main(["--resume", str(path)]) == 2
    reopened = json.loads(path.read_text(encoding="utf-8"))
    assert reopened["plan_sha256"] == first["plan_sha256"]
    assert reopened["summary"]["setup_infrastructure_incidents"] == 2


def test_resume_reuses_finished_inference_after_independent_runner_outage(tmp_path, monkeypatch, trusted_controls):
    monkeypatch.setattr("fixforge.engine.resolve_docker_image", lambda _: ("sha256:" + "a" * 64, "amd64"))
    monkeypatch.setattr(evaluation, "resolve_docker_image", lambda _: ("sha256:" + "a" * 64, "amd64"))
    calls = []
    case = CASES["shipment_count"]

    def local_response(path, payload, timeout, *, endpoint):
        assert endpoint == "http://127.0.0.1:11434"
        calls.append(path)
        if path == "/api/tags":
            return {"models": [{"name": "qwen3:4b", "digest": "b" * 64}]}
        if path == "/api/show":
            return {}
        if path == "/api/generate":
            assert "prompt" not in payload and payload["options"]["num_ctx"] == 8192
            return {"done": True}
        assert path == "/api/chat" and "regression" not in payload["format"]["required"]
        work_input = json.loads(payload["messages"][1]["content"])
        assert "supplied_regression" not in work_input
        assert "10**24" not in json.dumps(work_input)
        proposed = {"rationale": "Count a final partial shipment.", "plan": ["Round up using integer division."],
                    "edits": [{"path": "stock.py", "old": "return units // capacity",
                               "new": "return (units + capacity - 1) // capacity"}]}
        return {"done": True, "done_reason": "stop", "message": {"role": "assistant", "content": json.dumps(proposed)},
                "prompt_eval_count": 20, "eval_count": 10}

    monkeypatch.setattr("fixforge.providers.ollama_request", local_response)
    original_acceptance = evaluation.acceptance_result

    def unavailable(*args):
        assert args[-1]["status"] == "review"
        raise benchmark.InfrastructureFailure("docker", "Controlled independent runner outage.")

    monkeypatch.setattr(evaluation, "acceptance_result", unavailable)
    assert evaluation.main(["--output", str(tmp_path), "--case", "shipment_count", "--configuration", "basic",
                            "--repeats", "1", "--context-chars", "16000", "--model", "qwen3:4b",
                            "--endpoint", "http://127.0.0.1:11434"]) == 2
    path, = tmp_path.glob("*/report.json")
    initial = json.loads(path.read_text(encoding="utf-8"))
    trial = initial["trials"]["shipment_count/1/basic"]
    assert trial["infrastructure_failures"][0]["phase"] == "docker"
    assert initial["summary"]["configurations"]["basic"]["eligible"] == 0
    saved_run_id = trial["run_id"]

    monkeypatch.setattr(evaluation, "acceptance_result", original_acceptance)
    assert evaluation.main(["--resume", str(path)]) == 0
    final = json.loads(path.read_text(encoding="utf-8"))
    trial = final["trials"]["shipment_count/1/basic"]
    assert final["status"] == "completed" and trial["run_id"] == saved_run_id
    assert trial["result"]["resolved"] and trial["result"]["valid_patch"] and trial["result"]["regression_passed"]
    assert final["summary"]["configurations"]["basic"]["tokens"]["total_tokens"] == 30
    assert calls.count("/api/chat") == 1 and calls.count("/api/generate") == 2
    assert trial["result"]["independent_after"]["tests"] > 0
    assert final["controls"]["shipment_count"]["acceptance_test_sha256"]
    assert case.acceptance not in json.dumps(trial["result"])


def test_summary_pairs_only_scored_case_seed_combinations():
    def row(name, repeat, resolved):
        result = None if resolved is None else {
            "classification": "successful_repair" if resolved else "verification_failure",
            "resolved": resolved, "valid_patch": True, "regression_passed": resolved,
            "candidate_attempts": 2, "duration_ms": 20,
            "usage": dict(input_tokens=10, output_tokens=5, total_tokens=15, requests_with_usage=1, model_requests=1),
        }
        return dict(case="x", repeat=repeat, configuration=name, result=result,
                    infrastructure_failures=[{"phase": "docker"}] if resolved is None else [])

    trials = [row("regression", 1, False), row("complete", 1, True), row("regression", 2, None), row("complete", 2, False)]
    summary = summarize({"plan": {"configurations": ["regression", "complete"]}, "events": [],
                         "trials": {str(i): trial for i, trial in enumerate(trials)}})
    assert summary["paired_self_correction"] == {
        "matched_trials": 1, "only_complete_resolved": 1, "only_regression_resolved": 0,
        "resolution_delta_percentage_points": 100,
    }
    assert summary["configurations"]["regression"]["valid_patch_rate"]["eligible"] == 1
    assert summary["configurations"]["regression"]["infrastructure_incidents"] == 1
