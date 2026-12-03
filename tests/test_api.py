import time

import pytest
from fastapi.testclient import TestClient

from fixforge.api import create_app
from fixforge.config import GitHubTarget, Settings
from conftest import CLOUD_BUDGET


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(Settings(data_dir=tmp_path))) as client:
        yield client


def test_api_full_review_and_export(client):
    assert client.get("/api/health").json()["status"] == "ok"
    fixtures = client.get("/api/fixtures").json()
    assert len(fixtures) == 4
    assert [fixture["id"] for fixture in fixtures if fixture["expected_outcome"] == "blocked"] == ["payment-overfit"]
    response = client.post("/api/runs", json={"provider": "demo", "fixture_id": "payment-zero"})
    assert response.status_code == 202
    run_id = response.json()["id"]
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        run = client.get(f"/api/runs/{run_id}").json()
        if run["status"] not in {"queued", "running"}:
            break
        time.sleep(.05)
    assert run["status"] == "review", run
    assert run["integrity_valid"]
    for kind in ("patch", "review", "evidence"):
        exported = client.get(f"/api/runs/{run_id}/export/{kind}")
        assert exported.status_code == 200 and "attachment" in exported.headers["content-disposition"]
    patch = client.get(f"/api/runs/{run_id}/export/patch").text
    assert "+++ b/payments.py" in patch and "test_fixforge_regression.py" in patch
    response = client.post(f"/api/runs/{run_id}/review", json={"decision": "approve", "patch_sha256": run["evidence"]["patch_sha256"]})
    assert response.status_code == 200 and response.json()["status"] == "approved"
    metrics = client.get("/api/metrics").json()
    assert metrics["approved"] == 1
    assert metrics["model_outcomes"] == []


def test_incorrect_patch_challenge_stops_before_replay_or_approval(client):
    response = client.post("/api/runs", json={"provider": "demo", "fixture_id": "payment-overfit"})
    assert response.status_code == 202
    endpoint = f"/api/runs/{response.json()['id']}"
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        run = client.get(endpoint).json()
        if run["status"] not in {"queued", "running"}:
            break
        time.sleep(.05)

    assert run["status"] == "failed" and run["expected_outcome"] == "blocked"
    assert [check["assessment"]["accepted"] for check in run["checks"]] == [True, True, False]
    outcomes = run["checks"][2]["report"]["outcomes"]
    assert next(row for name, row in outcomes.items() if name.endswith("test_zero_invoice"))["outcome"] == "passed"
    assert next(row for name, row in outcomes.items() if name.endswith("test_normal_fee"))["outcome"] == "failed"
    assert run["evidence"] is None and run["decision"] is None
    assert client.get(f"{endpoint}/export/patch").status_code == 409
    assert client.post(f"{endpoint}/review", json={"decision": "approve", "patch_sha256": "a" * 64}).status_code == 409


def test_model_outcomes_include_timeouts_and_keep_regression_authors_separate(client):
    client.app.state.engine.worker.stop()
    store = client.app.state.store

    def create(provider="ollama", **fields):
        return store.create(provider=provider, title="Example", repo="pilot", **fields)["id"]

    model = {"reviewed_model": "qwen3:4b"}
    store.update(create(**model), status="rejected", provider_record={"model": "qwen3:4b"}, duration_ms=1000)
    store.update(create(**model), status="failed", provider_timed_out=True, duration_ms=8000)
    store.update(create(**model), status="failed", stage="interrupted")
    store.update(create(**model), status="failed", checks=[{"timed_out": True}], duration_ms=3000)
    store.update(create(**model, supplied_regression="operator test"), status="review", duration_ms=2000)
    create(**model, supplied_regression="operator test")
    store.update(create(), status="failed", error="Local Ollama did not respond before the request deadline.")
    legacy = create(provider="openai")
    store.event(legacy, "reproduce", "Regression", "Running the test")
    store.event(legacy, "failed", "Stopped", "Regression blocked", status="failed")

    response = client.get("/api/metrics")
    assert response.status_code == 200
    assert response.json()["ai_runs"] == 8
    unknown_model, generated, supplied, legacy_openai = response.json()["model_outcomes"]
    assert unknown_model["model"] is None and unknown_model["failures"] == {"provider_timeout": 1}
    assert legacy_openai["model"] is None and legacy_openai["failures"] == {"reproduction": 1}
    assert generated == {
        "provider": "ollama", "model": "qwen3:4b", "regression_origin": "model",
        "completed": 4, "in_progress": 0, "reached_review": 1,
        "failures": {"interrupted": 1, "provider_timeout": 1, "test_timeout": 1},
        "timed_runs": 3, "p50_duration_ms": 3000, "p95_duration_ms": 8000,
    }
    assert supplied["regression_origin"] == "operator"
    assert (supplied["reached_review"], supplied["completed"], supplied["in_progress"]) == (1, 1, 1)


