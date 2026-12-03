import hashlib
import os
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fixforge.api import create_app
from fixforge.config import Settings
from fixforge.intelligence import read_sources
from fixforge.provenance import assert_source_current, capture_source
from fixforge.python_project import pins, prepare_wheels, project_plan, repository_metadata


def test_project_parses_versions_test_layout_and_lock_precedence(tmp_path):
    files = {"src/demo.py": "def value(): return 3\n", "checks/check_math.py": "def test_value(): pass\n"}
    metadata = {
        "pyproject.toml": '[project]\nrequires-python=">=3.12,<3.13"\ndependencies=["idna>=3"]\n'
                          '[tool.pytest.ini_options]\npython_files=["check_*.py"]\ntestpaths=["checks"]\n',
        ".python-version": "3.12\n",
        "requirements.txt": "idna>=3\n",
        "requirements.lock": "idna==3.20\n",
        "uv.lock": "",
    }
    settings = Settings(data_dir=tmp_path, python_images={"3.12": "python:3.12-slim"})
    plan = project_plan(tmp_path, files, metadata, settings)
    assert plan["framework"] == "pytest" and plan["python_minor"] == "3.12"
    assert plan["test_files"] == ["checks/check_math.py"] and plan["pythonpath"] == ["src"]
    assert plan["requirements"] == {"idna": ("3.20", frozenset())}


@pytest.mark.parametrize("line", ["-r extra.txt", "--index-url https://example.invalid", "-e .",
                                  "demo @ https://example.invalid/demo.whl", "demo>=1", "demo==1; os_name=='posix'"])
def test_dependency_file_rejects_unpinned_or_executable_directives(line):
    with pytest.raises(ValueError, match="exact"):
        pins(line)


def test_wheels_are_hash_checked_and_only_selected_wheels_are_staged(tmp_path):
    wheelhouse = tmp_path / "approved"
    wheelhouse.mkdir()
    wheel = "demo-1.0-py3-none-any.whl"
    data = b"synthetic wheel bytes for selection only"
    (wheelhouse / wheel).write_bytes(data)
    (wheelhouse / "unrelated-1.0-py3-none-any.whl").write_bytes(b"unrelated")
    sha = hashlib.sha256(data).hexdigest()
    plan = {"requirements": pins(f"demo==1.0 --hash=sha256:{sha}"), "framework": "unittest", "coverage": False}
    assert prepare_wheels(plan, wheelhouse, tmp_path / "staged") == [f"demo==1.0 --hash=sha256:{sha}"]
    assert [path.name for path in (tmp_path / "staged").iterdir()] == [wheel]
    (wheelhouse / wheel).write_bytes(b"changed")
    with pytest.raises(ValueError, match="missing a matching wheel"):
        prepare_wheels(plan, wheelhouse, tmp_path / "rejected")


def test_metadata_edits_invalidate_verified_source(tmp_path):
    (tmp_path / "app.py").write_text("value = 1\n", encoding="utf-8")
    config = tmp_path / "pytest.ini"
    config.write_text("[pytest]\ntestpaths = tests\n", encoding="utf-8")
    _, revision = capture_source(tmp_path)
    assert "python_metadata_sha256" in revision
    config.write_text("[pytest]\ntestpaths = checks\n", encoding="utf-8")
    with pytest.raises(ValueError, match="changed since verification"):
        assert_source_current(tmp_path, revision)


def test_pytest_ini_prefers_explicit_safe_discovery_settings(tmp_path):
    (tmp_path / "pytest.ini").write_text("[pytest]\npython_files=check_*.py\ntestpaths=checks\n"
                                        "addopts = -o cache_dir=/tmp/ignored\n", encoding="utf-8")
    (tmp_path / "check_math.py").write_text("def test_value(): pass\n", encoding="utf-8")
    plan = project_plan(tmp_path, read_sources(tmp_path), repository_metadata(tmp_path), Settings(data_dir=tmp_path))
    assert plan["framework"] == "pytest" and plan["testpaths"] == ["checks"]
    assert "addopts" not in plan


