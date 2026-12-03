from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from contextvars import ContextVar
from pathlib import Path
from typing import Callable

HARNESS = Path(__file__).with_name("harness.py")
MAX_LOG = 256_000
TEST_TIMEOUT = 30
SANDBOX_VERSION = 2
IMAGE_ID = re.compile(r"sha256:[a-f0-9]{64}")
test_control: ContextVar[tuple[str, Callable[[], None]] | None] = ContextVar("test_control", default=None)
test_inputs: ContextVar[Path | None] = ContextVar("test_inputs", default=None)


class SandboxUnavailable(ValueError):
    """The local Docker runner is temporarily unreachable."""


def runner_env() -> dict[str, str]:
    allowed = {"SYSTEMROOT", "WINDIR", "PATH", "TEMP", "TMP", "DOCKER_HOST",
               "DOCKER_CONTEXT", "DOCKER_CONFIG", "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH",
               "HOME", "USERPROFILE"}
    return {key: value for key, value in os.environ.items() if key.upper() in allowed}


def docker_available() -> bool:
    try:
        docker_security_profile(runner_env())
        return True
    except SandboxUnavailable:
        return False


def harness_fingerprint() -> str:
    return hashlib.sha256(HARNESS.read_bytes()).hexdigest()


def pin_local_daemon(env: dict[str, str]) -> None:
    try:
        context = subprocess.run(["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"],
                                 capture_output=True, text=True, timeout=5, check=False, env=env)
    except (OSError, subprocess.TimeoutExpired):
        raise SandboxUnavailable("Could not inspect the local Docker context.") from None
    context_endpoint = (context.stdout or "").strip()
    endpoint = context_endpoint if env.get("DOCKER_CONTEXT") else env.get("DOCKER_HOST", context_endpoint)
    if context.returncode or not endpoint.startswith(("unix:///", "npipe:////./pipe/")):
        raise SandboxUnavailable("Select a Linux Docker context using a local Unix socket or named pipe.")
    env.pop("DOCKER_CONTEXT", None)
    env["DOCKER_HOST"] = endpoint


def docker_security_profile(env: dict[str, str]) -> dict:
    """Pin a local daemon and require the kernel controls used by the workload."""
    pin_local_daemon(env)
    try:
        result = subprocess.run(["docker", "info", "--format", "{{json .}}"],
                                capture_output=True, text=True, timeout=5, check=False, env=env)
        info = json.loads(result.stdout) if result.returncode == 0 else {}
    except (OSError, ValueError, subprocess.TimeoutExpired):
        raise SandboxUnavailable("Could not verify the local Docker security controls.") from None
    if not isinstance(info, dict) or not isinstance(info.get("SecurityOptions"), list):
        raise SandboxUnavailable("Could not read the local Docker security controls.")
    options = {value.split(",", 1)[0] for value in info["SecurityOptions"] if isinstance(value, str)}
    if (info.get("OSType") != "linux" or "name=seccomp" not in options
            or any(isinstance(option, str) and "profile=unconfined" in option for option in info["SecurityOptions"])
            or not all(info.get(key) is True for key in ("MemoryLimit", "SwapLimit", "PidsLimit", "CpuCfsQuota"))):
        raise SandboxUnavailable("Docker must support seccomp, memory and swap limits, PID limits, and CPU quotas.")
    return {"version": SANDBOX_VERSION, "seccomp": "required", "apparmor": "docker-default" if "name=apparmor" in options else None,
            "uid": 65534, "gid": 65534, "network": "none", "root_read_only": True, "pid_namespace": "private",
            "capabilities": "none", "no_new_privileges": True, "memory_mib": 256, "swap_mib": 0, "cpus": 1,
            "pids": 64, "tmpfs_mib": 32, "timeout_seconds": TEST_TIMEOUT}


def resolve_docker_image(reference: str) -> tuple[str, str]:
    """Resolve the configured local tag or digest once, before running any tests."""
    if not reference or reference.startswith("-") or any(char.isspace() for char in reference):
        raise ValueError("Configure a valid local Docker image in FIXFORGE_SANDBOX_IMAGE")
    env = runner_env()
    pin_local_daemon(env)
    return inspect_image(reference, env)


