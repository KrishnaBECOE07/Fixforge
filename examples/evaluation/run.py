"""Run resumable local Ollama repair comparisons with isolated acceptance tests."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import tempfile
from dataclasses import replace
from pathlib import Path

from fixforge.config import DEFAULT_OLLAMA_ENDPOINT, DEFAULT_OLLAMA_MODEL, Settings, load_env
from fixforge.jobs import execution_lock
from fixforge.providers import check_ollama_model, list_ollama_models, ollama_model_version, warm_ollama_model
from fixforge.sandbox import resolve_docker_image
from fixforge.store import Store, digest, now

from .benchmark import (CONFIGURATIONS, DEFAULT_CONFIGURATIONS, InfrastructureFailure, acceptance_result,
                        engine_for, execute, materialize, result_for, validate_control)
from .corpus import CASES, HERE, corpus_fingerprint
from .report import INFRASTRUCTURE_FAILURE, SCHEMA_VERSION, checkpoint


def protocol_fingerprint() -> str:
    root = HERE.parent.parent
    files = sorted([*HERE.glob("*.py"), *(root / "fixforge").glob("*.py")])
    return digest({path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
                   for path in files})


def make_report(args: argparse.Namespace) -> dict:
    profile_names = args.configuration or (("operator",) if args.operator_test else DEFAULT_CONFIGURATIONS)
    cases = list(dict.fromkeys(args.case or CASES))
    configs = list(dict.fromkeys(profile_names))
    repeats = args.repeats if args.repeats is not None else 3
    settings = Settings(data_dir=args.output, image=args.image or os.getenv("FIXFORGE_SANDBOX_IMAGE", "python:3.11-slim"),
                        ollama_endpoint=args.endpoint or os.getenv("FIXFORGE_OLLAMA_ENDPOINT", DEFAULT_OLLAMA_ENDPOINT),
                        ollama_model=args.model or os.getenv("FIXFORGE_OLLAMA_MODEL", DEFAULT_OLLAMA_MODEL),
                        ollama_timeout_seconds=(args.timeout if args.timeout is not None else
                                                int(os.getenv("FIXFORGE_OLLAMA_TIMEOUT_SECONDS", "300"))),
                        max_context_chars=args.context_chars if args.context_chars is not None else 1200,
                        max_output_tokens=args.output_tokens if args.output_tokens is not None else 1800,
                        ollama_temperature=args.temperature if args.temperature is not None else 0.2,
                        patch_format=args.patch_format or "provider_default",
                        repair_attempts=args.repair_attempts or 3)
    plan = {
        "cases": cases, "configurations": configs, "repeats": repeats,
        "profiles": {name: vars(CONFIGURATIONS[name]) for name in configs},
        "settings": {key: getattr(settings, key) for key in (
            "image", "ollama_endpoint", "ollama_model", "ollama_timeout_seconds",
            "max_context_chars", "max_output_tokens", "patch_format", "repair_attempts", "ollama_temperature",
        )},
    }
    trials = {}
    for case_number, name in enumerate(cases):
        for repeat in range(1, repeats + 1):
            rotation = (case_number + repeat - 1) % len(configs)
            for config in configs[rotation:] + configs[:rotation]:
                trials[f"{name}/{repeat}/{config}"] = {
                    "case": name, "category": CASES[name].category, "repeat": repeat, "seed": repeat - 1,
                    "configuration": config, "infrastructure_failures": [], "generation": 0,
                }
    return {"schema_version": SCHEMA_VERSION, "status": "created", "started_at": now(), "plan": plan,
            "plan_sha256": digest(plan), "corpus_sha256": corpus_fingerprint(), "protocol_sha256": protocol_fingerprint(),
            "environment": {}, "events": [], "controls": {}, "trials": trials}


def load_report(path: Path) -> dict:
    report = json.loads(path.read_text(encoding="utf-8"))
    if report.get("schema_version") != SCHEMA_VERSION:
        raise ValueError("This report predates resumable comparisons. Start a new experiment.")
    if report.get("plan_sha256") != digest(report["plan"]):
        raise ValueError("The saved experiment plan changed. Restore it or start a new experiment.")
    if report.get("corpus_sha256") != corpus_fingerprint() or report.get("protocol_sha256") != protocol_fingerprint():
        raise ValueError("The benchmark code or fixtures changed. Resume on the original revision or start a new experiment.")
    return report


def preflight(settings: Settings, expected: dict) -> dict:
    endpoint, model = settings.ollama_endpoint, settings.ollama_model
    try:
        models = list_ollama_models(endpoint)
    except ValueError as exc:
        raise InfrastructureFailure("provider_health", str(exc)) from None
    try:
        check_ollama_model(model, endpoint)
        model_digest = ollama_model_version(model, endpoint, models=models)
        if model_digest is None:
            raise ValueError(f"Ollama at {endpoint} did not list a digest for {model}. Pull the local model or check its tag.")
        if expected and model_digest != expected["model_digest"]:
            raise ValueError("The installed model digest differs from the saved experiment. Restore the original model to resume.")
    except ValueError as exc:
        raise InfrastructureFailure("model_availability", str(exc)) from None
    try:
        image, architecture = resolve_docker_image(expected.get("image_id", settings.image))
    except ValueError as exc:
        raise InfrastructureFailure("docker", str(exc)) from None
    try:
        warm_ollama_model(model, endpoint, settings.ollama_timeout_seconds)
    except ValueError as exc:
        raise InfrastructureFailure("model_warmup", str(exc)) from None
    return {"model_digest": model_digest, "image_id": image, "architecture": architecture}


def run_experiment(directory: Path, report: dict, *, preflight_only: bool = False) -> int:
    report_path = directory / "report.json"
    pending = [(key, trial) for key, trial in report["trials"].items() if trial.get("result") is None]
    if not pending:
        return 0
    store_path = directory / "db"
    settings = Settings(data_dir=store_path, **report["plan"]["settings"])
    active = None
    report["status"] = "running"
    checkpoint(report_path, report)
    try:
        environment = preflight(settings, report["environment"])
        report["environment"] = environment
        report["events"].append({"at": now(), "classification": "preflight_passed", "phase": "startup"})
        if preflight_only:
            report["status"] = "ready"
            checkpoint(report_path, report)
            return 0
        checkpoint(report_path, report)
        repositories = {case_id: directory / "s" / case_id for case_id in report["plan"]["cases"]}
        settings = replace(settings, repositories=repositories, image=environment["image_id"],
                           ollama_model_digest=environment["model_digest"])
        store = Store(store_path)
        for key, trial in pending:
            active = trial
            case_id = trial["case"]
            case = CASES[case_id]
            repository = materialize(repositories[case_id], case)
            if case_id not in report["controls"]:
                report["controls"][case_id] = {
                    "acceptance_test_sha256": hashlib.sha256(case.acceptance.encode()).hexdigest(),
                    "original": validate_control(directory, case, settings.image),
                }
                checkpoint(report_path, report)
            before = report["controls"][case_id]["original"]
            engine = engine_for(settings, store, trial["configuration"], trial["repeat"])
            request_key = digest({"trial": key, "generation": trial["generation"]})
            run = engine.prepare(request_key, case_id, case, repository)
            trial["run_id"] = run["id"]
            checkpoint(report_path, report)
            print(f"Running {key} ({run['id']})", flush=True)
            run = execute(engine, run["id"])
            after = acceptance_result(directory, case, settings.image, before, run)
            trial["result"] = result_for(run, before, after)
            checkpoint(report_path, report)
            print(f"  {trial['result']['classification']}", flush=True)
            active = None
    except (InfrastructureFailure, OSError, sqlite3.Error) as exc:
        phase = exc.phase if isinstance(exc, InfrastructureFailure) else "storage"
        error = str(exc) if isinstance(exc, InfrastructureFailure) else f"{type(exc).__name__} while accessing benchmark files."
        incident = {"at": now(), "phase": phase, "classification": INFRASTRUCTURE_FAILURE, "error": error}
        if active is None:
            report["events"].append(incident)
        else:
            active["infrastructure_failures"].append({**incident, "run_id": active.get("run_id")})
            if isinstance(exc, InfrastructureFailure) and exc.retry_repair:
                active["generation"] += 1
                active.pop("run_id", None)
        report["status"] = "paused"
        checkpoint(report_path, report)
        print(f"Benchmark paused ({phase}). {error}", flush=True)
        print(f'Resume with --resume "{directory}"', flush=True)
        return 2
    except KeyboardInterrupt:
        report["status"] = "interrupted"
        report["events"].append({"at": now(), "classification": "interrupted", "phase": "execution"})
        checkpoint(report_path, report)
        print(f'Benchmark interrupted. Resume with --resume "{directory}"', flush=True)
        return 130

    report["status"] = "completed"
    report["finished_at"] = now()
    checkpoint(report_path, report)
    for name, totals in report["summary"]["configurations"].items():
        score = totals["independent_resolution_rate"]
        print(f"{name}: resolved {score['count']}/{score['eligible']}", flush=True)
    return 0


def parse_args(argv: list[str] | None) -> tuple[argparse.ArgumentParser, argparse.Namespace]:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", help="A locally installed Ollama model")
    parser.add_argument("--endpoint", help="Loopback Ollama HTTP origin")
    parser.add_argument("--image", help="A pre-pulled Linux Docker image")
    parser.add_argument("--case", action="append", choices=CASES, help="Select a case. Repeat to select several.")
    parser.add_argument("--configuration", action="append", choices=CONFIGURATIONS,
                        help="Select a configuration. Repeat to select several.")
    parser.add_argument("--operator-test", action="store_true", help="Run the optional operator-supplied regression configuration")
    parser.add_argument("--repeats", type=int, choices=range(1, 21), help="Repetitions per case and configuration (default 3)")
    parser.add_argument("--patch-format", choices=("provider_default", "unified_diff"))
    parser.add_argument("--repair-attempts", type=int, choices=(2, 3), help="Candidate limit in feedback configurations")
    parser.add_argument("--timeout", type=int, help="Ollama request timeout in seconds")
    parser.add_argument("--context-chars", type=int, help="Shared source character budget (default 1200)")
    parser.add_argument("--output-tokens", type=int, help="Shared output token budget (default 1800)")
    parser.add_argument("--temperature", type=float, help="Shared Ollama sampling temperature (default 0.2)")
    parser.add_argument("--output", type=Path, default=Path(".fixforge/evaluation"))
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--preflight-only", action="store_true", help="Check and warm dependencies, then save a resumable report")
    action.add_argument("--validate-corpus", action="store_true", help="Run buggy and fixed corpus controls in Docker without inference")
    parser.add_argument("--resume", type=Path, help="Resume an experiment directory or report.json with the original plan")
    args = parser.parse_args(argv)
    if args.operator_test and args.configuration:
        parser.error("--operator-test and --configuration cannot be combined")
    if args.resume and (args.validate_corpus or args.operator_test or any(
        getattr(args, field) is not None for field in (
            "model", "endpoint", "image", "case", "configuration", "repeats", "patch_format",
            "repair_attempts", "timeout", "context_chars", "output_tokens", "temperature",
        )
    )):
        parser.error("--resume keeps the original cases, configurations and provider settings")
    return parser, args


def main(argv: list[str] | None = None) -> int:
    load_env()
    parser, args = parse_args(argv)
    try:
        if args.validate_corpus:
            image, _ = resolve_docker_image(args.image or os.getenv("FIXFORGE_SANDBOX_IMAGE", "python:3.11-slim"))
            args.output.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix="corpus-", dir=args.output.resolve()) as output:
                cases = list(dict.fromkeys(args.case or CASES))
                for name in cases:
                    for attempt in range(2):
                        try:
                            validate_control(Path(output), CASES[name], image, reference=True)
                            break
                        except InfrastructureFailure as exc:
                            if exc.phase != "docker" or attempt == 1:
                                raise ValueError(f"{name} failed validation. {exc}") from None
                            print(f"Retrying {name} after a Docker runner error. {exc}", flush=True)
                    print(f"Validated {name}", flush=True)
            print(f"Corpus controls passed for {len(cases)} cases.", flush=True)
            return 0

        if args.resume:
            path = args.resume.resolve()
            directory = path.parent if path.name == "report.json" else path
            if not (directory / "report.json").is_file():
                raise ValueError("No report.json exists at the specified experiment path.")
        else:
            report = make_report(args)
            args.output.mkdir(parents=True, exist_ok=True)
            directory = Path(tempfile.mkdtemp(prefix="trial-", dir=args.output.resolve()))
        with execution_lock(directory / "experiment.lock") as acquired:
            if not acquired:
                raise ValueError("Another process is already running this experiment.")
            if args.resume:
                report = load_report(directory / "report.json")
            print(f"Benchmark report at {directory / 'report.json'}", flush=True)
            return run_experiment(directory, report, preflight_only=args.preflight_only)
    except (ValueError, OSError) as exc:
        parser.exit(2, f"Benchmark setup stopped. {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