@pytest.mark.skipif(not os.getenv("FIXFORGE_TEST_WHEELHOUSE"), reason="requires Docker 3.12 and the approved test wheels")
def test_workbench_runs_pytest_with_offline_pins_and_coverage(tmp_path, monkeypatch):
    wheelhouse = tmp_path / "approved"
    wheelhouse.mkdir()
    for wheel in Path(os.environ["FIXFORGE_TEST_WHEELHOUSE"]).glob("*.whl"):
        shutil.copyfile(wheel, wheelhouse / wheel.name)
    shutil.copyfile(Path(__file__).with_name("python-tools.lock"), wheelhouse / "tools.lock")
    repository = tmp_path / "checkout"
    for folder in ("src", "checks"):
        (repository / folder).mkdir(parents=True)
    (repository / "src" / "mathdemo.py").write_text(
        "import idna\n\ndef uppercase(value):\n    return idna.encode(value).decode()\n", encoding="utf-8")
    (repository / "checks" / "check_math.py").write_text(
        "from mathdemo import uppercase\n\ndef test_known_uppercase():\n    assert uppercase('ABC') == 'ABC'\n",
        encoding="utf-8")
    (repository / ".python-version").write_text("3.12\n", encoding="utf-8")
    (repository / "pyproject.toml").write_text(
        '[project]\nrequires-python=">=3.12,<3.13"\ndependencies=["idna>=3"]\n'
        '[tool.pytest.ini_options]\npython_files=["check_*.py"]\ntestpaths=["checks"]\n', encoding="utf-8")
    (repository / "requirements.txt").write_text("idna==3.20\n", encoding="utf-8")
    settings = Settings(data_dir=tmp_path / "workspace", repositories={"pilot": repository},
                        python_images={"3.12": "python:3.12-slim"}, wheelhouse=wheelhouse, test_coverage=True)
    monkeypatch.setattr("fixforge.api.check_ollama_model", lambda *a, **kw: None)
    app = create_app(settings)
    monkeypatch.setattr(app.state.engine, "_generate", lambda *a: dict(
        rationale="Uppercase the encoded result.", plan=["Normalize the result casing."],
        edits=[{"path": "src/mathdemo.py", "content":
                "import idna\n\ndef uppercase(value):\n    return idna.encode(value).decode().upper()\n"}],
        regression=regression))
    regression = ("import unittest\nfrom mathdemo import uppercase\n\n"
                  "class TestUppercase(unittest.TestCase):\n"
                  "    def test_lowercase_input(self):\n        self.assertEqual(uppercase('abc'), 'ABC')\n")
    issue = {"repository_id": "pilot", "provider": "ollama", "title": "Fix uppercase() for lowercase input",
             "body": "Return uppercase letters when given lowercase ASCII.", "supplied_regression": regression}
    client = TestClient(app)
    preview = client.post("/api/source-preview", json=issue)
    assert preview.status_code == 200, preview.text
    submitted = client.post("/api/runs", json={**issue, "source_review_sha256": preview.json()["sha256"]})
    assert submitted.status_code == 202, submitted.text
    run_id = submitted.json()["id"]
    assert app.state.engine.worker.work_once(run_id)
    run = client.get(f"/api/runs/{run_id}").json()
    assert run["status"] == "review", (run["error"], [(check["label"], check["log"]) for check in run["checks"]])
    assert run["integrity_valid"] and run["execution_record"]["framework"] == "pytest"
    assert run["execution_record"]["python_version"].startswith("3.12.")
    assert len(run["checks"]) == 4 and all(check["assessment"]["accepted"] for check in run["checks"])
    report = run["checks"][2]["report"]
    assert "checks/check_math.py::test_known_uppercase" in report["test_ids"]
    assert "test_fixforge_regression.TestUppercase::test_lowercase_input" in report["test_ids"]
    assert report["coverage"]["src/mathdemo.py"] == {"covered": 3, "statements": 3}
    assert run["execution_record"]["dependency_lock_sha256"]
