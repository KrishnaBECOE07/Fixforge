"""Real repository/snapshot/review path using project-owned fixture code.

Only tests replace Docker and inference with known fixture execution. The product's
AI runner still has no host fallback, and no provider credentials are used here.
"""
import hashlib
import io
import json
import os
import shutil
import subprocess
import time
from dataclasses import replace
from difflib import unified_diff
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from fixforge.api import create_app
from fixforge.config import GitHubTarget, Settings
from fixforge.fixtures import FIXTURES
from fixforge.handoff import prepare_handoff
from fixforge.sandbox import docker_available
from fixforge.sandbox import run_tests as trusted_test_runner
from fixforge.policy import REGRESSION_PATH
from fixforge.providers import TransientProviderError
from fixforge.publisher import _push_branch, run_git
from fixforge.store import digest, verify_record
from conftest import CLOUD_BUDGET


def git(root, *args):
    result = subprocess.run(["git", "-c", "core.longpaths=true", "-C", str(root), *args],
                            capture_output=True, check=False, timeout=15)
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    return result.stdout


@pytest.fixture
def pilot(tmp_path, monkeypatch, request):
    mode = getattr(request, "param", "openai")
    use_docker = mode == "docker"
    provider = "ollama" if mode.startswith("ollama") else "openai"
    supplied = mode.endswith("-supplied")
    never_passes = mode in {"ollama-exhausted", "ollama-recovery-cap"}
    correction = never_passes or mode in {"ollama-correction", "ollama-correction-supplied",
                                          "ollama-weak-regression", "ollama-unrelated"}
    fixture = FIXTURES["payment-zero"]
    root = tmp_path / "pilot"
    (root / "tests").mkdir(parents=True)
    if mode == "ollama-unrelated":
        helper = "\n\ndef unrelated():\n    return 1\n"
        fixture = replace(fixture, original=fixture.original + helper, replacement=fixture.replacement + helper)
    (root / fixture.path).write_text(fixture.original)
    (root / "tests" / "__init__.py").write_text("")
    (root / "tests" / "test_existing.py").write_text(fixture.existing_test)
    if mode.startswith("git"):
        ending = "\r\n" if mode == "git-crlf" else "\n"
        (root / fixture.path).write_bytes(fixture.original.replace("\n", ending).encode())
        (root / "notes.txt").write_bytes(b"Existing non-Python file.\n")
        if mode == "git-ignored":
            (root / ".gitignore").write_bytes(b"ignored.py\n")
            (root / "ignored.py").write_bytes(b"present = True\n")
        git(root, "init", "--template=")
        git(root, "config", "core.autocrlf", "false")
        git(root, "add", "--all")
        git(root, "-c", "user.name=Fixture", "-c", "user.email=fixture@localhost",
            "-c", "commit.gpgSign=false", "commit", "-m", "Pilot baseline")
    settings = Settings(data_dir=tmp_path / "data", api_key="test-only" if provider == "openai" else "",
                        inference_provider=provider, repositories={"pilot": root},
                        patch_format="unified_diff" if mode == "ollama-diff" else "provider_default", **CLOUD_BUDGET)
    proposal = dict(rationale=fixture.rationale, plan=["Capture the zero-value contract", "Apply the guard"],
                    edits=[dict(path=fixture.path, content=fixture.replacement)], regression=fixture.regression)
    if supplied:
        proposal.pop("regression")
    requests = []

    def respond(request, timeout):
        payload = json.loads(request.data)
        assert ("regression" in payload["text"]["format"]["schema"]["required"]) is not supplied
        requests.append(payload["input"])
        response = {"status": "completed", "output": [{"type": "message", "content": [
            {"type": "output_text", "text": json.dumps(proposal)},
        ]}]}
        return io.BytesIO(json.dumps(response).encode())

    def respond_locally(path, payload, timeout, *, endpoint):
        if path == "/api/show":
            return {}
        if path == "/api/tags":
            return {"models": [{"name": settings.ollama_model, "digest": "d" * 64}]}
        assert path == "/api/chat"
        sent = json.loads(payload["messages"][1]["content"])
        assert ("regression" in payload["format"]["required"]) == ("supplied_regression" not in sent)
        requests.append(payload["messages"][1]["content"])
        if mode == "ollama-recovery-cap" and len(requests) == 2:
            raise TransientProviderError("Local Ollama is temporarily unavailable.")
        replacement, candidate = fixture.replacement, dict(proposal)
        if never_passes:
            replacement = replacement.replace("return 0.0", "return missing_default")
        if len(requests) == 1:
            if mode.startswith("ollama-correction"):
                replacement = replacement.replace("return 0.0", "return missing_default")
            if mode == "ollama-weak-regression":
                candidate["regression"] = fixture.regression.replace("fee_rate(0, 0), 0.0", "fee_rate(100, 3), 0.03")
                candidate["regression"] = candidate["regression"].replace("fee_rate(0, 2), 0.0", "fee_rate(100, 3), 0.03")
            if mode == "ollama-unrelated":
                candidate["regression"] = fixture.regression.replace("import fee_rate", "import unrelated")
                candidate["regression"] = candidate["regression"].replace("fee_rate(0, 0)", "unrelated()").replace("fee_rate(0, 2)", "unrelated()")
        else:
            assert correction
            feedback = sent["verification_feedback"]
            if mode.startswith("ollama-correction") or never_passes:
                assert feedback["stage"] == "verify" and feedback["exceptions"] == ["NameError"]
                assert sent["supplied_regression"].rstrip("\n") == fixture.regression.rstrip("\n")
            else:
                assert feedback["stage"] == "reproduce" and "supplied_regression" not in sent
            if "supplied_regression" in sent:
                candidate.pop("regression", None)
        if mode == "ollama-diff":
            candidate.pop("edits")
            candidate["unified_diff"] = "".join(unified_diff(
                fixture.original.splitlines(True), replacement.splitlines(True),
                fromfile=f"a/{fixture.path}", tofile=f"b/{fixture.path}",
            ))
        else:
            candidate["edits"] = [dict(path=fixture.path, old=fixture.original, new=replacement)]
        return {"done": True, "done_reason": "stop", "prompt_eval_count": 100, "eval_count": 50,
                "message": {"role": "assistant", "content": json.dumps(candidate)}}

    if provider == "ollama":
        monkeypatch.setattr("fixforge.providers.ollama_request", respond_locally)
    else:
        monkeypatch.setattr("urllib.request.urlopen", respond)
        monkeypatch.setattr("fixforge.api.check_openai_model", lambda _: None)

    def fixed_runner(workspace, trusted_demo, image, label):
        assert trusted_demo is False  # The engine selected the required non-demo boundary.
        assert workspace.is_relative_to(settings.data_dir / "workspaces")
        assert image == "sha256:" + "a" * 64
        return trusted_test_runner(workspace, True, image, label)

    if use_docker:
        assert docker_available(), "Docker integration needs a running Linux engine"
    else:
        monkeypatch.setattr("fixforge.api.docker_available", lambda: True)
        def resolve_image(_):
            return "sha256:" + "a" * 64, "amd64"

        monkeypatch.setattr("fixforge.api.resolve_docker_image", resolve_image)
        monkeypatch.setattr("fixforge.engine.resolve_docker_image", resolve_image)
        monkeypatch.setattr("fixforge.engine.run_tests", fixed_runner)
    with TestClient(create_app(settings)) as client:
        issue = {"repository_id": "pilot", "title": fixture.title, "body": fixture.body}
        regression = fixture.regression.rstrip("\n")
        if supplied:
            issue["supplied_regression"] = regression.replace("\n", "\r\n")
        preview = client.post("/api/source-preview", json=issue)
        assert preview.status_code == 200
        assert preview.headers["cache-control"] == "no-store"
        assert not requests
        disclosure = preview.json()
        if supplied:
            assert disclosure["input"]["supplied_regression"] == regression
            changed = client.post("/api/runs", json={**issue, "provider": provider,
                                  "supplied_regression": regression + "\n# Changed after review",
                                  "source_review_sha256": disclosure["sha256"]})
            assert changed.status_code == 409
            assert "changed since review" in changed.json()["detail"]
            assert client.get("/api/runs").json() == []
            assert not requests
        response = client.post("/api/runs", json={**issue, "provider": provider,
                                                 "source_review_sha256": disclosure["sha256"]})
        assert response.status_code == 202, response.json()
        assert response.json()["reviewed_model"] == disclosure["model"]
        run_id = response.json()["id"]
        deadline = time.monotonic() + (150 if use_docker else 20)
        while time.monotonic() < deadline:
            run = client.get(f"/api/runs/{run_id}").json()
            if run["status"] not in {"queued", "running"}:
                break
            time.sleep(.05)
        expected = "failed" if never_passes else "review"
        if run["status"] != expected:
            logs = "\n".join(f"{check['label']} ({check['runner']}, exit {check['exit_code']}, "
                             f"timed out: {check['timed_out']})\n{check['log'][-4000:]}" for check in run["checks"])
            pytest.fail(f"Repair status: {run['status']}. {run['error'] or 'Verification did not reach review.'}\n{logs}",
                        pytrace=False)
        assert (root / fixture.path).read_text() == fixture.original
        expected_requests = {"ollama-recovery-cap": 4, "ollama-exhausted": 3}
        assert len(requests) == expected_requests.get(mode, 2 if correction else 1)
        assert json.loads(requests[0]) == disclosure["input"]
        assert run["provider_record"]["disclosure"] == {
            "sha256": disclosure["sha256"],
            "paths": [file["path"] for file in disclosure["input"]["untrusted_repository"]],
        }
        assert run["integrity_valid"]
        yield client, root, run, settings