def test_api_rejects_unconfigured_ai_and_unknown_fixture(client):
    assert client.post("/api/runs", json={"provider": "openai"}).status_code == 409
    assert client.post("/api/runs", json={"fixture_id": "nonexistent"}).status_code == 422
    assert client.get("/api/runs/not-found").status_code == 404
    config = client.get("/api/config").json()
    assert config["ai_provider"] == "ollama" and not config["providers"]["openai"]["configured"]
    assert "api_key" not in client.get("/api/config").text


def test_cross_site_writes_and_dns_rebinding_are_rejected(client):
    assert client.post("/api/runs", json={}, headers={"origin": "https://attacker.example"}).status_code == 403
    assert client.post("/api/runs", content="{}", headers={"content-type": "text/plain"}).status_code == 415
    assert client.get("/api/health", headers={"host": "attacker.example"}).status_code == 403


def test_unverified_run_cannot_export_or_approve(client):
    store = client.app.state.store
    run = store.create(provider="demo", repo="test", title="not ready", body="test", number=None)
    assert client.get(f"/api/runs/{run['id']}/export/evidence").status_code == 409
    assert client.post(f"/api/runs/{run['id']}/review", json={"decision": "approve", "patch_sha256": "a" * 64}).status_code == 409


@pytest.fixture
def preview_repository(tmp_path):
    source = tmp_path / "checkout"
    source.mkdir()
    (source / "app.py").write_text("value = 1\n")
    (source / "tests").mkdir()
    (source / "tests" / "test_app.py").write_text("import unittest\n")
    (source / ".env").write_text("PRIVATE_VALUE=not-in-preview\n")
    issue = {"repository_id": "pilot", "title": "Fix boundary", "body": "Exact values should stay unchanged."}
    return source, issue


@pytest.mark.parametrize("location", ["issue", "source"])
def test_source_preview_blocks_suspected_credentials_without_echoing_them(tmp_path, preview_repository, location):
    source, issue = preview_repository
    credential = "api_key = 'synthetic-credential-1234'"
    if location == "issue":
        issue["body"] = credential
    else:
        (source / "app.py").write_text(credential)
    settings = Settings(data_dir=tmp_path / "data", repositories={"pilot": source})
    with TestClient(create_app(settings)) as client:
        response = client.post("/api/source-preview", json=issue)
        assert response.status_code == 422
        assert "Potential credential" in response.json()["detail"]
        assert "synthetic-credential-1234" not in response.text
        assert client.get("/api/runs").json() == []


