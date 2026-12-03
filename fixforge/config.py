from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

ROOT = Path(__file__).resolve().parent.parent
InferenceProvider = Literal["openai", "ollama"]
DEFAULT_OLLAMA_MODEL = "qwen3:4b"
DEFAULT_OLLAMA_ENDPOINT = "http://127.0.0.1:11434"
OLLAMA_CONTEXT_TOKENS = 8192


def ollama_endpoint(value: str) -> str:
    """Return an HTTP origin pinned to an IP loopback address."""
    match = (re.fullmatch(r"http://(localhost|127\.0\.0\.1|\[::1\])(?::([0-9]{1,5}))?/?", value, re.IGNORECASE)
             if isinstance(value, str) else None)
    port = int(match.group(2) or "11434") if match else 0
    if not 1 <= port <= 65535:
        raise ValueError("Ollama endpoint must be a loopback HTTP origin such as http://127.0.0.1:11434.")
    address = "[::1]" if match.group(1) == "[::1]" else "127.0.0.1"
    return f"http://{address}:{port}"


def load_env() -> None:
    """Small local .env reader; no expansion or code evaluation."""
    path = ROOT / ".env"
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip() and not line.lstrip().startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


@dataclass(frozen=True)
class GitHubTarget:
    repo: str
    base: str

    def __post_init__(self) -> None:
        if (not isinstance(self.repo, str)
                or not re.fullmatch(r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9_.-]{1,100}", self.repo)
                or self.repo.split("/")[1] in {".", ".."} or self.repo.lower().endswith(".git")):
            raise ValueError("A GitHub target repository must use owner/repo format")
        if (not isinstance(self.base, str)
                or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9._/-]{0,199}", self.base)
                or ".." in self.base or self.base.endswith(".")
                or any(not part or part.startswith(".") or part.endswith(".lock") for part in self.base.split("/"))):
            raise ValueError("A GitHub target base must be a valid branch name")


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    api_key: str = ""
    model: str = "gpt-4.1"
    image: str = "python:3.11-slim"
    github_token: str = field(default="", repr=False)
    repositories: dict[str, Path] | None = None
    max_context_chars: int = 90_000
    max_context_tokens: int = 24_000
    max_output_tokens: int = 10_000
    provider_timeout_seconds: int = 90
    inference_provider: InferenceProvider = "ollama"
    ollama_model: str = DEFAULT_OLLAMA_MODEL
    ollama_endpoint: str = DEFAULT_OLLAMA_ENDPOINT
    ollama_seed: int = 0
    ollama_temperature: float = 0
    ollama_model_digest: str | None = None
    ollama_timeout_seconds: int = 300
    github_targets: dict[str, GitHubTarget] | None = None
    github_publish_token: str = field(default="", repr=False)
    max_concurrent_jobs: int = 1
    queue_capacity: int = 4
    repair_attempts: int = 3
    patch_format: Literal["provider_default", "unified_diff"] = "provider_default"
    openai_budget_microusd: int = 0
    openai_input_microusd_per_million: int = 0
    openai_output_microusd_per_million: int = 0
    python_images: dict[str, str] = field(default_factory=dict)
    wheelhouse: Path | None = None
    test_coverage: bool = False
    github_app_id: str = ""
    github_app_slug: str = ""
    github_app_key: Path | None = field(default=None, repr=False)
    github_webhook_secret: str = field(default="", repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.python_images, dict) or any(
            not re.fullmatch(r"3\.(?:1[1-9]|[2-9][0-9])", minor)
            or not isinstance(image, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9./:@_-]{0,254}", image)
            for minor, image in self.python_images.items()
        ):
            raise ValueError("FIXFORGE_PYTHON_IMAGES must map Python minors to local Docker image references")
        if self.github_app_id or self.github_app_key or self.github_app_slug:
            if (not re.fullmatch(r"[1-9][0-9]{0,19}", self.github_app_id) or self.github_app_key is None
                    or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,99}", self.github_app_slug)):
                raise ValueError("Configure the GitHub App ID, slug, and local private key file together")
        object.__setattr__(self, "ollama_endpoint", ollama_endpoint(self.ollama_endpoint))
        if type(self.ollama_temperature) not in {float, int} or not 0 <= self.ollama_temperature <= 1:
            raise ValueError("Ollama temperature must be between 0 and 1")
        if self.ollama_model_digest is not None and not re.fullmatch(r"[a-f0-9]{64}", self.ollama_model_digest):
            raise ValueError("Ollama model digest must be a SHA-256 digest")
        if self.inference_provider not in {"openai", "ollama"}:
            raise ValueError("FIXFORGE_INFERENCE_PROVIDER must be openai or ollama")
        for name, low, high in (("max_context_chars", 1000, 120_000),
                                ("max_context_tokens", 256, 100_000),
                                ("max_output_tokens", 256, 16_000),
                                ("provider_timeout_seconds", 5, 120),
                                ("ollama_timeout_seconds", 5, 600),
                                ("max_concurrent_jobs", 1, 8),
                                ("queue_capacity", self.max_concurrent_jobs, 100),
                                ("repair_attempts", 1, 3),
                                ("ollama_seed", 0, 2**31 - 1),
                                ("openai_budget_microusd", 0, 1_000_000_000_000),
                                ("openai_input_microusd_per_million", 0, 1_000_000_000),
                                ("openai_output_microusd_per_million", 0, 1_000_000_000)):
            value = getattr(self, name)
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"{name} must be an integer between {low} and {high}")
        if self.patch_format not in {"provider_default", "unified_diff"}:
            raise ValueError("FIXFORGE_PATCH_FORMAT must be provider_default or unified_diff")

    def require_openai_budget(self) -> None:
        if not (self.openai_budget_microusd and self.openai_input_microusd_per_million
                and self.openai_output_microusd_per_million):
            raise ValueError("Configure the OpenAI workspace budget and both model rates before using cloud inference.")

    def model_for(self, provider: InferenceProvider) -> str:
        return self.ollama_model if provider == "ollama" else self.model

    def inference_limits(self, provider: InferenceProvider) -> dict[str, int]:
        if provider == "ollama":
            output = min(self.max_output_tokens, 4096)
            return dict(context_chars=min(self.max_context_chars, 16_000),
                        context_tokens=min(self.max_context_tokens, OLLAMA_CONTEXT_TOKENS - output - 1500),
                        output_tokens=output,
                        timeout_seconds=self.ollama_timeout_seconds)
        return dict(context_chars=self.max_context_chars, context_tokens=self.max_context_tokens,
                    output_tokens=self.max_output_tokens,
                    timeout_seconds=self.provider_timeout_seconds)

    @classmethod
    def from_env(cls) -> "Settings":
        load_env()
        repos = json.loads(os.getenv("FIXFORGE_REPOSITORIES", "{}"))
        if not isinstance(repos, dict):
            raise ValueError("FIXFORGE_REPOSITORIES must be a JSON object")
        targets = json.loads(os.getenv("FIXFORGE_GITHUB_TARGETS", "{}"))
        if not isinstance(targets, dict) or any(
            key not in repos or not isinstance(target, dict) or set(target) != {"repo", "base"}
            for key, target in targets.items()
        ):
            raise ValueError("FIXFORGE_GITHUB_TARGETS must map registered repository IDs to repo and base")
        return cls(
            data_dir=Path(os.getenv("FIXFORGE_DATA_DIR", str(ROOT / ".fixforge"))).resolve(),
            api_key=os.getenv("OPENAI_API_KEY", ""),
            model=os.getenv("FIXFORGE_MODEL", "gpt-4.1"),
            image=os.getenv("FIXFORGE_SANDBOX_IMAGE", "python:3.11-slim"),
            github_token=os.getenv("GITHUB_TOKEN", ""),
            repositories={k: Path(v).resolve() for k, v in repos.items()},
            max_context_chars=int(os.getenv("FIXFORGE_MAX_CONTEXT_CHARS", "90000")),
            max_context_tokens=int(os.getenv("FIXFORGE_MAX_CONTEXT_TOKENS", "24000")),
            max_output_tokens=int(os.getenv("FIXFORGE_MAX_OUTPUT_TOKENS", "10000")),
            provider_timeout_seconds=int(os.getenv("FIXFORGE_PROVIDER_TIMEOUT_SECONDS", "90")),
            inference_provider=os.getenv("FIXFORGE_INFERENCE_PROVIDER", "ollama"),
            ollama_model=os.getenv("FIXFORGE_OLLAMA_MODEL", DEFAULT_OLLAMA_MODEL),
            ollama_endpoint=os.getenv("FIXFORGE_OLLAMA_ENDPOINT", DEFAULT_OLLAMA_ENDPOINT),
            ollama_timeout_seconds=int(os.getenv("FIXFORGE_OLLAMA_TIMEOUT_SECONDS", "300")),
            github_targets={key: GitHubTarget(**target) for key, target in targets.items()},
            github_publish_token=os.getenv("FIXFORGE_GITHUB_PUBLISH_TOKEN", ""),
            max_concurrent_jobs=int(os.getenv("FIXFORGE_MAX_CONCURRENT_JOBS", "1")),
            queue_capacity=int(os.getenv("FIXFORGE_QUEUE_CAPACITY", "4")),
            repair_attempts=int(os.getenv("FIXFORGE_REPAIR_ATTEMPTS", "3")),
            patch_format=os.getenv("FIXFORGE_PATCH_FORMAT", "provider_default"),
            openai_budget_microusd=int(os.getenv("FIXFORGE_OPENAI_BUDGET_MICROUSD", "0")),
            openai_input_microusd_per_million=int(os.getenv("FIXFORGE_OPENAI_INPUT_MICROUSD_PER_MILLION", "0")),
            openai_output_microusd_per_million=int(os.getenv("FIXFORGE_OPENAI_OUTPUT_MICROUSD_PER_MILLION", "0")),
            python_images=json.loads(os.getenv("FIXFORGE_PYTHON_IMAGES", "{}")),
            wheelhouse=Path(path).absolute() if (path := os.getenv("FIXFORGE_WHEELHOUSE")) else None,
            test_coverage=os.getenv("FIXFORGE_TEST_COVERAGE", "0") == "1",
            github_app_id=os.getenv("FIXFORGE_GITHUB_APP_ID", ""),
            github_app_slug=os.getenv("FIXFORGE_GITHUB_APP_SLUG", ""),
            github_app_key=Path(path).absolute() if (path := os.getenv("FIXFORGE_GITHUB_APP_KEY_FILE")) else None,
            github_webhook_secret=os.getenv("FIXFORGE_GITHUB_WEBHOOK_SECRET", ""),
        )