@pytest.mark.parametrize("pilot", ["ollama-correction", "ollama-correction-supplied", "ollama-weak-regression", "ollama-unrelated"],
                         indirect=True)
def test_repair_correction_records_both_attempts_and_locks_a_reproducing_test(pilot):
    _, _, run, _ = pilot
    first, second = run["repair_attempts"]
    assert first["verification"] == "failed" and second["verification"] == "passed"
    assert first["provider"]["request_id"] != second["provider"]["request_id"]
    assert first["provider"]["model_version"] == second["provider"]["model_version"] == "d" * 64
    assert first["provider"]["duration_ms"] >= 0
    assert first["provider"]["prompt_version"] and first["provider"]["template_sha256"]
    assert run["provider_record"]["usage"]["total_tokens"] == 300
    assert run["provider_record"]["attempts"] == 2
    assert second["patch_sha256"] == run["evidence"]["patch_sha256"]
    if first["stage"] == "verify":
        assert first["regression_sha256"] == second["regression_sha256"]
        assert first["patch_sha256"] != second["patch_sha256"]
    else:
        assert first["stage"] == "reproduce" and first["regression_sha256"] != second["regression_sha256"]


@pytest.mark.parametrize("pilot", ["ollama-diff"], indirect=True)
def test_unified_diff_provider_runs_the_full_verification_path(pilot):
    _, _, run, _ = pilot
    assert run["provider_record"]["edit_format"] == "unified_diff"
    assert all(check["assessment"]["accepted"] for check in run["checks"])