@pytest.mark.parametrize("changed", ["source", "issue", "github_issue"])
def test_unreviewed_and_stale_source_cannot_be_queued(tmp_path, monkeypatch, preview_repository, changed):
    source, issue = preview_repository
    monkeypatch.setattr("fixforge.api.docker_available", lambda: True)
    github = {"title": issue["title"], "body": issue["body"], "repo": "a / b", "number": 1}
    if changed == "github_issue":
        issue["issue_url"] = "https://github.com/a/b/issues/1"
        monkeypatch.setattr("fixforge.api.read_github_issue", lambda url, token, **options: {**github, "issue_url": url})
    settings = Settings(data_dir=tmp_path / "data", api_key="test-only", repositories={"pilot": source},
                        github_targets={"pilot": GitHubTarget("a/b", "main")})
    with TestClient(create_app(settings)) as client:
        response = client.post("/api/source-preview", json=issue)
        assert response.status_code == 200
        preview = response.json()
        assert {item["path"]: item["source"] for item in preview["input"]["untrusted_repository"]} == {
            "app.py": "value = 1\n", "tests/test_app.py": "import unittest\n",
        }
        assert preview["issue_url"] == issue.get("issue_url")
        run = {**issue, "provider": "openai"}
        assert client.post("/api/runs", json=run).status_code == 409
        if changed == "source":
            (source / "app.py").write_text("value = 2\n")
        elif changed == "github_issue":
            github["body"] = "Changed on GitHub."
        else:
            run["body"] = "Changed locally."
        response = client.post("/api/runs", json={**run, "source_review_sha256": preview["sha256"]})
        assert response.status_code == 409
        assert "changed since review" in response.json()["detail"]
        assert client.get("/api/runs").json() == []


def test_github_issue_must_match_the_configured_checkout(tmp_path, monkeypatch, preview_repository):
    source, issue = preview_repository
    issue["issue_url"] = "https://github.com/another/repository/issues/1"
    settings = Settings(data_dir=tmp_path / "data", api_key="test-only", repositories={"pilot": source},
                        github_targets={"pilot": GitHubTarget("owner/pilot", "main")}, **CLOUD_BUDGET)
    monkeypatch.setattr("fixforge.providers.http.client.HTTPSConnection",
                        lambda *_args, **_kwargs: pytest.fail("Mismatched issue reached GitHub"))
    monkeypatch.setattr("fixforge.api.capture_source", lambda *_: pytest.fail("Mismatched issue reached the checkout"))
    with TestClient(create_app(settings)) as client:
        responses = [client.post("/api/source-preview", json=issue),
                     client.post("/api/runs", json={**issue, "provider": "openai", "source_review_sha256": "a" * 64})]
        assert all(response.status_code == 422 and "owner/pilot" in response.json()["detail"] for response in responses)
        assert client.get("/api/runs").json() == []


def test_worker_rejects_drift_after_queueing_before_docker_or_inference(tmp_path, monkeypatch, preview_repository):
    source, issue = preview_repository
    monkeypatch.setattr("fixforge.api.docker_available", lambda: True)
    monkeypatch.setattr("fixforge.api.resolve_docker_image", lambda _: ("sha256:" + "a" * 64, "amd64"))
    monkeypatch.setattr("fixforge.api.check_openai_model", lambda _: None)
    monkeypatch.setattr("fixforge.engine.resolve_docker_image", lambda _: pytest.fail("Worker reached Docker"))
    monkeypatch.setattr("urllib.request.urlopen", lambda *args, **kwargs: pytest.fail("Worker reached inference"))
    settings = Settings(data_dir=tmp_path / "data", api_key="test-only", repositories={"pilot": source},
                        inference_provider="openai", **CLOUD_BUDGET)
    app = create_app(settings)
    execute = app.state.engine.worker.execute

    def execute_after_change(run_id):
        (source / "app.py").write_text("value = 2\n")
        return execute(run_id)

    monkeypatch.setattr(app.state.engine.worker, "execute", execute_after_change)
    with TestClient(app) as client:
        preview = client.post("/api/source-preview", json=issue).json()
        response = client.post("/api/runs", json={**issue, "provider": "openai",
                                                "source_review_sha256": preview["sha256"]})
        assert response.status_code == 202
        run_id = response.json()["id"]
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            run = app.state.store.get(run_id)
            if run["status"] == "failed":
                break
            time.sleep(.025)
    assert run["status"] == "failed" and "changed since review" in run["error"]
    assert run["checks"] == []


