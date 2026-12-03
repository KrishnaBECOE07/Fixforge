"""Build and check the exact issue text and Python source sent for inference."""
from __future__ import annotations

import json
import re

from .config import DEFAULT_OLLAMA_ENDPOINT, Settings
from .intelligence import is_test_path
from .policy import validate_regression
from .store import digest


CREDENTIAL_PATTERNS = (
    re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----"),
    re.compile(r"\b(?:sk-(?:(?:proj|svcacct)-)?[A-Za-z0-9_-]{20,}"
               r"|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
               r"|(?:AKIA|ASIA)[A-Z0-9]{16})\b"),
    re.compile(r"""\b(?:password|api_key|access_token|client_secret)\s*['"]?\s*[:=]\s*['"][^'"\s]{12,}['"]""",
               re.IGNORECASE),
)
REVIEW_POLICY_VERSION = 3


def contains_credential(text: str) -> bool:
    return any(pattern.search(text) for pattern in CREDENTIAL_PATTERNS)


def input_size(value: dict) -> int:
    # The adapters serialize this object as ASCII JSON. A byte-based allowance is
    # conservative for the supported byte-level tokenizers and counts escape overhead.
    return len(json.dumps(value).encode("utf-8"))


def source_lines(source: str) -> list[str]:
    parts = source.split("\n")
    return [part + "\n" for part in parts[:-1]] + ([parts[-1]] if parts[-1] else [])


