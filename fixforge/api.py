from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from . import __version__

from .config import ROOT, InferenceProvider, Settings
from .disclosure import REVIEW_POLICY_VERSION, prepare_disclosure, require_review
from .engine import Engine, review_markdown
from .fixtures import FIXTURES
from .github_app import GitHubApp, GitHubRateLimited, MAX_WEBHOOK_BYTES, WEBHOOK_PATH, signed_event
from .intelligence import read_sources
from .metrics import model_outcomes, operational_metrics
from .providers import check_ollama_model, check_openai_model, read_github_issue
from .provenance import assert_source_current, capture_source, git_state
from .python_project import project_plan, repository_metadata
from .publisher import (approval_target, check_publication_access, preview_publication,
                        publication_credentials_configured, publication_lock, publish_repair)
from .sandbox import docker_available, resolve_docker_image
from .store import ACTIVE_STATUSES, DuplicateDelivery, QueueFull, Store, digest, verify_record


class IssueInput(BaseModel):
    repository_id: str | None = None
    title: str = Field(default="", max_length=250)
    body: str = Field(default="", max_length=20_000)
    issue_url: str = Field(default="", max_length=1000)
    supplied_regression: str = Field(default="", max_length=8000)


class RunInput(IssueInput):
    provider: Literal["demo", "openai", "ollama"] = "demo"
    fixture_id: str | None = None
    source_review_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class SourcePreviewInput(IssueInput):
    provider: InferenceProvider | None = None


class RepositoryInput(BaseModel):
    repository_id: str | None = None


class PreflightInput(RepositoryInput):
    provider: InferenceProvider


def check_result(status: str, detail: str, hint: str | None = None) -> dict:
    return {"status": status, "detail": detail, **({"hint": hint} if hint else {})}


def require_test_layout(files: dict[str, str], plan: dict) -> None:
    if plan["framework"] == "pytest":
        if plan["test_files"]:
            return
    elif any(path.startswith("tests/") and path.rsplit("/", 1)[-1].startswith("test_") for path in files):
        return
    raise ValueError("Add a discoverable pytest test or a unittest test under tests/ named test_*.py.")


def repository_readiness(repository: Path | None, settings: Settings) -> tuple[dict, int | None]:
    if repository is None:
        return check_result("blocked", "Select a server-registered repository.",
                            "Register a checkout in FIXFORGE_REPOSITORIES and restart FixForge."), None
    count = None
    try:
        files = read_sources(repository)
        count = len(files)
        plan = project_plan(repository, files, repository_metadata(repository), settings)
        require_test_layout(files, plan)
        return check_result("ready", f"Detected {plan['framework']} on Python {plan['python_minor']}. "
                            "The isolated baseline checks compatibility."), count
    except (OSError, UnicodeError):
        return check_result("blocked", "Could not read the registered Python source as UTF-8."), count
    except ValueError as exc:
        return check_result("blocked", str(exc)), count