def test_source_review_cannot_move_from_local_ollama_to_openai(tmp_path, monkeypatch, preview_repository):
    source, issue = preview_repository
    monkeypatch.setattr("fixforge.api.docker_available", lambda: True)
    settings = Settings(data_dir=tmp_path / "data", api_key="test-only", model="same-model",
                        ollama_model="same-model", repositories={"pilot": source}, inference_provider="ollama")
    with TestClient(create_app(settings)) as client:
        preview = client.post("/api/source-preview", json=issue).json()
        assert preview["provider"] == "ollama"
        response = client.post("/api/runs", json={**issue, "provider": "openai",
                                                "source_review_sha256": preview["sha256"]})
        assert response.status_code == 409
        assert "changed since review" in response.json()["detail"]
        assert client.get("/api/runs").json() == []


@pytest.mark.parametrize("regression, error", [
    ("class Unfinished(", "invalid Python syntax"),
    ('api_key = "example-credential"\n', "Potential credential"),
])
def test_supplied_regression_requires_valid_source_review(tmp_path, preview_repository, regression, error):
    source, issue = preview_repository
    settings = Settings(data_dir=tmp_path / "data", repositories={"pilot": source}, inference_provider="ollama")
    with TestClient(create_app(settings)) as client:
        preview = client.post("/api/source-preview", json={**issue, "supplied_regression": regression})
        assert preview.status_code == 422
        assert error in preview.json()["detail"]
        assert "example-credential" not in preview.text


def test_missing_ollama_model_is_reported_before_queueing(tmp_path, monkeypatch, preview_repository):
    source, issue = preview_repository
    monkeypatch.setattr("fixforge.api.docker_available", lambda: True)
    monkeypatch.setattr("fixforge.api.resolve_docker_image", lambda _: ("sha256:" + "a" * 64, "amd64"))

    def no_model(model, endpoint):
        raise ValueError("The configured Ollama model is missing.")

    monkeypatch.setattr("fixforge.api.check_ollama_model", no_model)
    settings = Settings(data_dir=tmp_path / "data", repositories={"pilot": source}, inference_provider="ollama")
    with TestClient(create_app(settings)) as client:
        preview = client.post("/api/source-preview", json=issue).json()
        response = client.post("/api/runs", json={**issue, "provider": "ollama",
                                                "source_review_sha256": preview["sha256"]})
        assert response.status_code == 409
        assert "Ollama model is missing" in response.json()["detail"]
        assert client.get("/api/runs").json() == []


def test_preflight_reports_independent_checks_and_keeps_source_preview_available(tmp_path, monkeypatch, preview_repository):
    source, issue = preview_repository
    (source / "tests" / "test_app.py").unlink()
    monkeypatch.setattr("fixforge.api.docker_available", lambda: False)
    monkeypatch.setattr("fixforge.api.resolve_docker_image", lambda _: pytest.fail("No running Docker to inspect"))
    settings = Settings(data_dir=tmp_path / "data", repositories={"pilot": source})
    with TestClient(create_app(settings)) as client:
        config = client.get("/api/config").json()
        assert config["providers"] == {"ollama": {"model": "qwen3:4b", "configured": True},
                                        "openai": {"model": "gpt-4.1", "configured": False}}
        response = client.post("/api/repair-preflight", json={"provider": "openai", "repository_id": "pilot"})
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        checks = response.json()["checks"]
        assert {name: check["status"] for name, check in checks.items()} == {
            "repository": "blocked", "model": "blocked", "docker": "blocked", "image": "skipped",
        }
        assert "test_*.py" in checks["repository"]["detail"]
        assert "OPENAI_API_KEY" in checks["model"]["detail"]
        assert client.post("/api/source-preview", json=issue).status_code == 200
        assert client.get("/api/runs").json() == []


