import io
import json
from subprocess import CompletedProcess

import pytest

from fixforge.sandbox import resolve_docker_image, run_tests


def image_info(identifier, *, os_name="linux", arch="amd64", config=None):
    return json.dumps({"Id": identifier, "Os": os_name, "Architecture": arch,
                       "Config": {} if config is None else config})


@pytest.mark.parametrize(
    "returncode, output, message",
    [(1, "", "unavailable locally"), (0, image_info("sha256:abcd"), "full SHA-256"),
     (0, image_info("sha256:" + "a" * 64, os_name="windows"), "Linux image"),
     (0, image_info("sha256:" + "a" * 64, config={"Volumes": {"/data": {}}}), "writable volumes")],
)
def test_image_resolution_rejects_missing_or_unsupported_images(monkeypatch, returncode, output, message):
    monkeypatch.setattr("fixforge.sandbox.pin_local_daemon", lambda _: None)
    monkeypatch.setattr("fixforge.sandbox.subprocess.run",
                        lambda *args, **kwargs: CompletedProcess([], returncode, output))
    with pytest.raises(ValueError, match=message):
        resolve_docker_image("python:3.11-slim")


def test_image_reference_is_resolved_to_content_id(monkeypatch):
    image_id = "sha256:" + "b" * 64

    def inspect(command, **kwargs):
        assert command[:3] == ["docker", "image", "inspect"]
        assert command[-1] == "python:3.11-slim"
        assert "OPENAI_API_KEY" not in kwargs["env"]
        return CompletedProcess(command, 0, image_info(image_id, arch="arm64"))

    monkeypatch.setenv("OPENAI_API_KEY", "test-only")
    monkeypatch.setattr("fixforge.sandbox.pin_local_daemon", lambda _: None)
    monkeypatch.setattr("fixforge.sandbox.subprocess.run", inspect)
    assert resolve_docker_image("python:3.11-slim") == (image_id, "arm64")


def test_docker_recovers_the_harness_report_before_removing_the_container(tmp_path, monkeypatch):
    commands = []

    class Attached:
        def __init__(self):
            self.stdout = io.BytesIO(b"Ran 1 test\nOK\n")
            self.returncode = 0

        def wait(self, timeout):
            return 0

        def poll(self):
            return 0

    def attach(command, **kwargs):
        assert "--rm" not in command and "--log-opt=max-size=1m" in command and "--log-opt=compress=false" in command
        return Attached()

    def docker(command, **kwargs):
        commands.append(command[1])
        if command[1] == "image":
            return CompletedProcess(command, 0, image_info("sha256:" + "a" * 64))
        if command[1] == "logs":
            return CompletedProcess(command, 0, b'Ran 1 test\nOK\nFIXFORGE_RESULT={"tests":1,"successful":true}\n')
        return CompletedProcess(command, 0, b"")

    monkeypatch.setattr("fixforge.sandbox.subprocess.Popen", attach)
    monkeypatch.setattr("fixforge.sandbox.subprocess.run", docker)
    monkeypatch.setattr("fixforge.sandbox.docker_security_profile", lambda _: {"apparmor": None})
    check = run_tests(tmp_path, False, "sha256:" + "a" * 64, "Fixture")
    assert check["passed"] and check["report"]["tests"] == 1
    assert commands == ["image", "logs", "rm"]
    assert "FIXFORGE_RESULT" not in check["log"]