def inspect_image(reference: str, env: dict[str, str]) -> tuple[str, str]:
    """Read the configuration object, including optional keys omitted by older APIs."""
    try:
        result = subprocess.run(
            ["docker", "image", "inspect", "--format", "{{json .}}", reference],
            capture_output=True, text=True, timeout=8, check=False, env=env,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise SandboxUnavailable("Could not inspect the sandbox image. Check the Linux Docker engine.") from None
    if result.returncode:
        stderr = (result.stderr or "").lower()
        if any(message in stderr for message in (
            "cannot connect", "error during connect", "is the docker daemon running", "context deadline exceeded"
        )):
            raise SandboxUnavailable("The Linux Docker engine is temporarily unavailable.")
        raise ValueError("Sandbox image is unavailable locally. Check Docker and pre-pull the configured image.")
    try:
        info = json.loads(result.stdout)
    except (TypeError, ValueError):
        raise ValueError("Could not read the sandbox image metadata.") from None
    if not isinstance(info, dict):
        raise ValueError("Could not read the sandbox image metadata.")
    identifier, architecture = info.get("Id"), info.get("Architecture")
    if (not isinstance(identifier, str) or not IMAGE_ID.fullmatch(identifier) or info.get("Os") != "linux"
            or not isinstance(architecture, str) or not architecture):
        raise ValueError("Sandbox image must resolve to a Linux image with a full SHA-256 ID")
    configuration = info.get("Config")
    if not isinstance(configuration, dict):
        raise ValueError("Could not verify the sandbox image configuration.")
    if configuration.get("Volumes") not in (None, {}):
        raise ValueError("Sandbox image must not declare writable volumes.")
    return identifier, architecture


def docker_command(workspace: Path, image: str, name: str, *, apparmor: bool = False,
                   inputs: Path | None = None) -> list[str]:
    if not IMAGE_ID.fullmatch(image):
        raise ValueError("Sandbox execution requires a resolved SHA-256 image ID")
    security = ["--security-opt=no-new-privileges"]
    if apparmor:
        security.append("--security-opt=apparmor=docker-default")
    proxy_env = [f"--env={key}=" for name in ("HTTP_PROXY", "HTTPS_PROXY", "FTP_PROXY", "NO_PROXY", "ALL_PROXY")
                 for key in (name, name.lower())]
    input_mounts = []
    if inputs is not None:
        input_mounts.extend(["--mount", f"type=bind,source={inputs.resolve()},target=/inputs,readonly"])
        if (inputs / "requirements.lock").is_file():
            input_mounts.append("--tmpfs=/packages:rw,exec,nosuid,nodev,size=96m,nr_inodes=16384,mode=1777")
    return ["docker", "run", "--pull=never", "--name", name,
            "--log-driver=local", "--log-opt=max-size=1m", "--log-opt=max-file=1", "--log-opt=compress=false",
            "--network=none", "--ipc=none", "--cgroupns=private", "--read-only", "--cap-drop=ALL", *security,
            "--pids-limit=64", "--memory=256m", "--memory-swap=256m", "--cpus=1",
            "--ulimit=core=0:0", "--user=65534:65534", "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=32m,nr_inodes=4096,mode=1777",
            "--mount", f"type=bind,source={workspace.resolve()},target=/workspace,readonly",
            "--mount", f"type=bind,source={HARNESS.resolve()},target=/harness.py,readonly",
            *input_mounts,
            "--workdir=/workspace", "--no-healthcheck", "--init=false", *proxy_env,
            "--entrypoint=/usr/bin/env", image,
            "-i", "PATH=/usr/local/bin:/usr/bin:/bin", "HOME=/tmp", "TMPDIR=/tmp", "LANG=C.UTF-8",
            f"FIXFORGE_ISOLATION={'apparmor' if apparmor else 'seccomp'}", "python",
            "-I", "-S", "-B", "-u", "/harness.py", "/workspace", "--sandbox",
            *(["/inputs"] if inputs is not None else [])]


def cleanup_interrupted_tests(run_id: str, attempt: int) -> None:
    if not attempt:
        return
    # Every execution can start at most ten checks, including unsuccessful candidates.
    names = [f"fixforge-{run_id}-{attempt}-{number}" for number in range(1, 11)]
    try:
        env = runner_env()
        pin_local_daemon(env)
        subprocess.run(["docker", "rm", "-fv", *names], capture_output=True, timeout=8,
                       check=False, env=env)
    except (OSError, SandboxUnavailable, subprocess.TimeoutExpired):
        pass


def _test_output(raw: bytes) -> tuple[dict | None, str]:
    log = raw.decode("utf-8", errors="replace")[-MAX_LOG:]
    report = None
    for line in log.splitlines():
        if line.startswith("FIXFORGE_RESULT="):
            try:
                report = json.loads(line.split("=", 1)[1])
            except json.JSONDecodeError:
                pass
    display = "\n".join(line for line in log.splitlines() if not line.startswith("FIXFORGE_RESULT="))
    return report, display


def run_tests(workspace: Path, trusted_demo: bool, image: str, label: str) -> dict:
    """Only fixed curated code can use the host runner. AI/repository code requires Docker."""
    control = test_control.get()
    name = control[0] if control else "fixforge-" + uuid.uuid4().hex[:16]
    env = runner_env()
    profile = None
    if trusted_demo:
        command = [sys.executable, "-I", "-B", str(HARNESS), str(workspace)]
    else:
        profile = docker_security_profile(env)
        # Recheck volumes on the same daemon that starts the workload.
        if not IMAGE_ID.fullmatch(image):
            raise SandboxUnavailable("Sandbox execution requires a resolved SHA-256 image ID.")
        try:
            actual_image, _ = inspect_image(image, env)
        except ValueError as exc:
            raise SandboxUnavailable(str(exc)) from None
        if actual_image != image:
            raise SandboxUnavailable("The execution daemon did not return the pinned sandbox image.")
        inputs = test_inputs.get()
        command = docker_command(workspace, image, name, apparmor=bool(profile["apparmor"]), inputs=inputs)
    started = time.monotonic()
    chunks: list[bytes] = []
    retained = 0
    timed_out = False
    process = subprocess.Popen(command, cwd=workspace, env=env, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)

    def consume() -> None:
        nonlocal retained
        assert process.stdout is not None
        # Drain continuously but retain a bounded tail, including the harness report.
        while chunk := process.stdout.read(4096):
            chunks.append(chunk)
            retained += len(chunk)
            while retained > MAX_LOG and len(chunks) > 1:
                retained -= len(chunks.pop(0))

    reader = threading.Thread(target=consume, daemon=True)
    reader.start()
    report, display_log = None, ""
    try:
        if control is None:
            process.wait(timeout=TEST_TIMEOUT)
        else:
            while process.poll() is None:
                control[1]()
                remaining = started + TEST_TIMEOUT - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(command, TEST_TIMEOUT)
                try:
                    process.wait(timeout=min(0.25, remaining))
                except subprocess.TimeoutExpired:
                    continue
    except subprocess.TimeoutExpired:
        timed_out = True
    finally:
        stopped = process.poll() is None
        try:
            if stopped:
                process.kill()
            process.wait(timeout=5)
            reader.join(timeout=3)
            if process.stdout:
                process.stdout.close()
            report, display_log = _test_output(b"".join(chunks))
            if not trusted_demo and not stopped and report is None and process.returncode in {0, 1}:
                # Docker Desktop can finish the attached stream before delivering its last frame.
                # The retained container keeps a bounded copy until explicit cleanup.
                try:
                    result = subprocess.run(["docker", "logs", "--tail", "200", name], stdout=subprocess.PIPE,
                                            stderr=subprocess.STDOUT, timeout=5, check=False, env=env)
                    if result.returncode == 0:
                        recovered, recovered_log = _test_output(result.stdout)
                        if recovered is not None:
                            report, display_log = recovered, recovered_log
                except (OSError, subprocess.TimeoutExpired):
                    pass
        finally:
            if not trusted_demo:
                try:
                    removal = subprocess.run(["docker", "rm", "-fv", name], capture_output=True, timeout=8,
                                             check=False, env=env)
                    removed = removal.returncode == 0 or b"no such container" in (removal.stderr or b"").lower()
                except (OSError, subprocess.TimeoutExpired):
                    removed = False
                if not removed and sys.exc_info()[0] is None:
                    raise SandboxUnavailable("Docker could not confirm disposal of the test container.")
    if profile and process.returncode == 78 and report is None:
        raise SandboxUnavailable("The workload did not pass its pre-import Linux isolation check.")
    return dict(label=label, exit_code=process.returncode, timed_out=timed_out, report=report, sandbox_profile=profile,
                passed=not timed_out and process.returncode == 0 and bool(isinstance(report, dict) and report.get("successful") and type(report.get("tests")) is int and report["tests"] > 0),
                duration_ms=round((time.monotonic() - started) * 1000), log=display_log,
                runner="trusted fixture / local Python" if trusted_demo else "Docker / network disabled")