def test_preflight_success_cannot_bypass_changed_docker_image(tmp_path, monkeypatch, preview_repository):
    source, issue = preview_repository
    monkeypatch.setattr("fixforge.api.check_ollama_model", lambda model, endpoint: None)
    monkeypatch.setattr("fixforge.api.docker_available", lambda: True)
    monkeypatch.setattr("fixforge.api.resolve_docker_image", lambda _: ("sha256:" + "a" * 64, "amd64"))
    settings = Settings(data_dir=tmp_path / "data", repositories={"pilot": source}, inference_provider="ollama")
    with TestClient(create_app(settings)) as client:
        checks = client.post("/api/repair-preflight", json={"provider": "ollama", "repository_id": "pilot"}).json()["checks"]
        assert all(check["status"] == "ready" for check in checks.values())
        preview = client.post("/api/source-preview", json=issue).json()

        def missing_image(_):
            raise ValueError("Sandbox image is unavailable locally.")

        monkeypatch.setattr("fixforge.api.resolve_docker_image", missing_image)
        response = client.post("/api/runs", json={**issue, "provider": "ollama", "source_review_sha256": preview["sha256"]})
        assert response.status_code == 409 and "unavailable locally" in response.json()["detail"]
        assert client.get("/api/runs").json() == []


def test_unmapped_github_issue_is_rejected_before_fetching(tmp_path, monkeypatch, preview_repository):
    source, issue = preview_repository
    monkeypatch.setattr("fixforge.api.read_github_issue", lambda *a, **kw: pytest.fail("Unmapped issue reached GitHub"))
    settings = Settings(data_dir=tmp_path / "data", repositories={"pilot": source})
    with TestClient(create_app(settings)) as client:
        response = client.post("/api/source-preview", json={**issue, "issue_url": "https://github.com/a/b/issues/1"})
        assert response.status_code == 422 and "FIXFORGE_GITHUB_TARGETS" in response.json()["detail"]


def test_registered_repository_inventory_returns_bounded_metadata(tmp_path, monkeypatch, preview_repository):
    source, _ = preview_repository
    settings = Settings(data_dir=tmp_path / "data", repositories={"pilot": source, "missing": tmp_path / "missing"},
                        github_targets={"pilot": GitHubTarget("owner/project", "main")})

    def checkout_state(path, *, include_branch):
        assert path == source and include_branch
        return {"kind": "git", "branch": "work", "commit": "a" * 40, "dirty": True, "git_status_sha256": "internal"}

    monkeypatch.setattr("fixforge.api.git_state", checkout_state)
    with TestClient(create_app(settings)) as client:
        response = client.get("/api/repositories")
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        ready, missing = response.json()
        assert ready["id"] == "pilot" and ready["python_files"] == 2 and ready["readiness"]["status"] == "ready"
        assert ready["source"] == {"kind": "git", "branch": "work", "commit": "a" * 40, "dirty": True}
        assert ready["github"] == {"repo": "owner/project", "base": "main"}
        assert missing["source"] is None and missing["readiness"]["status"] == "blocked"
        assert "not-in-preview" not in response.text and "git_status_sha256" not in response.text


def test_system_diagnostics_share_preflight_and_check_only_registered_targets(tmp_path, monkeypatch, preview_repository):
    source, _ = preview_repository
    settings = Settings(data_dir=tmp_path / "data", repositories={"pilot": source},
                        github_targets={"pilot": GitHubTarget("owner/project", "main")})
    monkeypatch.setattr("fixforge.api.check_ollama_model", lambda model, endpoint: None)
    monkeypatch.setattr("fixforge.api.docker_available", lambda: False)
    publishing = []
    monkeypatch.setattr("fixforge.api.check_publication_access", lambda _settings, repo: publishing.append(repo))
    with TestClient(create_app(settings)) as client:
        preflight = client.post("/api/repair-preflight", json={"repository_id": "pilot", "provider": "ollama"}).json()["checks"]
        response = client.post("/api/system-diagnostics", json={"repository_id": "pilot"})
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        diagnostics = response.json()["checks"]
        assert {key: diagnostics[key] for key in ("repository", "docker", "image")} == {
            key: preflight[key] for key in ("repository", "docker", "image")}
        assert diagnostics["ollama"] == preflight["model"]
        assert diagnostics["openai"]["status"] == "blocked"
        assert "Write access is checked" in diagnostics["publishing"]["detail"]
        unregistered = client.post("/api/system-diagnostics", json={"repository_id": "unregistered"}).json()["checks"]
        assert unregistered["repository"]["status"] == "blocked" and unregistered["publishing"]["status"] == "skipped"
        assert publishing == ["pilot"]
        assert client.get("/api/runs").json() == []