@pytest.mark.parametrize("pilot", ["ollama-exhausted"], indirect=True)
def test_persistent_bad_candidates_stop_at_the_correction_limit(pilot):
    _, _, run, _ = pilot
    assert run["status"] == "failed" and run["evidence"] is None
    assert [attempt["verification"] for attempt in run["repair_attempts"]] == ["failed"] * 3
    assert len({attempt["regression_sha256"] for attempt in run["repair_attempts"]}) == 1


@pytest.mark.parametrize("pilot", ["ollama-recovery-cap"], indirect=True)
def test_retrying_a_transient_request_preserves_the_remaining_candidate_limit(pilot):
    _, _, run, _ = pilot
    assert run["job_attempt"] == 2 and run["evidence"] is None
    assert [attempt["verification"] for attempt in run["repair_attempts"]] == [
        "failed", "transient_failure", "failed", "failed",
    ]

@pytest.mark.skipif(os.getenv("FIXFORGE_TEST_DOCKER") != "1", reason="requires a pre-pulled image and Linux Docker")
@pytest.mark.parametrize("pilot", ["docker"], indirect=True)
def test_docker_runs_all_four_gates_and_exports_runtime_evidence(pilot):
    client, _, run, _ = pilot
    assert len(run["checks"]) == 4
    assert all(check["runner"] == "Docker / network disabled" and check["assessment"]["accepted"]
               for check in run["checks"])
    assert run["execution_record"]["image_id"].startswith("sha256:")
    assert run["integrity_valid"]
    exported = client.get(f"/api/runs/{run['id']}/export/evidence").json()
    assert exported["evidence"]["execution_record_sha256"] == digest(exported["execution_record"])
    approved = client.post(f"/api/runs/{run['id']}/review",
                           json={"decision": "approve", "patch_sha256": run["evidence"]["patch_sha256"]})
    assert approved.status_code == 200