def choose_context(settings: Settings, provider: str, reviewed: dict, files: dict, index: list[dict]) -> list[dict]:
    limits = settings.inference_limits(provider)
    cap = limits["context_tokens"]
    chars = limits["context_chars"] - len(reviewed.get("supplied_regression", ""))
    if input_size(reviewed) >= cap or chars <= 0:
        raise ValueError("The issue or supplied regression exhausts the inference context budget. Shorten it and review again.")
    selected = reviewed["untrusted_repository"]
    ranked = [entry for entry in index if entry.get("relevance", 1) > 0] or index
    if ranked and all(is_test_path(entry["path"]) for entry in ranked):
        production = next((entry for entry in index if not is_test_path(entry["path"])), None)
        if production:
            ranked = [production, *ranked]

    def fits(entry: dict, soft_limit: int) -> bool:
        return (len(entry["source"]) <= chars and input_size(entry) <= soft_limit and
                input_size({**reviewed, "untrusted_repository": [*selected, entry]}) <= cap)

    for position, entry in enumerate(ranked):
        path, source = entry["path"], files[entry["path"]]
        if contains_credential(path) or contains_credential(source):
            raise ValueError("Potential credential in a selected Python file. Remove it before reviewing source.")
        full = {"path": path, "source": source}
        symbols = sorted(entry.get("symbols", []),
                         key=lambda symbol: (-symbol.get("context_relevance", 0), symbol["line"]))
        remaining = cap - input_size(reviewed)
        soft_limit = max(500, remaining * 2 // 3) if position + 1 < len(ranked) and symbols else remaining
        chosen = full if fits(full, soft_limit) else None
        if chosen is None and symbols:
            lines = source_lines(source)
            for symbol in symbols:
                start, end = symbol.get("start_line", symbol["line"]), symbol["end_line"]
                excerpt = {"path": path, "source": "".join(lines[start - 1:end]), "start_line": start, "end_line": end}
                if fits(excerpt, soft_limit):
                    chosen = excerpt
                    break
        if chosen is None and fits(full, remaining):
            chosen = full
        if chosen is not None:
            selected.append(chosen)
            chars -= len(chosen["source"])
        if len(selected) == 20:
            break
    return selected


def fit_correction(request: dict, cap: int) -> dict:
    result = {**request, "untrusted_repository": list(request["untrusted_repository"])}
    feedback = dict(result.get("verification_feedback", {}))
    if feedback and input_size(result) > cap:
        feedback.pop("previous_patch_excerpt", None)
        result["verification_feedback"] = feedback
    while len(result["untrusted_repository"]) > 1 and input_size(result) > cap:
        result["untrusted_repository"].pop()
    if input_size(result) > cap:
        raise ValueError("Verification feedback and the fixed regression exceed the inference context budget.")
    return result


def expand_reviewed_edits(edits: list[dict], files: dict[str, str], disclosure: dict) -> list[dict]:
    reviewed = {entry["path"]: entry for entry in disclosure["input"]["untrusted_repository"]}
    expanded = []
    for edit in edits:
        entry = reviewed.get(edit["path"])
        if entry is None:
            raise ValueError("The patch targets a file outside the reviewed model input.")
        if "start_line" not in entry:
            expanded.append(edit)
            continue
        original = source_lines(files[edit["path"]])
        start, end = entry["start_line"] - 1, entry["end_line"]
        if not 0 <= start < end <= len(original) or "".join(original[start:end]) != entry["source"]:
            raise ValueError("The reviewed line range no longer matches its source.")
        if end < len(original) and not edit["content"].endswith("\n"):
            raise ValueError("An excerpt edit must preserve the newline before the remaining source.")
        expanded.append({**edit, "content": "".join(original[:start]) + edit["content"] + "".join(original[end:])})
    return expanded


def prepare_disclosure(settings: Settings, run: dict, files: dict[str, str],
                       index: list[dict], revision: dict, *, policy_version: int = REVIEW_POLICY_VERSION) -> dict:
    provider = run["provider"]
    issue = {"title": run["title"], "body": run["body"]}
    if any(contains_credential(text) for text in issue.values()):
        raise ValueError("Potential credential in issue text. Remove it before reviewing source for inference.")

    selected = []
    budget = settings.inference_limits(provider)["context_chars"]
    reviewed_input = dict(issue=issue, untrusted_repository=selected)
    if (regression := run.get("supplied_regression")) is not None:
        if contains_credential(regression):
            raise ValueError("Potential credential in the supplied regression. Remove it before reviewing source.")
        try:
            validate_regression(regression, files)
        except SyntaxError as exc:
            location = f" on line {exc.lineno}" if exc.lineno is not None else ""
            raise ValueError(f"Supplied regression has invalid Python syntax{location}.") from None
        budget -= len(regression)
        if budget <= 0:
            raise ValueError("Supplied regression leaves no room for repository source. Shorten the test.")
        reviewed_input["supplied_regression"] = regression
    if policy_version >= REVIEW_POLICY_VERSION:
        selected = choose_context(settings, provider, reviewed_input, files, index)
    for entry in index if policy_version < REVIEW_POLICY_VERSION else ():
        path = entry["path"]
        source = files[path]
        if len(source) > budget:
            continue
        if contains_credential(path):
            raise ValueError("Potential credential in a selected Python path. Review the checkout before continuing.")
        if contains_credential(source):
            raise ValueError(f"Potential credential in {path}. Remove it before reviewing source for inference.")
        selected.append({"path": path, "source": source})
        budget -= len(source)
        if len(selected) == 20:
            break
    if not selected:
        raise ValueError("No Python file fits the configured source context budget.")

    disclosure = dict(repository_id=run["repository_id"], issue_url=run.get("issue_url"),
                      provider=provider, model=settings.model_for(provider),
                      source_identity_sha256=revision["identity_sha256"],
                      input=reviewed_input)
    if policy_version >= 2:
        disclosure["repair_policy"] = {"version": policy_version, "candidate_attempt_limit": settings.repair_attempts,
                                       "patch_format": settings.patch_format,
                                       "feedback": "verification diagnostics and a fixed regression"}
    if policy_version >= REVIEW_POLICY_VERSION:
        disclosure["context_budget"] = {"token_limit": settings.inference_limits(provider)["context_tokens"],
                                        "input_token_upper_bound": input_size(reviewed_input)}
    if provider == "ollama" and settings.ollama_endpoint != DEFAULT_OLLAMA_ENDPOINT:
        disclosure["ollama_endpoint"] = settings.ollama_endpoint
    return {**disclosure, "sha256": digest(disclosure)}


def require_review(expected: str | None, disclosure: dict) -> None:
    if expected != disclosure["sha256"]:
        raise ValueError("Source, issue, regression, model, or provider changed since review. Review source again before starting.")