class ReviewInput(BaseModel):
    decision: Literal["approve", "reject"]
    patch_sha256: str = Field(min_length=64, max_length=64)
    note: str = Field(default="", max_length=2000)
    publication_target_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class PublicationInput(BaseModel):
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    store = Store(settings.data_dir)
    engine = Engine(settings, store)
    github_app = GitHubApp(settings) if settings.github_app_id else None

    async def process_webhooks(stop: asyncio.Event):
        while not stop.is_set():
            try:
                if await asyncio.to_thread(store.process_github_delivery,
                                           github_app.invalidate if github_app else lambda _: None):
                    continue
            except sqlite3.Error:
                logging.getLogger(__name__).warning("GitHub webhook queue temporarily unavailable")
            try:
                await asyncio.wait_for(stop.wait(), timeout=0.5)
            except TimeoutError:
                continue

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        engine.worker.start()
        stop = asyncio.Event()
        webhooks = asyncio.create_task(process_webhooks(stop)) if settings.github_webhook_secret else None
        try:
            yield
        finally:
            if webhooks is not None:
                stop.set()
                await webhooks
            await asyncio.to_thread(engine.worker.stop)

    app = FastAPI(title="FixForge", version=__version__, lifespan=lifespan)
    app.state.store, app.state.engine = store, engine

    @app.middleware("http")
    async def local_boundary(request: Request, call_next):
        # This edition is a single-user loopback app, not an Internet-facing service.
        host = urlparse("//" + request.headers.get("host", "")).hostname
        if host not in {"127.0.0.1", "localhost", "testserver"}:
            return JSONResponse({"detail": "FixForge is a local-only service"}, status_code=403)
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            origin = request.headers.get("origin")
            allowed = {f"http://{request.headers.get('host')}", "http://127.0.0.1:5173", "http://localhost:5173"}
            if origin and origin not in allowed:
                return JSONResponse({"detail": "Cross-origin writes are forbidden"}, status_code=403)
            if request.headers.get("content-type", "").split(";")[0] != "application/json":
                return JSONResponse({"detail": "Use application/json"}, status_code=415)
            try:
                limit = MAX_WEBHOOK_BYTES if request.url.path == WEBHOOK_PATH else 40_000
                if int(request.headers.get("content-length", "0")) > limit:
                    return JSONResponse({"detail": "Request too large"}, status_code=413)
            except ValueError:
                return JSONResponse({"detail": "Invalid content length"}, status_code=400)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self' ws://127.0.0.1:* ws://localhost:*; frame-ancestors 'none'"
        return response

    def get_run(run_id: str) -> dict:
        try:
            return store.get(run_id)
        except KeyError:
            raise HTTPException(404, "Run not found") from None

    def resolve_issue(data: IssueInput) -> tuple[Path, dict]:
        repository = (settings.repositories or {}).get(data.repository_id)
        if repository is None:
            raise HTTPException(422, "Select a server-registered repository")
        values = dict(title=data.title.strip(), body=data.body, repo=data.repository_id,
                      number=None, repository_id=data.repository_id, fixture_id=None, tags=["AI repair"])
        if data.issue_url.strip():
            target = (settings.github_targets or {}).get(data.repository_id)
            if target is None:
                raise HTTPException(422, "Map this checkout in FIXFORGE_GITHUB_TARGETS to import a GitHub issue, or enter the issue details manually.")
            try:
                token = github_app.token(target, "issues") if github_app else settings.github_token
                values.update(read_github_issue(data.issue_url.strip(), token,
                                                expected_repo=target.repo))
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from None
        if not values["title"].strip() or not values["body"].strip():
            detail = ("The GitHub issue needs a title and description. Clear the URL and enter the details manually."
                      if data.issue_url.strip() else "Enter a title and describe the expected behavior and how to reproduce the issue.")
            raise HTTPException(422, detail)
        if data.supplied_regression.strip():
            values["supplied_regression"] = data.supplied_regression.replace("\r\n", "\n").replace("\r", "\n")
        return repository, values

    def preview_source(repository: Path, values: dict, provider: InferenceProvider, *, require_tests: bool = False) -> dict:
        try:
            files, revision = capture_source(repository)
            if require_tests:
                require_test_layout(files, project_plan(repository, files, repository_metadata(repository), settings))
            index, receipt = engine.analyze_source(repository, files, values["title"] + " " + values["body"], revision)
            return {**prepare_disclosure(settings, {**values, "provider": provider}, files, index, revision),
                    "index_receipt": receipt}
        except (OSError, UnicodeError):
            raise HTTPException(422, "Could not read the registered Python source as UTF-8") from None
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @app.get("/api/health")
    def health():
        return {"status": "ok", "version": __version__}

    @app.post(WEBHOOK_PATH, status_code=202)
    async def github_webhook(request: Request):
        if not settings.github_webhook_secret:
            raise HTTPException(404, "GitHub webhooks are disabled")
        raw = bytearray()
        async for chunk in request.stream():
            if len(chunk) > MAX_WEBHOOK_BYTES - len(raw):
                raise HTTPException(413, "GitHub webhook is too large")
            raw.extend(chunk)
        try:
            delivery = signed_event(settings, request.headers, bytes(raw))
            await run_in_threadpool(store.enqueue_github_delivery, delivery)
        except PermissionError as exc:
            raise HTTPException(401, str(exc)) from None
        except DuplicateDelivery as exc:
            raise HTTPException(409, str(exc)) from None
        except (QueueFull, sqlite3.Error):
            raise HTTPException(503, "GitHub webhook queue is temporarily unavailable") from None
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        return {"accepted": True, "delivery_id": delivery["delivery_id"]}

    @app.get("/api/github/deliveries")
    def github_deliveries():
        return JSONResponse(store.github_deliveries(), headers={"Cache-Control": "no-store"})

    def provider_configs() -> dict:
        try:
            settings.require_openai_budget()
            budget_configured = True
        except ValueError:
            budget_configured = False
        return {"ollama": {"model": settings.ollama_model, "configured": bool(settings.ollama_model.strip())},
                "openai": {"model": settings.model, "configured": bool(settings.model.strip() and settings.api_key.strip()
                                                                       and budget_configured)}}

    @app.get("/api/config")
    def config():
        provider = settings.inference_provider
        providers = provider_configs()
        limits = settings.inference_limits(provider)
        return {"version": __version__, "model": settings.model_for(provider), "ai_provider": provider,
                "ai_configured": providers[provider]["configured"], "providers": providers,
                "repositories": list((settings.repositories or {}).keys()),
                "github_issue_repositories": {key: target.repo for key, target in (settings.github_targets or {}).items()},
                "demo_available": True, "github_configured": bool(github_app or settings.github_token),
                "github_app_install_url": (f"https://github.com/apps/{settings.github_app_slug}/installations/new"
                                           if github_app else None),
                "github_publish_configured": publication_credentials_configured(settings),
                "limits": {"context_chars": limits["context_chars"],
                           "context_tokens": limits["context_tokens"],
                           "output_tokens": limits["output_tokens"],
                           "provider_timeout_seconds": limits["timeout_seconds"],
                           "attempts": settings.repair_attempts,
                           "concurrent_jobs": settings.max_concurrent_jobs,
                           "queue_capacity": settings.queue_capacity},
                "edition": "local-first", "scope": "Python · pytest and unittest"}

    def check_model(provider: InferenceProvider) -> None:
        if provider == "ollama":
            check_ollama_model(settings.ollama_model, settings.ollama_endpoint)
        else:
            if not settings.api_key.strip():
                raise ValueError("Configure OPENAI_API_KEY in .env first")
            settings.require_openai_budget()
            check_openai_model(settings)

    def model_readiness(provider: InferenceProvider) -> dict:
        try:
            check_model(provider)
        except ValueError as exc:
            hint = ("Start Ollama with cloud features disabled. Pull the configured model if it is missing."
                    if provider == "ollama" else "Set the API key and model in .env, or select Ollama for local inference.")
            return check_result("blocked", str(exc), hint)
        detail = ("Local Ollama model is available." if provider == "ollama"
                  else "OpenAI model is accessible and a workspace budget is configured.")
        return check_result("ready", detail)

    def docker_readiness(repository: Path | None = None) -> dict:
        if not docker_available():
            return {"docker": check_result("blocked", "Start the Linux Docker engine before running repository code.",
                                          "Open Docker Desktop and use its Linux containers engine."),
                    "image": check_result("skipped", "Start Linux Docker to check the configured image.")}
        try:
            reference = settings.image if repository is None else project_plan(
                repository, read_sources(repository), repository_metadata(repository), settings)["image"]
            resolve_docker_image(reference)
            image = check_result("ready", f"{reference} is available locally.")
        except (OSError, ValueError) as exc:
            image = check_result("blocked", str(exc), "Pull the configured image from the Docker engine before trying again.")
        return {"docker": check_result("ready", "Linux Docker engine is running."), "image": image}

    @app.get("/api/repositories")
    def repositories():
        rows = []
        for repository_id, path in (settings.repositories or {}).items():
            readiness, count = repository_readiness(path, settings)
            source = None
            if path.is_dir():
                try:
                    state = git_state(path, include_branch=True)
                    source = {key: state.get(key) for key in ("kind", "branch", "commit", "dirty")}
                except (ValueError, OSError):
                    source = None
            target = (settings.github_targets or {}).get(repository_id)
            rows.append({"id": repository_id, "source": source, "python_files": count, "readiness": readiness,
                         "github": {"repo": target.repo, "base": target.base} if target else None})
        return JSONResponse(rows, headers={"Cache-Control": "no-store"})

    @app.post("/api/repair-preflight")
    def repair_preflight(data: PreflightInput):
        path = (settings.repositories or {}).get(data.repository_id)
        repository, _ = repository_readiness(path, settings)
        checks = {"repository": repository, "model": model_readiness(data.provider), **docker_readiness(path)}
        return JSONResponse({"checks": checks}, headers={"Cache-Control": "no-store"})

    @app.post("/api/system-diagnostics")
    def system_diagnostics(data: RepositoryInput):
        path = (settings.repositories or {}).get(data.repository_id)
        repository, _ = repository_readiness(path, settings)
        publishing = check_result("skipped", "Select a registered repository to check its GitHub target.")
        if data.repository_id in (settings.repositories or {}):
            try:
                if github_app:
                    check_publication_access(settings, data.repository_id, github_app)
                else:
                    check_publication_access(settings, data.repository_id)
                publishing = check_result("ready", "The configured GitHub base branch is readable. Write access is checked at publication.")
            except ValueError as exc:
                publishing = check_result("blocked", str(exc))
        checks = {"engine": check_result("ready", "The local engine responded."), "repository": repository,
                  **docker_readiness(path), "openai": model_readiness("openai"), "ollama": model_readiness("ollama"),
                  "publishing": publishing}
        return JSONResponse({"checks": checks}, headers={"Cache-Control": "no-store"})

    @app.get("/api/fixtures")
    def fixtures():
        return [fixture.public() for fixture in FIXTURES.values()]

    @app.post("/api/source-preview")
    def source_preview(data: SourcePreviewInput):
        repository, values = resolve_issue(data)
        preview = preview_source(repository, values, data.provider or settings.inference_provider)
        return JSONResponse(preview, headers={"Cache-Control": "no-store"})

    @app.get("/api/runs")
    def runs():
        return [{key: value for key, value in run.items() if key not in {"repair_attempts", "locked_regression"}}
                for run in store.list()]

    @app.get("/api/runs/{run_id}")
    def run_detail(run_id: str):
        run = get_run(run_id)
        target = approval_target(settings, run) if run.get("evidence") and run["status"] == "review" else None
        return {**run, "integrity_valid": verify_record(run),
                "review_publication_target": {**target, "sha256": digest(target)} if target else None}

    @app.post("/api/runs", status_code=202)
    def create_run(data: RunInput, request: Request):
        key = request.headers.get("idempotency-key")
        if key is not None and not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", key):
            raise HTTPException(422, "Idempotency-Key must be 1–128 letters, digits, or . _ : -")
        request_digest = digest(data.model_dump())
        try:
            previous = store.existing_submission(key, request_digest)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
        if previous is not None:
            return previous
        if data.provider == "demo":
            fixture = FIXTURES.get(data.fixture_id or "payment-zero")
            if fixture is None:
                raise HTTPException(422, "Unknown demo case")
            values = {**fixture.public(), "fixture_id": fixture.id}
            values.pop("id")
        else:
            if data.provider == "openai" and not settings.api_key.strip():
                raise HTTPException(409, "Configure OPENAI_API_KEY in .env first")
            if data.provider == "ollama" and not settings.ollama_model.strip():
                raise HTTPException(409, "Configure FIXFORGE_OLLAMA_MODEL in .env first")
            if data.source_review_sha256 is None:
                raise HTTPException(409, "Review source before starting an AI repair")
            repository, values = resolve_issue(data)
            if not docker_available():
                raise HTTPException(409, "Start the Linux Docker engine before running repository code")
            disclosure = preview_source(repository, values, data.provider, require_tests=True)
            try:
                require_review(data.source_review_sha256, disclosure)
                plan = project_plan(repository, read_sources(repository), repository_metadata(repository), settings)
                resolve_docker_image(plan["image"])
                check_model(data.provider)
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from None
            values["source_review_sha256"] = data.source_review_sha256
            values["reviewed_model"] = disclosure["model"]
            values["review_policy_version"] = REVIEW_POLICY_VERSION
        try:
            return store.create(provider=data.provider, idempotency_key=key, request_sha256=request_digest,
                                capacity=settings.queue_capacity, **values)
        except QueueFull as exc:
            raise HTTPException(429, str(exc)) from None
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    @app.post("/api/runs/{run_id}/cancel")
    def cancel_run(run_id: str):
        try:
            return store.cancel(run_id)
        except KeyError:
            raise HTTPException(404, "Run not found") from None
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    @app.post("/api/runs/{run_id}/review")
    def review(run_id: str, data: ReviewInput):
        def reviewed_target(run: dict) -> dict | None:
            target = approval_target(settings, run)
            if data.publication_target_sha256 is not None and data.publication_target_sha256 != digest(target):
                raise ValueError("The GitHub destination changed. Reopen the repair and review the current destination.")
            return target

        try:
            return store.decide(run_id, data.decision, data.patch_sha256, data.note,
                                source_check=lambda run: assert_source_current(
                                    (settings.repositories or {}).get(run.get("repository_id")), run.get("source_revision")),
                                publication_target=reviewed_target)
        except KeyError:
            raise HTTPException(404, "Run not found") from None
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    @app.get("/api/runs/{run_id}/publication-preview")
    def publication_preview(run_id: str):
        try:
            preview = preview_publication(settings, get_run(run_id))
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
        return JSONResponse(preview, headers={"Cache-Control": "no-store"})

    @app.post("/api/runs/{run_id}/publication")
    def publication(run_id: str, data: PublicationInput):
        get_run(run_id)
        try:
            with publication_lock(settings, run_id):
                run = get_run(run_id)
                if data.sha256 != preview_publication(settings, run)["sha256"]:
                    raise HTTPException(409, "The publication details changed. Review them again before publishing.")
                try:
                    result = publish_repair(settings, run, github_app) if github_app else publish_repair(settings, run)
                except (OSError, ValueError):
                    store.record_publication(run_id, None)
                    raise
                store.record_publication(run_id, result)
                return result
        except GitHubRateLimited as exc:
            raise HTTPException(429, str(exc), headers={"Retry-After": str(exc.retry_after)}) from None
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
        except OSError:
            raise HTTPException(409, "Could not prepare the approved Git handoff. Check the local checkout and retry.") from None

    @app.get("/api/runs/{run_id}/export/{kind}")
    def export(run_id: str, kind: Literal["patch", "evidence", "review"]):
        run = get_run(run_id)
        if not run.get("evidence") or not verify_record(run):
            raise HTTPException(409, "Only an intact verified run can be exported")
        if kind == "patch":
            content, extension, media = "".join(f["diff"] for f in run["files"]), "patch", "text/plain"
        elif kind == "review":
            content, extension, media = review_markdown(run), "md", "text/markdown"
        else:
            content = json.dumps({**run, "integrity_valid": True}, indent=2)
            extension, media = "json", "application/json"
        return Response(content, media_type=media,
                        headers={"Content-Disposition": f'attachment; filename="fixforge-{run_id}.{extension}"'})

    @app.get("/api/metrics")
    def metrics():
        runs = store.list()
        done = [r for r in runs if r["status"] not in ACTIVE_STATUSES | {"cancelled"}]
        verified = [r for r in done if r.get("evidence")]
        return dict(total=len(runs), completed=len(done), verified=len(verified),
                    approved=sum(r["status"] == "approved" for r in runs),
                    failed=sum(r["status"] == "failed" for r in runs),
                    cancelled=sum(r["status"] == "cancelled" for r in runs),
                    success_rate=round(100 * len(verified) / len(done), 1) if done else None,
                    mean_duration_ms=round(sum(r.get("duration_ms") or 0 for r in done) / len(done)) if done else None,
                    demo_runs=sum(r["provider"] == "demo" for r in runs),
                    ai_runs=sum(r["provider"] != "demo" for r in runs),
                    model_outcomes=model_outcomes(runs), operational=operational_metrics(runs))

    dist = ROOT / "web" / "dist"
    if dist.is_dir():
        if (dist / "assets").is_dir():
            app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

        @app.get("/{path:path}")
        def frontend(path: str):
            if path.startswith("api/"):
                raise HTTPException(404, "Unknown endpoint")
            return FileResponse(dist / "index.html")
    else:
        @app.get("/")
        def no_frontend():
            return {"message": "Build the interface: cd web; npm install; npm run build", "docs": "/docs"}

    return app