@pytest.mark.parametrize("pilot", ["ollama"], indirect=True)
def test_ollama_run_without_openai_key(pilot):
    client, _, run, settings = pilot
    assert not settings.api_key
    assert client.get("/api/config").json()["ai_provider"] == run["provider"] == "ollama"
    assert run["evidence"]["provider"] == settings.ollama_model
    assert all(check["assessment"]["accepted"] for check in run["checks"])
    assert client.get("/api/metrics").json()["ai_runs"] == 1


@pytest.mark.parametrize("pilot", ["ollama-supplied", "openai-supplied"], indirect=True)
def test_supplied_regression_is_preserved_through_verification_and_export(pilot):
    client, root, run, settings = pilot
    assert len(run["checks"]) == 4
    assert all(check["assessment"]["accepted"] for check in run["checks"])
    regression = run["supplied_regression"]
    assert next(file for file in run["files"] if file["path"] == REGRESSION_PATH)["after"] == regression
    assert not (settings.data_dir / "workspaces" / "live" / f"{run['id']}-{run['job_attempt']}").exists()
    assert not (root / REGRESSION_PATH).exists()
    exported = client.get(f"/api/runs/{run['id']}/export/patch").text
    assert exported.endswith("\\ No newline at end of file\n")
    review = client.get(f"/api/runs/{run['id']}/export/review").text
    assert "Regression test: Operator-supplied" in review
    assert not verify_record({**run, "supplied_regression": regression + "\n"})


def test_real_repository_approval_binds_source_and_manifest(pilot):
    client, _, run, _ = pilot
    result = client.post(f"/api/runs/{run['id']}/review", json={"decision": "approve", "patch_sha256": run["evidence"]["patch_sha256"]})
    assert result.status_code == 200
    assert result.json()["decision"]["source_identity_sha256"] == run["source_revision"]["identity_sha256"]
    assert result.json()["decision"]["evidence_manifest_sha256"] == run["evidence"]["manifest_sha256"]


def approve(client, run):
    response = client.post(f"/api/runs/{run['id']}/review",
                           json={"decision": "approve", "patch_sha256": run["evidence"]["patch_sha256"]})
    assert response.status_code == 200
    return response.json()


@pytest.mark.parametrize("pilot", ["git"], indirect=True)
def test_workbench_publication_requires_approval_and_exact_destination(pilot, monkeypatch):
    client, _, run, settings = pilot
    path = f"/api/runs/{run['id']}"
    target = GitHubTarget("owner/project", "main")
    targets = {"pilot": target}
    configured = replace(settings, github_targets=targets, github_publish_token="test-publisher-token")
    result = dict(url="https://github.com/owner/project/pull/9", number=9, state="open", draft=True, reused=False)
    calls = []

    def publish(publication_settings, approved_run):
        calls.append((publication_settings, approved_run["id"]))
        assert approved_run["status"] == "approved"
        return result

    monkeypatch.setattr("fixforge.api.publish_repair", publish)
    with TestClient(create_app(configured)) as workbench:
        assert workbench.get(f"{path}/publication-preview").status_code == 409
        assert workbench.post(f"{path}/publication", json={"sha256": "0" * 64}).status_code == 409
        target_review = workbench.get(path).json()["review_publication_target"]
        assert target_review["repo"] == target.repo
        wrong_target = workbench.post(f"{path}/review", json={"decision": "approve",
                                      "patch_sha256": run["evidence"]["patch_sha256"],
                                      "publication_target_sha256": "0" * 64})
        assert wrong_target.status_code == 409
        approval = workbench.post(f"{path}/review", json={"decision": "approve",
                                 "patch_sha256": run["evidence"]["patch_sha256"],
                                 "publication_target_sha256": target_review["sha256"]})
        assert approval.status_code == 200
        approved = approval.json()
        response = workbench.get(f"{path}/publication-preview")
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        assert "test-publisher-token" not in response.text
        preview = response.json()
        assert preview["repo"] == target.repo and preview["base"] == target.base
        assert preview["branch"] == f"codex/fixforge-{run['id']}"
        assert preview["base_commit"] == approved["source_revision"]["commit"]
        assert preview["patch_sha256"] == approved["evidence"]["patch_sha256"]
        assert preview["evidence_sha256"] == approved["evidence"]["manifest_sha256"]
        confirmation = {"sha256": preview["sha256"]}
        targets["pilot"] = GitHubTarget(target.repo, "release")
        changed = workbench.post(f"{path}/publication", json=confirmation)
        assert changed.status_code == 409 and "destination was not approved" in changed.json()["detail"]
        targets["pilot"] = target
        assert workbench.post(f"{path}/publication", json={}).status_code == 422
        assert workbench.post(f"{path}/publication", json=confirmation,
                              headers={"origin": "https://other.example"}).status_code == 403
        assert not calls
        assert workbench.post(f"{path}/publication", json=confirmation).json() == result
        recorded = workbench.get(path).json()
        assert recorded["publication"] == result and recorded["integrity_valid"]
        assert calls == [(configured, run["id"])]

    with TestClient(create_app(replace(configured, github_publish_token=""))) as unconfigured:
        assert unconfigured.get(path).json()["publication"] == result
        assert unconfigured.get("/api/config").json()["github_publish_configured"] is False
        missing_token = unconfigured.get(f"{path}/publication-preview")
        assert missing_token.status_code == 409
        assert "FIXFORGE_GITHUB_PUBLISH_TOKEN" in missing_token.json()["detail"]
        assert unconfigured.post(f"{path}/publication", json=confirmation).status_code == 409
        assert calls == [(configured, run["id"])]


@pytest.mark.parametrize("pilot", ["git", "git-crlf"], indirect=True)
def test_git_handoff_is_revision_pinned_importable_and_repeatable(pilot, tmp_path):
    client, root, run, settings = pilot
    with pytest.raises(ValueError, match="Approve a verified"):
        prepare_handoff(settings, run)
    run = approve(client, run)
    before = git(root, "show-ref")
    path, receipt = prepare_handoff(settings, run)
    first = path.read_bytes()
    assert prepare_handoff(settings, run) == (path, receipt)
    assert path.read_bytes() == first
    assert git(root, "show-ref") == before and not git(root, "status", "--porcelain")

    bundle = tmp_path / "repair.bundle"
    with ZipFile(path) as archive:
        assert json.loads(archive.read("handoff.json")) == receipt
        assert verify_record(json.loads(archive.read("evidence.json")))
        assert archive.read("review.md").startswith(b"# Fix: ")
        assert archive.read("repair.patch").decode() == "".join(change["diff"] for change in run["files"])
        bundle.write_bytes(archive.read("repair.bundle"))
    assert hashlib.sha256(bundle.read_bytes()).hexdigest() == receipt["bundle_sha256"]
    assert receipt["base_commit"] == run["source_revision"]["commit"]
    assert receipt["patch_sha256"] == run["evidence"]["patch_sha256"]

    receiver = tmp_path / "receiver.git"
    git(tmp_path, "init", "--bare", "--template=", str(receiver))
    shutil.copytree(root / ".git" / "objects", receiver / "objects", dirs_exist_ok=True)
    ref = f"refs/heads/{receipt['branch']}"
    git(receiver, "bundle", "verify", str(bundle))
    head = receipt["prepared_commit"]
    assert git(receiver, "bundle", "unbundle", str(bundle)).decode().split() == [head, ref]
    git(receiver, "update-ref", ref, head)
    assert git(receiver, "rev-list", "--parents", "-n", "1", ref).decode().split() == [head, receipt["base_commit"]]
    production, regression = run["files"]
    base_blob = git(receiver, "show", f"{receipt['base_commit']}:{production['path']}")
    ending = "\r\n" if b"\r\n" in base_blob else "\n"
    assert git(receiver, "show", f"{head}:{production['path']}") == production["after"].replace("\n", ending).encode()
    assert git(receiver, "show", f"{head}:{REGRESSION_PATH}") == regression["after"].encode()
    assert git(receiver, "show", f"{head}:notes.txt") == b"Existing non-Python file.\n"


@pytest.mark.parametrize("pilot", ["git"], indirect=True)
def test_handoff_rejects_mismatched_approval_and_stale_source(pilot):
    client, root, run, settings = pilot
    approved = approve(client, run)
    decision = {**approved["decision"], "evidence_manifest_sha256": "0" * 64}
    with pytest.raises(ValueError, match="Approval does not match"):
        prepare_handoff(settings, {**approved, "decision": decision})
    (root / "payments.py").write_bytes(b"# Changed after approval\n")
    with pytest.raises(ValueError, match="Repository changed since verification"):
        prepare_handoff(settings, approved)
    assert not (settings.data_dir / "handoffs").exists()


@pytest.mark.parametrize("pilot", ["git-ignored"], indirect=True)
def test_handoff_rejects_ignored_python_missing_from_base_commit(pilot):
    client, root, run, settings = pilot
    assert not git(root, "status", "--porcelain")
    approved = approve(client, run)
    with pytest.raises(ValueError, match="exactly the Python files verified"):
        prepare_handoff(settings, approved)
    assert not list((settings.data_dir / "handoffs").glob("*.zip"))


@pytest.mark.parametrize("pilot", ["git"], indirect=True)
def test_git_publisher_imports_the_approved_commit_and_only_creates_a_branch(pilot, monkeypatch):
    client, root, run, settings = pilot
    package, receipt = prepare_handoff(settings, approve(client, run))
    remote = GitHubTarget("owner/project", "main")
    pushes = []
    before = git(root, "show-ref")

    def inspect_push(work, *args, env, **kwargs):
        if args[0] != "push":
            return run_git(work, *args, env=env, **kwargs)
        ref = f"refs/heads/{receipt['branch']}"
        head = receipt["prepared_commit"]
        assert git(work, "rev-list", "--parents", "-n", "1", head).decode().split() == [head, receipt["base_commit"]]
        assert args == ("push", f"--force-with-lease={ref}:", "--", "https://github.com/owner/project.git", f"{head}:{ref}")
        assert env["GIT_ALLOW_PROTOCOL"] == "https"
        assert env["GIT_CONFIG_KEY_0"] == "http.https://github.com/owner/project.git.extraHeader"
        assert env["GIT_CONFIG_VALUE_0"].startswith("Authorization: Basic ")
        assert "test-only" not in " ".join(args)
        pushes.append(head)

    monkeypatch.setattr("fixforge.publisher.run_git", inspect_push)
    _push_branch(root, package, receipt, remote, "test-only")
    assert pushes == [receipt["prepared_commit"]]
    assert git(root, "show-ref") == before and not git(root, "status", "--porcelain")


@pytest.mark.parametrize("change", ["source", "new_file", "removed_file", "unregistered"])
def test_changed_repository_cannot_be_approved(pilot, change):
    client, root, run, settings = pilot
    if change == "source":
        (root / "payments.py").write_text("# changed after verification\n")
    elif change == "new_file":
        (root / "added.py").write_text("value = 1\n")
    elif change == "removed_file":
        (root / "payments.py").unlink()
    else:
        settings.repositories.pop("pilot")
    response = client.post(f"/api/runs/{run['id']}/review", json={"decision": "approve", "patch_sha256": run["evidence"]["patch_sha256"]})
    assert response.status_code == 409
    assert client.get(f"/api/runs/{run['id']}").json()["status"] == "review"


def test_stale_candidate_can_still_be_rejected(pilot):
    client, root, run, _ = pilot
    (root / "payments.py").write_text("# changed\n")
    response = client.post(f"/api/runs/{run['id']}/review", json={"decision": "reject", "patch_sha256": run["evidence"]["patch_sha256"]})
    assert response.status_code == 200 and response.json()["status"] == "rejected"


def test_real_source_approval_cannot_bypass_the_freshness_callback(pilot):
    client, _, run, _ = pilot
    with pytest.raises(ValueError, match="revalidated"):
        client.app.state.store.decide(run["id"], "approve", run["evidence"]["patch_sha256"], "")
